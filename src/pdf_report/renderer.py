from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from pdf_generator.parser import parse_markdown
from src.pdf_report.models import RenderRequest, RenderResult


MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
SUPPORTED_LANGUAGES = {"pt-BR", "en-US", "es-ES", "it-IT"}
FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ReportMetadata:
    lang: str
    report_id: str | None
    revision: str | None


def _app_version() -> str:
    try:
        return version("kubeoptix-reporter")
    except PackageNotFoundError:
        return "0.1.0"


def _resolve_language(request: RenderRequest, metadata: dict[str, Any]) -> str:
    raw = request.lang or metadata.get("lang") or metadata.get("babel-lang") or "en-US"
    language = str(raw)
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported report language: {language}")
    return language


def _metadata(
    request: RenderRequest, front_matter: dict[str, Any]
) -> ReportMetadata:
    return ReportMetadata(
        lang=_resolve_language(request, front_matter),
        report_id=request.report_id or _text(front_matter.get("report_id")),
        revision=request.revision or _text(front_matter.get("revision")),
    )


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _filename(metadata: ReportMetadata) -> str:
    source = metadata.report_id or "report"
    name = FILENAME_PATTERN.sub("-", source).strip("-._") or "report"
    return f"{name}.pdf"


def render_pdf(
    request: RenderRequest,
    *,
    base_url: str | Path | None = None,
) -> RenderResult:
    parsed = parse_markdown(request.markdown)
    metadata = _metadata(request, parsed.metadata)
    environment = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(("html",)),
        auto_reload=False,
    )
    document = environment.get_template("report.html").render(
        body=parsed.html,
        metadata=metadata,
        front_matter=parsed.metadata,
        version=_app_version(),
    )
    content = HTML(
        string=document,
        base_url=str(base_url or MODULE_DIR.as_uri()),
    ).write_pdf(
        stylesheets=[TEMPLATE_DIR / "styles.css"]
    )
    return RenderResult(content=content, filename=_filename(metadata))
