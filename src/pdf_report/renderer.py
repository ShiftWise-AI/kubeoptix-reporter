from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.front_matter import front_matter_plugin
from weasyprint import HTML
import yaml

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


def _parse_front_matter(markdown: str) -> dict[str, Any]:
    if not markdown.startswith("---\n"):
        return {}

    closing = markdown.find("\n---\n", 4)
    if closing == -1:
        return {}

    source = markdown[4:closing]
    parsed = yaml.safe_load(source)
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise ValueError("YAML front matter must be a mapping")
    return parsed


def _markdown_parser() -> MarkdownIt:
    return (
        MarkdownIt("commonmark", {"html": False, "linkify": False})
        .enable("table")
        .use(front_matter_plugin)
        .use(anchors_plugin, permalink=False)
    )


def _resolve_language(request: RenderRequest, metadata: dict[str, Any]) -> str:
    raw = request.lang or metadata.get("lang") or metadata.get("babel-lang") or "en-US"
    language = str(raw)
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported report language: {language}")
    return language


def _metadata(request: RenderRequest) -> tuple[ReportMetadata, dict[str, Any]]:
    front_matter = _parse_front_matter(request.markdown)
    return (
        ReportMetadata(
            lang=_resolve_language(request, front_matter),
            report_id=request.report_id or _text(front_matter.get("report_id")),
            revision=request.revision or _text(front_matter.get("revision")),
        ),
        front_matter,
    )


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _filename(metadata: ReportMetadata) -> str:
    source = metadata.report_id or "report"
    name = FILENAME_PATTERN.sub("-", source).strip("-._") or "report"
    return f"{name}.pdf"


def render_pdf(request: RenderRequest) -> RenderResult:
    metadata, front_matter = _metadata(request)
    body = _markdown_parser().render(request.markdown)
    environment = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(("html",)),
        auto_reload=False,
    )
    document = environment.get_template("report.html").render(
        body=body,
        metadata=metadata,
        front_matter=front_matter,
        version=_app_version(),
    )
    content = HTML(string=document, base_url=MODULE_DIR.as_uri()).write_pdf(
        stylesheets=[TEMPLATE_DIR / "styles.css"]
    )
    return RenderResult(content=content, filename=_filename(metadata))
