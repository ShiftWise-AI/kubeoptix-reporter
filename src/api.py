import logging
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import anyio
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParameter
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from src.version_snapshot import (
    SnapshotContractError,
    VersionSnapshot,
    fetch_version_snapshot,
    resolve_legacy_version_id,
)
from wrapper.apply_pdf_template import TemplateError, render_pdf
from wrapper.i18n import format_document_date

REPORTS_DIR = Path(os.getenv("DATA_DIR", "/app/data/reports"))
TEMPLATE_DIR = Path(os.getenv("PDF_TEMPLATE_DIR", "/app/template"))
CONFIGURATIONS_API_URL = os.getenv(
    "CONFIGURATIONS_API_URL", "http://configurations-api:8000"
)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
    "OFF": logging.CRITICAL + 1,
}

if LOG_LEVEL not in LOG_LEVELS:
    LOG_LEVEL = "INFO"

logger = logging.getLogger("uvicorn.error.kubeoptix")
logger.setLevel(LOG_LEVELS[LOG_LEVEL])


app = FastAPI(
    title="Assessment API",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "PUT"],
    allow_headers=["*"],
)


@app.get("/health", tags=["Health"])
async def health_check():
    return {"status": "ok"}


def detect_logo_suffix(content: bytes, content_type: str) -> str | None:
    normalized_content_type = content_type.split(";", 1)[0].strip().lower()
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return ".webp"
    if normalized_content_type == "image/svg+xml" or b"<svg" in content[:4096].lower():
        return ".svg"
    return None


MARKDOWN_IMAGE_RE = re.compile(r"(?P<prefix>!\[[^\]]*\]\()(?P<body>[^)]+)(?P<suffix>\))")
MARKDOWN_REFERENCE_RE = re.compile(
    r"^(?P<prefix>\[[^\]\r\n]+\]:[ \t]*)(?P<target><[^>\r\n]+>|[^ \t\r\n]+)",
    re.MULTILINE,
)
HTML_IMAGE_RE = re.compile(
    r"(?P<prefix><img\b[^>]*\bsrc=)(?P<quote>[\"'])(?P<target>[^\"']+)(?P=quote)",
    re.IGNORECASE,
)


def snapshot_http_exception(exc: SnapshotContractError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.detail},
    )


def snapshot_document_date(locale: str, value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Data do snapshot inválida"
        ) from exc
    return format_document_date(locale, parsed)


def _workspace_resource_path(
    target: str,
    source_path: Path,
    workspace: Path,
) -> Path:
    if target.startswith("/"):
        resolved = Path(target).resolve()
    else:
        resolved = (source_path.parent / target).resolve()
    if not resolved.is_relative_to(workspace.resolve()):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Referência de asset fora do snapshot"
        )
    if not resolved.is_file():
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Asset referenciado ausente no snapshot"
        )
    return resolved


def _rewrite_markdown_resources(
    content: str,
    source_path: Path,
    workspace: Path,
) -> str:
    def resolve_target(target: str, suffix: str = "") -> str:
        normalized = target.strip()
        if normalized.startswith("<") and normalized.endswith(">"):
            normalized = normalized[1:-1]
            wrapper = ("<", ">")
        else:
            wrapper = ("", "")
        if (
            not normalized
            or normalized.startswith("#")
            or normalized.lower().startswith("data:")
        ):
            return target + suffix
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", normalized):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Asset externo não autorizado no snapshot"
            )
        resolved = _workspace_resource_path(normalized, source_path, workspace)
        return f"{wrapper[0]}{resolved}{wrapper[1]}{suffix}"

    def rewrite_image(match: re.Match[str]) -> str:
        body = match.group("body").strip()
        if body.startswith("<") and ">" in body:
            target, remainder = body[1:].split(">", 1)
            resolved = resolve_target(f"<{target}>")
            rewritten = f"{resolved}{remainder}"
        else:
            parts = body.split(maxsplit=1)
            suffix = f" {parts[1]}" if len(parts) == 2 else ""
            rewritten = resolve_target(parts[0], suffix)
        return f"{match.group('prefix')}{rewritten}{match.group('suffix')}"

    def rewrite_reference(match: re.Match[str]) -> str:
        target = match.group("target")
        if (
            target.startswith(("data:", "http:", "https:", "#"))
            or target[1:-1].startswith(("data:", "http:", "https:", "#"))
        ):
            return match.group(0)
        candidate = target[1:-1] if target.startswith("<") else target
        source_candidate = (source_path.parent / candidate).resolve()
        if not source_candidate.is_file() and not candidate.startswith("/"):
            return match.group(0)
        return f"{match.group('prefix')}{resolve_target(target)}"

    def rewrite_html(match: re.Match[str]) -> str:
        resolved = resolve_target(match.group("target"))
        return (
            f"{match.group('prefix')}{match.group('quote')}"
            f"{resolved}{match.group('quote')}"
        )

    content = MARKDOWN_IMAGE_RE.sub(rewrite_image, content)
    content = MARKDOWN_REFERENCE_RE.sub(rewrite_reference, content)
    return HTML_IMAGE_RE.sub(rewrite_html, content)


