import asyncio
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParameter
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import ValidationError

from pdf_generator.configuration import (
    ConfigurationError,
    ResolvedDocument,
    resolve_document,
)
from src.pdf_report.models import RenderRequest
from src.pdf_report.renderer import render_pdf
from src.version_snapshot import (
    SnapshotComponent,
    SnapshotContractError,
    fetch_version_snapshot,
    resolve_legacy_version_id,
)


REPORTS_DIR = Path(os.getenv("DATA_DIR", "/app/data/reports"))
CONFIGURATIONS_API_URL = os.getenv(
    "CONFIGURATIONS_API_URL", "http://configurations-api:8000"
)

app = FastAPI(title="kubeoptix-reporter")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "PUT", "POST"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


async def _pdf_response(
    request: RenderRequest,
    *,
    base_url: str | Path | None = None,
    disposition: str = "inline",
    document: ResolvedDocument | None = None,
    appendices: tuple[str, ...] = (),
) -> Response:
    try:
        result = await asyncio.to_thread(
            render_pdf,
            request,
            base_url=base_url,
            **({"document": document} if document else {}),
            **({"appendices": appendices} if appendices else {}),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    filename = quote(result.filename)
    return Response(
        content=result.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"'
        },
    )


@app.post("/render", response_class=Response)
async def render(request: RenderRequest) -> Response:
    return await _pdf_response(request)


def _report_path(filename: str) -> Path:
    if Path(filename).name != filename or not filename.lower().endswith(".md"):
        raise HTTPException(
            status_code=400,
            detail="Informe somente o nome de um arquivo com extensão .md",
        )
    reports_dir = REPORTS_DIR.resolve()
    path = (reports_dir / filename).resolve()
    if not path.is_relative_to(reports_dir):
        raise HTTPException(status_code=400, detail="Nome de arquivo inválido")
    return path


@app.api_route("/report/{filename}", methods=["PUT", "POST"])
async def save_report(
    request: Request,
    filename: str = PathParameter(..., description="Nome do arquivo Markdown"),
) -> dict[str, str]:
    report_path = _report_path(filename)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = report_path.parent / f".{filename}.{uuid4().hex}.tmp"
    try:
        with temporary_path.open("wb") as stream:
            async for chunk in request.stream():
                await asyncio.to_thread(stream.write, chunk)
        await asyncio.to_thread(os.replace, temporary_path, report_path)
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail="Não foi possível salvar o relatório"
        ) from exc
    finally:
        temporary_path.unlink(missing_ok=True)
    return {"filename": filename, "status": "saved"}


def _snapshot_markdown(
    snapshot_path: Path, components: tuple[SnapshotComponent, ...]
) -> str:
    documents = sorted(
        (
            component
            for component in components
            if component.kind in {"report", "appendix"}
        ),
        key=lambda component: (
            component.kind != "report",
            component.ordinal,
            component.path,
        ),
    )
    combined = "\n\n".join(
        _snapshot_component_text(component) for component in documents
    )
    (snapshot_path / "combined.md").write_text(combined, encoding="utf-8")
    return combined


def _snapshot_component_text(component: SnapshotComponent) -> str:
    text = component.content.decode("utf-8")
    if component.kind == "appendix" and text.startswith("---\n"):
        closing = text.find("\n---\n", 4)
        if closing != -1:
            text = text[closing + 5 :]
    return text


async def _resolve_document(
    identifier: str | None = None, **lookup: str | None
) -> ResolvedDocument | None:
    try:
        return await asyncio.to_thread(resolve_document, identifier, **lookup)
    except ConfigurationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail="Metadados inválidos em documents.json"
        ) from exc


async def _document_pdf_response(
    document: ResolvedDocument, include_appendix: bool = True
) -> Response:
    try:
        request = RenderRequest(
            markdown="\n\n".join(document.reports), include_appendix=include_appendix
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail="Conteúdo inválido em documents.json"
        ) from exc
    return await _pdf_response(request, document=document)


