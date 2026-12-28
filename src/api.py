import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

import anyio
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParameter
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from src.pdf_report import ReportMetadata, ReportPDFGenerator, ReportRenderError
from src.version_snapshot import (
    SnapshotComponent,
    SnapshotContractError,
    VersionSnapshot,
    fetch_version_snapshot,
    resolve_legacy_version_id,
)
from wrapper.apply_pdf_template import YAML_FRONT_MATTER_RE, strip_yaml_front_matter
from wrapper.i18n import format_document_date, translate

REPORTS_DIR = Path(os.getenv("DATA_DIR", "/app/data/reports"))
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
    if normalized_content_type == "image/svg+xml" or b"<svg" in content[:4096].lower():
        return ".svg"
    return None


MARKDOWN_IMAGE_RE = re.compile(r"(?P<prefix>!\[[^\]]*\]\()(?P<body>[^)]+)(?P<suffix>\))")
MARKDOWN_REFERENCE_RE = re.compile(
    r"^(?P<prefix>\[[^\]\r\n]+\]:[ \t]*)(?P<target><[^>\r\n]+>|[^ \t\r\n]+)",
    re.MULTILINE,
)
MARKDOWN_DOCUMENT_LINK_RE = re.compile(
    r"(?P<prefix>(?<!\!)\[[^\]\r\n]*\]\()"
    r"(?P<target><[^>\r\n]+>|[^)\s]+)(?P<suffix>[^)]*\))"
)
MARKDOWN_DOCUMENT_REFERENCE_RE = re.compile(
    r"^(?P<prefix>\[[^\]\r\n]+\]:[ \t]*)"
    r"(?P<target><[^>\r\n]+>|[^ \t\r\n]+)",
    re.MULTILINE,
)
MARKDOWN_HEADING_RE = re.compile(
    r"^(?P<indent> {0,3})(?P<level>#{1,6})[ \t]+(?P<title>.*?)[ \t]*$"
)
MARKDOWN_FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")
MARKDOWN_EXPLICIT_HEADING_ID_RE = re.compile(r"[ \t]+\{#(?P<id>[^}]+)\}[ \t]*$")
MARKDOWN_CLOSING_HEADING_MARKS_RE = re.compile(r"[ \t]+#+[ \t]*$")
MARKDOWN_INLINE_MARKUP_RE = re.compile(r"[`*_~]")
HTML_IMAGE_RE = re.compile(
    r"(?P<prefix><img\b[^>]*\bsrc=)(?P<quote>[\"'])(?P<target>[^\"']+)(?P=quote)",
    re.IGNORECASE,
)


@dataclass
class _MarkdownDocument:
    component: SnapshotComponent
    lines: list[str]
    heading_info: list[tuple[int, str, str] | None]
    heading_markers: dict[int, str]
    document_anchor: str
    section_title: str
    is_appendix: bool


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


def _heading_fragment(title: str) -> str:
    title = MARKDOWN_EXPLICIT_HEADING_ID_RE.sub("", title)
    title = MARKDOWN_CLOSING_HEADING_MARKS_RE.sub("", title).strip()
    title = MARKDOWN_INLINE_MARKUP_RE.sub("", title)
    return re.sub(r"[^\w-]+", "-", title.casefold(), flags=re.UNICODE).strip("-")


def _markdown_heading_details(line: str) -> tuple[int, str, str] | None:
    match = MARKDOWN_HEADING_RE.match(line)
    if match is None:
        return None
    title = MARKDOWN_CLOSING_HEADING_MARKS_RE.sub("", match.group("title")).strip()
    explicit_id = MARKDOWN_EXPLICIT_HEADING_ID_RE.search(title)
    fragment = (
        explicit_id.group("id")
        if explicit_id is not None
        else _heading_fragment(title)
    )
    if explicit_id is not None:
        title = MARKDOWN_EXPLICIT_HEADING_ID_RE.sub("", title).strip()
    return len(match.group("level")), title, fragment


def _appendix_heading(
    locale: str,
    path: str,
    first_heading: tuple[int, str, str] | None,
) -> str:
    title = (
        first_heading[1]
        if first_heading is not None and first_heading[0] == 1
        else Path(path).stem.replace("_", " ").replace("-", " ").strip()
    )
    return f"{translate(locale, 'appendix_title')}: {title}"


