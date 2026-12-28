from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
from typing import Any, Mapping

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from pdf_generator.loader import DEFAULT_REPORTS_PATH, ReportBundle, load_report
from pdf_generator.models import DEFAULT_LOGO_PATH, ReportMetadata
from pdf_generator.parser import parse_markdown


MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
SOURCE_DEFAULT_LOGO_PATH = MODULE_DIR.parent / "assets" / "default-logo.svg"
PACKAGED_DEFAULT_LOGO_PATH = TEMPLATE_DIR / "default-logo.svg"
SUPPORTED_LANGUAGES = {"pt-BR", "en-US", "es-ES", "it-IT"}


def build_report_pdf(
    input_dir: str | Path = DEFAULT_REPORTS_PATH,
    output: str | Path | None = None,
    *,
    manifest: str | Path | None = None,
    metadata_json: str | Path | Mapping[str, Any] | ReportMetadata | None = None,
    logo: str | Path | None = None,
    no_appendix: bool = False,
) -> Path:
    if output is None:
        raise ValueError("--output is required")

    supplied_metadata = _load_metadata(metadata_json)
    source = manifest if manifest is not None else input_dir
    bundle = load_report(source, supplied_metadata)
    metadata = _metadata_with_logo(bundle, logo)
    parsed_report = parse_markdown(
        "\n\n".join(component.text() for component in bundle.reports),
        assets_dir=bundle.assets_dir,
        manifest_path=bundle.manifest_path,
        asset_map=bundle.asset_map,
    )
    appendices: list[dict[str, str | None]] = []
    toc = list(parsed_report.toc)
    if not no_appendix:
        for component in bundle.appendices:
            parsed_appendix = parse_markdown(
                component.text(),
                assets_dir=bundle.assets_dir,
                manifest_path=bundle.manifest_path,
                asset_map=bundle.asset_map,
            )
            appendices.append({"title": None, "html": parsed_appendix.html})
            toc.extend(parsed_appendix.toc)

    language = _resolve_language(metadata, parsed_report.metadata)
    environment = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(("html", "j2")),
        auto_reload=False,
    )
    document = environment.get_template("report.html.j2").render(
        body=parsed_report.html,
        appendices=appendices,
        toc=toc,
        metadata=metadata,
        front_matter=parsed_report.metadata,
        language=language,
        logo_url=_resolve_logo(metadata.logo_path).as_uri(),
        version=_app_version(),
    )
    content = HTML(string=document, base_url=bundle.root.as_uri()).write_pdf(
        stylesheets=[TEMPLATE_DIR / "styles.css"]
    )
    destination = Path(output).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    return destination


def _load_metadata(
    metadata: str | Path | Mapping[str, Any] | ReportMetadata | None,
) -> ReportMetadata | Mapping[str, Any] | None:
    if metadata is None or isinstance(metadata, (ReportMetadata, Mapping)):
        return metadata

    path = Path(metadata).expanduser()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid metadata JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError("Metadata JSON must contain an object")
    return value


def _metadata_with_logo(bundle: ReportBundle, logo: str | Path | None) -> ReportMetadata:
    if logo is None:
        return bundle.metadata

    path = Path(logo).expanduser().resolve()
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Logo file not found: {path}")
    if path.suffix.lower() not in {".png", ".svg"}:
        raise ValueError("Logo must be a PNG or SVG file")
    return bundle.metadata.model_copy(update={"logo_path": path})


def _resolve_logo(path: Path) -> Path:
    resolved = Path(path).expanduser().resolve()
    if resolved.is_file() and not resolved.is_symlink():
        return resolved
    if path == DEFAULT_LOGO_PATH:
        for fallback in (SOURCE_DEFAULT_LOGO_PATH, PACKAGED_DEFAULT_LOGO_PATH):
            if fallback.is_file():
                return fallback.resolve()
    raise ValueError(f"Logo file not found: {resolved}")


def _resolve_language(
    metadata: ReportMetadata, front_matter: Mapping[str, Any]
) -> str:
    raw = (
        metadata.lang
        or front_matter.get("lang")
        or front_matter.get("babel-lang")
        or "en-US"
    )
    language = str(raw)
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported report language: {language}")
    return language


def _app_version() -> str:
    try:
        return version("kubeoptix-reporter")
    except PackageNotFoundError:
        return "0.1.0"


__all__ = ("build_report_pdf",)