def materialize_snapshot(
    snapshot: VersionSnapshot,
    workspace: Path,
) -> tuple[Path, Path]:
    for component in snapshot.components:
        destination = workspace / component.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(component.content)

    report = next(
        component for component in snapshot.components if component.kind == "report"
    )
    logo = next(
        component for component in snapshot.components if component.kind == "logo"
    )
    markdown_components = [
        component
        for component in snapshot.components
        if component.kind == "appendix"
    ]
    markdown_components.sort(key=lambda component: (component.ordinal, component.path))
    source_components = [report, *markdown_components]
    rendered_sections: list[str] = []
    for component in source_components:
        try:
            content = component.content.decode("utf-8")
        except UnicodeError as exc:
            raise SnapshotContractError(
                422,
                "INVALID_MANIFEST",
                "Componente Markdown não está codificado em UTF-8",
            ) from exc
        rendered_sections.append(
            _rewrite_markdown_resources(
                content,
                workspace / component.path,
                workspace,
            )
        )
    combined_report = workspace / "snapshot-report.md"
    combined_report.write_text(
        "\n\n".join(section.strip() for section in rendered_sections if section.strip()),
        encoding="utf-8",
    )

    logo_suffix = detect_logo_suffix(logo.content, logo.content_type)
    if logo_suffix is None:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Formato de logomarca inválido no snapshot"
        )
    materialized_logo = workspace / f"snapshot-logo{logo_suffix}"
    materialized_logo.write_bytes(logo.content)
    return combined_report, materialized_logo


async def render_snapshot_pdf(
    version_id: str,
    authorization: str | None,
) -> FileResponse:
    snapshot = await fetch_version_snapshot(
        CONFIGURATIONS_API_URL, version_id, authorization
    )
    workspace = Path(tempfile.mkdtemp(prefix="version-snapshot-"))
    try:
        markdown_path, logo_path = materialize_snapshot(snapshot, workspace)
        output_path = workspace / "report.pdf"
        metadata = snapshot.metadata
        versions = [
            {
                "versionNumber": metadata["version"],
                "createdAt": metadata["created_at"],
                "description": metadata["description"],
            }
        ]
        await anyio.to_thread.run_sync(
            render_pdf,
            markdown_path,
            output_path,
            TEMPLATE_DIR,
            metadata["customer"],
            metadata["description"],
            metadata["version"],
            metadata["status"],
            metadata["confidentiality"],
            logo_path,
            metadata["author"],
            metadata["project_manager"],
            snapshot_document_date(metadata["locale"], metadata["created_at"]),
            versions,
            metadata["authors"],
            metadata["customers"],
            metadata["locale"],
            metadata["title"],
            metadata["project"],
            metadata["report_id"],
            metadata["revision"],
        )
    except SnapshotContractError:
        shutil.rmtree(workspace, ignore_errors=True)
        raise
    except (TemplateError, OSError, UnicodeError, subprocess.TimeoutExpired):
        shutil.rmtree(workspace, ignore_errors=True)
        logger.error(
            "Failed to render versioned PDF: error_type=%s",
            "renderer",
        )
        raise SnapshotContractError(
            503, "PDF_RENDER_FAILED", "Não foi possível renderizar o PDF"
        ) from None

    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", metadata["title"]).strip("-")
    return FileResponse(
        output_path,
        media_type="application/pdf",
        filename=f"{filename or 'report'}.pdf",
        background=BackgroundTask(
            shutil.rmtree, workspace, ignore_errors=True
        ),
    )


@app.get("/report/pdf", tags=["Reports"])
async def get_report_pdf_by_version(
    request: Request,
    version_id: str = Query(
        ..., alias="versionId", description="Identificador imutável da versão"
    ),
) -> FileResponse:
    try:
        return await render_snapshot_pdf(
            version_id, request.headers.get("Authorization")
        )
    except SnapshotContractError as exc:
        raise snapshot_http_exception(exc) from exc