def _append_anchor_marker(lines: list[str], anchor: str) -> None:
    if lines and lines[-1]:
        lines.append("")
    lines.append(f"KOPTIXPDFANCHOR{anchor.upper()}")
    lines.append("")


def _rewrite_markdown_document_links(
    content: str,
    source_path: Path,
    workspace: Path,
    document_targets: dict[Path, tuple[str, dict[str, str]]],
) -> str:
    def resolve_target(target: str) -> str:
        normalized = target.strip()
        if normalized.startswith("<") and normalized.endswith(">"):
            normalized = normalized[1:-1]
            wrapper = ("<", ">")
        else:
            wrapper = ("", "")

        parsed = urlsplit(normalized)
        decoded_path = unquote(parsed.path).replace("\\", "/")
        if parsed.scheme or parsed.netloc or not decoded_path:
            return target
        if Path(decoded_path).suffix.lower() != ".md":
            return target

        linked_path = Path(decoded_path)
        candidate = (
            workspace / linked_path.as_posix().lstrip("/")
            if linked_path.is_absolute()
            else source_path.parent / linked_path
        ).resolve()
        if not candidate.is_relative_to(workspace.resolve()):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Referência Markdown fora do snapshot"
            )
        target_info = document_targets.get(candidate)
        if target_info is None:
            raise SnapshotContractError(
                422,
                "INCOMPLETE_VERSION",
                "Documento Markdown referenciado ausente no snapshot",
            )
        document_anchor, headings = target_info
        anchor = document_anchor
        if parsed.fragment:
            fragment = unquote(parsed.fragment)
            anchor = headings.get(fragment)
            if anchor is None:
                raise SnapshotContractError(
                    422,
                    "INVALID_MANIFEST",
                    "Âncora Markdown referenciada ausente no snapshot",
                )
        return f"{wrapper[0]}#{anchor}{wrapper[1]}"

    def rewrite_inline_link(match: re.Match[str]) -> str:
        return (
            f"{match.group('prefix')}{resolve_target(match.group('target'))}"
            f"{match.group('suffix')}"
        )

    def rewrite_reference(match: re.Match[str]) -> str:
        return (
            f"{match.group('prefix')}{resolve_target(match.group('target'))}"
            f"{match.group(0)[match.end('target') - match.start():]}"
        )

    content = MARKDOWN_DOCUMENT_LINK_RE.sub(rewrite_inline_link, content)
    return MARKDOWN_DOCUMENT_REFERENCE_RE.sub(rewrite_reference, content)


