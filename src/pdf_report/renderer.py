from pathlib import Path
import re

from pdf_generator.configuration import ResolvedDocument
from pdf_generator.models import ReportMetadata
from pdf_generator.renderer import SUPPORTED_LANGUAGES, render_markdown_pdf
from src.pdf_report.models import RenderRequest, RenderResult


FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")


def _filename(metadata: ReportMetadata) -> str:
    source = metadata.report_id or "report"
    name = FILENAME_PATTERN.sub("-", source).strip("-._") or "report"
    return f"{name}.pdf"


def render_pdf(
    request: RenderRequest,
    *,
    base_url: str | Path | None = None,
    document: ResolvedDocument | None = None,
    appendices: tuple[str, ...] = (),
) -> RenderResult:
    overrides = {
        "lang": request.lang,
        "report_id": request.report_id,
        "revision": request.revision,
    }
    metadata = (document.metadata if document else ReportMetadata()).model_copy(
        update={key: value for key, value in overrides.items() if value is not None}
    )
    if request.logo_path is not None:
        metadata = metadata.model_copy(update={"logo_path": request.logo_path})
    content, metadata = render_markdown_pdf(
        request.markdown,
        metadata=metadata,
        appendices=(*(document.appendices if document else ()), *appendices),
        include_appendix=request.include_appendix,
        manifest_metadata=(
            {"locale": document.locale}
            if document and document.locale in SUPPORTED_LANGUAGES
            else None
        ),
        base_url=base_url,
        logo=request.logo_bytes,
        logo_base64=request.logo_base64,
    )
    return RenderResult(content=content, filename=_filename(metadata))
