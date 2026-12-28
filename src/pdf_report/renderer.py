from pathlib import Path
import re

from pdf_generator.models import ReportMetadata
from pdf_generator.renderer import render_markdown_pdf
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
) -> RenderResult:
    content, metadata = render_markdown_pdf(
        request.markdown,
        metadata=ReportMetadata(
            lang=request.lang,
            report_id=request.report_id,
            revision=request.revision,
        ),
        base_url=base_url,
    )
    return RenderResult(content=content, filename=_filename(metadata))