async def _render_snapshot_pdf(
    version_id: str,
    authorization: str | None,
    document_id: str | None = None,
    include_appendix: bool = True,
) -> Response:
    document = await _resolve_document(document_id, version_id=version_id)
    if document is not None:
        return await _document_pdf_response(document, include_appendix)
    try:
        snapshot = await fetch_version_snapshot(
            CONFIGURATIONS_API_URL, version_id, authorization, document_id=document_id
        )
    except SnapshotContractError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc

    workspace = Path(
        await asyncio.to_thread(tempfile.mkdtemp, prefix="kubeoptix-snapshot-")
    )
    try:
        for component in snapshot.components:
            destination = workspace / component.path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(component.content)
        markdown = await asyncio.to_thread(
            _snapshot_markdown,
            workspace,
            tuple(
                component
                for component in snapshot.components
                if component.kind == "report"
            ),
        )
        appendices = (
            tuple(
                _snapshot_component_text(component)
                for component in sorted(
                    (item for item in snapshot.components if item.kind == "appendix"),
                    key=lambda item: (item.ordinal, item.path),
                )
            )
            if include_appendix
            else ()
        )
        return await _pdf_response(
            RenderRequest(
                markdown=markdown,
                lang=snapshot.metadata.get("locale"),
                report_id=snapshot.metadata.get("report_id"),
                revision=snapshot.metadata.get("revision"),
                include_appendix=include_appendix,
            ),
            base_url=workspace,
            appendices=appendices,
        )
    except (OSError, UnicodeError, ValidationError) as exc:
        raise HTTPException(
            status_code=422, detail="Conteúdo inválido no snapshot"
        ) from exc
    finally:
        await asyncio.to_thread(shutil.rmtree, workspace, True)


@app.get("/report/pdf", response_class=Response)
async def get_report_pdf_by_version(
    request: Request,
    version_id: str = Query(..., alias="versionId"),
    document_id: str | None = Query(None, alias="documentId"),
    include_appendix: bool = True,
) -> Response:
    return await _render_snapshot_pdf(
        version_id, request.headers.get("Authorization"), document_id, include_appendix
    )


@app.get("/report/{filename}")
async def get_report(
    filename: str = PathParameter(..., description="Nome do arquivo Markdown"),
) -> StreamingResponse:
    report_path = _report_path(filename)
    if not report_path.is_file():
        raise HTTPException(
            status_code=404, detail=f"Arquivo não encontrado: {filename}"
        )
    try:
        content = await asyncio.to_thread(report_path.read_bytes)
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail="Não foi possível ler o relatório"
        ) from exc
    return StreamingResponse(
        iter((content,)),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"
        },
    )


@app.get("/report/{filename}/pdf", response_class=Response)
async def get_report_pdf(
    request: Request,
    filename: str = PathParameter(
        ..., description="Nome Markdown legado ou identificador da versão"
    ),
    version_number: str | None = Query(None, alias="versionNumber"),
    version_id: str | None = Query(None, alias="versionId"),
    include_appendix: bool = True,
) -> Response:
    if version_number is not None and version_id is not None:
        raise HTTPException(
            status_code=400,
            detail="Informe exatamente um entre versionId e versionNumber",
        )
    if version_id or version_number or not filename.lower().endswith(".md"):
        document = await _resolve_document(
            Path(filename).stem if filename.lower().endswith(".md") else filename,
            version_id=version_id,
            version_number=version_number,
        )
        if document is not None:
            return await _document_pdf_response(document, include_appendix)
    if not filename.lower().endswith(".md") and not version_number and not version_id:
        return await _render_snapshot_pdf(
            filename,
            request.headers.get("Authorization"),
            include_appendix=include_appendix,
        )
    if version_id:
        return await _render_snapshot_pdf(
            version_id,
            request.headers.get("Authorization"),
            include_appendix=include_appendix,
        )
    if version_number:
        try:
            resolved_version_id = await resolve_legacy_version_id(
                CONFIGURATIONS_API_URL,
                Path(filename).stem,
                version_number,
                request.headers.get("Authorization"),
            )
        except SnapshotContractError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.detail},
            ) from exc
        return await _render_snapshot_pdf(
            resolved_version_id,
            request.headers.get("Authorization"),
            include_appendix=include_appendix,
        )

    report_path = _report_path(filename)
    if not report_path.is_file():
        document = await _resolve_document(report_path.stem)
        if document is not None:
            return await _document_pdf_response(document, include_appendix)
        raise HTTPException(
            status_code=404, detail=f"Arquivo não encontrado: {filename}"
        )
    try:
        markdown = await asyncio.to_thread(report_path.read_text, encoding="utf-8")
        appendix = report_path.with_name(f"{report_path.stem}_appendix.md")
        appendices = ()
        if include_appendix and appendix.is_file():
            appendix_text = await asyncio.to_thread(appendix.read_text, encoding="utf-8")
            appendices = (appendix_text,)
    except (OSError, UnicodeError) as exc:
        raise HTTPException(
            status_code=500, detail="Não foi possível ler o relatório"
        ) from exc
    return await _pdf_response(
        RenderRequest(markdown=markdown, include_appendix=include_appendix),
        base_url=report_path.parent,
        document=await _resolve_document(report_path.stem, markdown=markdown),
        appendices=appendices,
    )