def materialize_snapshot(
    snapshot: VersionSnapshot,
    workspace: Path,
) -> tuple[Path, Path | None]:
    workspace_root = workspace.resolve()
    for component in snapshot.components:
        destination = workspace / component.path
        if not destination.resolve().is_relative_to(workspace_root):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Caminho de componente inválido no manifesto"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(component.content)

    reports = [
        component for component in snapshot.components if component.kind == "report"
    ]
    logos = [component for component in snapshot.components if component.kind == "logo"]
    if len(reports) != 1:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "O snapshot deve conter exatamente um report"
        )
    if len(logos) > 1:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "O snapshot contém mais de uma logomarca"
        )
    if snapshot.metadata.get("logo_reference") and not logos:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Logomarca declarada ausente no snapshot"
        )
    report = reports[0]
    # The bundled ShiftWise logo is the default when no customer logo is versioned.
    logo = logos[0] if logos else None
    markdown_components = [
        component
        for component in snapshot.components
        if component.kind == "appendix"
    ]
    markdown_components.sort(key=lambda component: component.ordinal)
    source_components = [report, *markdown_components]
    records: list[_MarkdownDocument] = []
    document_targets: dict[Path, tuple[str, dict[str, str]]] = {}

    for component in source_components:
        try:
            raw_content = component.content.decode("utf-8")
        except UnicodeError as exc:
            raise SnapshotContractError(
                422,
                "INVALID_MANIFEST",
                "Componente Markdown não está codificado em UTF-8",
            ) from exc
        content = strip_yaml_front_matter(raw_content)
        lines = content.splitlines()
        heading_info: list[tuple[int, str, str] | None] = []
        in_fence: str | None = None
        for line in lines:
            fence = MARKDOWN_FENCE_RE.match(line)
            if fence is not None:
                marker = fence.group("fence")
                if in_fence is None:
                    in_fence = marker[0]
                elif marker[0] == in_fence:
                    in_fence = None
                heading_info.append(None)
            elif in_fence is None:
                heading_info.append(_markdown_heading_details(line))
            else:
                heading_info.append(None)

        document_index = len(records) + 1
        document_id = f"koptixdoc{document_index}"
        appendix = component.kind == "appendix"
        first_heading = next((item for item in heading_info if item), None)
        section_title = (
            _appendix_heading(snapshot.metadata["locale"], component.path, first_heading)
            if appendix
            else ""
        )
        document_anchor = (
            f"{document_id}section" if appendix else f"{document_id}heading1"
        )
        heading_anchors: dict[str, str] = {}
        heading_markers: dict[int, str] = {}
        fragment_counts: dict[str, int] = {}
        heading_number = 0
        for line_index, details in enumerate(heading_info):
            if details is None:
                continue
            heading_number += 1
            _, _, fragment = details
            anchor = f"{document_id}heading{heading_number}"
            heading_anchors.setdefault(fragment, anchor)
            duplicate_index = fragment_counts.get(fragment, 0)
            if duplicate_index:
                heading_anchors.setdefault(f"{fragment}-{duplicate_index}", anchor)
            fragment_counts[fragment] = duplicate_index + 1
            heading_markers[line_index] = anchor
        source_path = (workspace / component.path).resolve()
        document_targets[source_path] = (document_anchor, heading_anchors)
        records.append(
            _MarkdownDocument(
                component=component,
                lines=lines,
                heading_info=heading_info,
                heading_markers=heading_markers,
                document_anchor=document_anchor,
                section_title=section_title,
                is_appendix=appendix,
            )
        )

    rendered_sections: list[str] = []
    report_record = records[0]
    report_content = "\n".join(report_record.lines)
    report_path = workspace / report.path
    report_content = _rewrite_markdown_document_links(
        report_content, report_path, workspace, document_targets
    )
    report_content = _rewrite_markdown_resources(
        report_content, report_path, workspace
    )
    report_lines = report_content.splitlines()
    rendered_report: list[str] = []
    for line_index, line in enumerate(report_lines):
        details = (
            report_record.heading_info[line_index]
            if line_index < len(report_record.heading_info)
            else None
        )
        if details is not None:
            line = f"{'#' * details[0]} {details[1]}"
        rendered_report.append(line)
        anchor = report_record.heading_markers.get(line_index)
        if anchor:
            _append_anchor_marker(rendered_report, anchor)
    rendered_sections.append("\n".join(rendered_report))

    appendix_records = [record for record in records if record.is_appendix]
    if appendix_records:
        rendered_sections.append(
            f"## {translate(snapshot.metadata['locale'], 'appendices_title')}"
        )
    for record in appendix_records:
        component = record.component
        component_path = (workspace / component.path).resolve()
        content = _rewrite_markdown_document_links(
            "\n".join(record.lines), component_path, workspace, document_targets
        )
        content = _rewrite_markdown_resources(content, component_path, workspace)
        lines = content.splitlines()
        first_level_one = next(
            (
                index
                for index, details in enumerate(record.heading_info)
                if details is not None and details[0] == 1
            ),
            None,
        )
        rendered_appendix: list[str] = []
        if first_level_one is None:
            rendered_appendix.append(f"### {record.section_title}")
            _append_anchor_marker(rendered_appendix, record.document_anchor)
        for line_index, line in enumerate(lines):
            details = (
                record.heading_info[line_index]
                if line_index < len(record.heading_info)
                else None
            )
            if details is not None:
                if line_index == first_level_one:
                    line = f"### {record.section_title}"
                else:
                    level = min(details[0] + 2, 6)
                    line = f"{'#' * level} {details[1]}"
            rendered_appendix.append(line)
            if line_index == first_level_one:
                _append_anchor_marker(rendered_appendix, record.document_anchor)
            anchor = record.heading_markers.get(line_index)
            if anchor:
                _append_anchor_marker(rendered_appendix, anchor)
        rendered_sections.append("\n".join(rendered_appendix))

    combined_report = workspace / "snapshot-report.md"
    combined_report.write_text(
        "\n\n".join(section.strip() for section in rendered_sections if section.strip()),
        encoding="utf-8",
    )

    materialized_logo = None
    if logo is not None:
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
        report_metadata = ReportMetadata(
            title=metadata["title"],
            subtitle=metadata["project"],
            logo_path=logo_path,
            authors=metadata["authors"],
            customer=metadata["customers"][0],
            customer_list=metadata["customers"][1:],
            version_history=metadata["version_history"],
            locale=metadata["locale"],
            status=metadata["status"],
            confidentiality=metadata["confidentiality"],
            document_date=snapshot_document_date(
                metadata["locale"], metadata["created_at"]
            ),
            project=metadata["project"],
            project_manager=metadata["project_manager"],
            report_id=metadata["report_id"],
            revision=metadata["revision"],
        )
        generator = ReportPDFGenerator(
            report_metadata,
            markdown_path,
            base_url=markdown_path.parent,
        )
        await anyio.to_thread.run_sync(
            generator.generate_pdf,
            output_path,
        )
    except SnapshotContractError:
        shutil.rmtree(workspace, ignore_errors=True)
        raise
    except (ReportRenderError, ValueError, OSError, UnicodeError):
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