@app.api_route("/report/{filename}", methods=["PUT", "POST"])
async def save_report(
    request: Request,
    filename: str = PathParameter(..., description="Nome do arquivo Markdown"),
):
    reports_dir = REPORTS_DIR.resolve()

    if Path(filename).name != filename or not filename.lower().endswith(".md"):
        raise HTTPException(
            status_code=400,
            detail="Informe somente o nome de um arquivo com extensão .md",
        )

    report_path = (reports_dir / filename).resolve()
    if not report_path.is_relative_to(reports_dir):
        raise HTTPException(status_code=400, detail="Nome de arquivo inválido")

    temporary_path = reports_dir / f".{filename}.{uuid4().hex}.tmp"

    try:
        async with await anyio.open_file(temporary_path, "wb") as report:
            async for chunk in request.stream():
                await report.write(chunk)
        os.replace(temporary_path, report_path)
    except OSError as exc:
        temporary_path.unlink(missing_ok=True)
        logger.exception("Failed to save report: filename=%s", filename)
        raise HTTPException(
            status_code=500,
            detail=f"Erro ao salvar o arquivo: {exc}",
        ) from exc
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise

    logger.info("Report saved: filename=%s report_path=%s", filename, report_path)
    return {"filename": filename, "status": "saved"}


@app.get("/report/{filename}")
async def get_report(
    filename: str = PathParameter(..., description="Nome do arquivo Markdown")
) -> StreamingResponse:
    reports_dir = REPORTS_DIR.resolve()

    logger.info(
        "Report requested: filename=%s reports_dir=%s",
        filename,
        reports_dir,
    )

    if Path(filename).name != filename or not filename.lower().endswith(".md"):
        logger.warning(
            "Invalid report filename: filename=%s reports_dir=%s",
            filename,
            reports_dir,
        )
        raise HTTPException(
            status_code=400,
            detail="Informe somente o nome de um arquivo com extensão .md"
        )

    report_path = (reports_dir / filename).resolve()

    if not report_path.is_relative_to(reports_dir) or not report_path.is_file():
        logger.warning(
            "Report not found: filename=%s report_path=%s reports_dir=%s",
            filename,
            report_path,
            reports_dir,
        )
        raise HTTPException(
            status_code=404,
            detail=f"Arquivo não encontrado: {filename}"
        )

    try:
        report = report_path.open("r", encoding="utf-8")
    except OSError as exc:
        logger.exception(
            "Failed to open report: filename=%s report_path=%s reports_dir=%s",
            filename,
            report_path,
            reports_dir,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Erro ao ler o arquivo: {exc}"
        ) from exc

    logger.info(
        "Report opened: filename=%s report_path=%s",
        filename,
        report_path,
    )

    return StreamingResponse(
        report,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"
        },
        background=BackgroundTask(report.close),
    )


@app.get("/report/{filename}/pdf")
async def get_report_pdf(
    request: Request,
    filename: str = PathParameter(
        ..., description="Nome Markdown legado ou identificador da versão"
    ),
    version_number: str | None = Query(
        None, alias="versionNumber", description="Número da versão legada"
    ),
    version_id: str | None = Query(
        None, alias="versionId", description="Identificador imutável da versão"
    ),
) -> FileResponse:
    is_legacy_filename = filename.lower().endswith(".md")
    authorization = request.headers.get("Authorization")
    if not is_legacy_filename and version_number is None and version_id is None:
        try:
            return await render_snapshot_pdf(filename, authorization)
        except SnapshotContractError as exc:
            raise snapshot_http_exception(exc) from exc
    if Path(filename).name != filename or not is_legacy_filename:
        raise HTTPException(
            status_code=400,
            detail="Informe somente o nome de um arquivo com extensão .md",
        )
    if (version_number is None) == (version_id is None):
        raise HTTPException(
            status_code=400,
            detail="Informe exatamente um entre versionId e versionNumber",
        )
    document_name = Path(filename).stem
    try:
        if version_id is not None:
            resolved_version_id = version_id
        else:
            resolved_version_id = await resolve_legacy_version_id(
                CONFIGURATIONS_API_URL,
                document_name,
                version_number or "",
                authorization,
            )
        return await render_snapshot_pdf(resolved_version_id, authorization)
    except SnapshotContractError as exc:
        raise snapshot_http_exception(exc) from exc