def _stored_report_markdown(
    report_path: Path, workspace: Path
) -> tuple[Path, ReportMetadata]:
    content = report_path.read_text(encoding="utf-8")
    appendix_path = report_path.with_name(f"{report_path.stem}_appendix.md")
    if appendix_path.is_file():
        appendix = appendix_path.read_text(encoding="utf-8")
        content = f"{content.rstrip()}\n\n{appendix.lstrip()}"

    front_matter = YAML_FRONT_MATTER_RE.match(content)
    locale_match = (
        re.search(
            r"(?m)^lang:[ \t]*[\"']?([^\"'\s#]+)",
            front_matter.group(0),
        )
        if front_matter is not None
        else None
    )
    locale = locale_match.group(1) if locale_match is not None else "en-US"
    body = strip_yaml_front_matter(content)
    title_match = re.search(r"(?m)^#[ \t]+(.+?)[ \t]*$", body)
    title = (
        MARKDOWN_INLINE_MARKUP_RE.sub("", title_match.group(1)).strip()
        if title_match is not None
        else report_path.stem
    )
    metadata = ReportMetadata(
        title=title,
        subtitle=report_path.stem,
        locale=locale,
    )
    combined_path = workspace / report_path.name
    combined_path.write_text(content, encoding="utf-8")
    return combined_path, metadata


async def render_stored_pdf(filename: str) -> FileResponse:
    reports_dir = REPORTS_DIR.resolve()
    report_path = (reports_dir / filename).resolve()
    if (
        Path(filename).name != filename
        or not filename.lower().endswith(".md")
        or not report_path.is_relative_to(reports_dir)
    ):
        raise HTTPException(
            status_code=400,
            detail="Informe somente o nome de um arquivo com extensão .md",
        )
    if not report_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"Arquivo não encontrado: {filename}",
        )

    workspace = Path(tempfile.mkdtemp(prefix="stored-report-"))
    try:
        markdown_path, metadata = await anyio.to_thread.run_sync(
            _stored_report_markdown,
            report_path,
            workspace,
        )
        output_path = workspace / f"{report_path.stem}.pdf"
        generator = ReportPDFGenerator(
            metadata,
            markdown_path,
            base_url=reports_dir,
        )
        await anyio.to_thread.run_sync(generator.generate_pdf, output_path)
    except (ReportRenderError, ValueError, OSError, UnicodeError) as exc:
        shutil.rmtree(workspace, ignore_errors=True)
        logger.error(
            "Failed to render stored PDF: error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="Não foi possível renderizar o PDF",
        ) from exc

    return FileResponse(
        output_path,
        media_type="application/pdf",
        filename=f"{report_path.stem}.pdf",
        background=BackgroundTask(shutil.rmtree, workspace, ignore_errors=True),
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
    if is_legacy_filename and version_number is None and version_id is None:
        return await render_stored_pdf(filename)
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