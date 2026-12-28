from __future__ import annotations

import base64
import binascii
from datetime import date
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from pdf_generator.loader import DEFAULT_REPORTS_PATH, ReportBundle, load_report
from pdf_generator.models import (
    DEFAULT_LOGO_PATH,
    Author,
    Customer,
    ReportMetadata,
    VersionHistory,
)
from pdf_generator.parser import TocItem, parse_markdown


MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
SOURCE_DEFAULT_LOGO_PATH = MODULE_DIR.parent / "assets" / "default-logo.svg"
SUPPORTED_LANGUAGES = {"pt-BR", "en-US", "es-ES", "it-IT"}
DEFAULT_SUBTITLE = "Kubernetes & OpenShift Technical Assessment Report"
DEFAULT_PRODUCER = "kubeoptix-core-ai"


def build_report_pdf(
    input_dir: str | Path = DEFAULT_REPORTS_PATH,
    output: str | Path | None = None,
    *,
    manifest: str | Path | None = None,
    metadata_json: str | Path | Mapping[str, Any] | ReportMetadata | None = None,
    logo: str | Path | bytes | None = None,
    logo_base64: str | None = None,
    no_appendix: bool = False,
) -> Path:
    if output is None:
        raise ValueError("--output is required")
    if logo is not None and logo_base64 is not None:
        raise ValueError("Specify only one of logo and logo_base64")

    supplied_metadata = _load_metadata(metadata_json)
    source = manifest if manifest is not None else input_dir
    bundle = load_report(source, supplied_metadata)
    metadata = _metadata_with_logo(
        bundle, logo if isinstance(logo, (str, Path)) else None
    )
    logo_override = _logo_input(
        logo if isinstance(logo, bytes) else None,
        logo_base64,
        None,
    )
    manifest_metadata, producer = _manifest_context(bundle.manifest_path)
    content, _ = render_markdown_pdf(
        "\n\n".join(component.text() for component in bundle.reports),
        metadata=metadata,
        appendices=(
            ()
            if no_appendix
            else tuple(component.text() for component in bundle.appendices)
        ),
        base_url=bundle.root.as_uri(),
        assets_dir=bundle.assets_dir,
        manifest_path=bundle.manifest_path,
        asset_map=bundle.asset_map,
        manifest_metadata=manifest_metadata,
        producer=producer,
        logo=logo_override,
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


def _metadata_with_logo(
    bundle: ReportBundle, logo: str | Path | None
) -> ReportMetadata:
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
        if SOURCE_DEFAULT_LOGO_PATH.is_file():
            return SOURCE_DEFAULT_LOGO_PATH.resolve()
    raise ValueError(f"Logo file not found: {resolved}")


def _resolve_language(
    metadata: ReportMetadata,
    front_matter: Mapping[str, Any],
    manifest_metadata: Mapping[str, Any] | None = None,
) -> str:
    raw = (
        metadata.lang
        or front_matter.get("lang")
        or front_matter.get("babel-lang")
        or (manifest_metadata or {}).get("locale")
        or "en-US"
    )
    language = str(raw)
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported report language: {language}")
    return language


def render_markdown_pdf(
    markdown: str,
    *,
    metadata: ReportMetadata | None = None,
    appendices: Sequence[str] = (),
    base_url: str | Path | None = None,
    assets_dir: str | Path | None = None,
    manifest_path: str | Path | None = None,
    asset_map: Mapping[str, str | Path] | None = None,
    manifest_metadata: Mapping[str, Any] | None = None,
    producer: str | None = None,
    logo: str | Path | bytes | None = None,
    logo_bytes: bytes | None = None,
    logo_path: str | Path | None = None,
    logo_base64: str | None = None,
) -> tuple[bytes, ReportMetadata]:
    logo_override = _logo_input(logo, logo_base64, logo_bytes, logo_path)
    source_metadata = metadata or ReportMetadata()
    markdown, inline_appendices = _split_inline_appendices(markdown)
    appendices = (*appendices, *inline_appendices)
    initial = parse_markdown(
        markdown,
        assets_dir,
        manifest_path=manifest_path,
        asset_map=asset_map,
    )
    first_h1 = next(
        (item.title for item in initial.toc if item.level == 1),
        None,
    )
    completed = _complete_metadata(
        source_metadata,
        initial.metadata,
        markdown,
        first_h1,
        manifest_metadata,
        producer,
    )
    parsed_report = initial
    if completed.title and first_h1 and _normalize_title(first_h1) == _normalize_title(
        completed.title
    ):
        parsed_report = parse_markdown(
            markdown,
            assets_dir,
            manifest_path=manifest_path,
            asset_map=asset_map,
            remove_first_h1=completed.title,
        )

    toc = _main_toc(parsed_report.toc)
    rendered_appendices: list[dict[str, str | None]] = []
    for index, appendix in enumerate(appendices, start=1):
        parsed_appendix = parse_markdown(
            appendix,
            assets_dir,
            manifest_path=manifest_path,
            asset_map=asset_map,
            heading_id_prefix=f"appendix-{index}-",
        )
        rendered_appendices.append({"title": None, "html": parsed_appendix.html})
        toc.extend(
            item for item in parsed_appendix.toc if item.level in {1, 2}
        )

    language = _resolve_language(completed, initial.metadata, manifest_metadata)
    environment = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(("html", "j2")),
        auto_reload=False,
    )
    generation_date = _generation_date(
        {**initial.metadata, "generated_at": completed.generated_at},
        manifest_metadata,
    )
    document = environment.get_template("report.html.j2").render(
        body=parsed_report.html,
        appendices=rendered_appendices,
        toc=toc,
        metadata=completed,
        front_matter=initial.metadata,
        language=language,
        logo_url=_logo_data_uri(
            logo_override if logo_override is not None else completed.logo_path
        ),
        generated_date=generation_date.isoformat(),
        author=completed.authors[0].name,
        system=completed.engine or completed.producer or producer or DEFAULT_PRODUCER,
        version=_app_version(),
        engine_version=completed.engine_version,
        snapshot_hash=completed.snapshot_hash,
    )
    content = HTML(
        string=document,
        base_url=str(base_url or MODULE_DIR.as_uri()),
    ).write_pdf(stylesheets=[TEMPLATE_DIR / "styles.css"])
    return content, completed


def _complete_metadata(
    metadata: ReportMetadata,
    front_matter: Mapping[str, Any],
    markdown: str,
    first_h1: str | None,
    manifest_metadata: Mapping[str, Any] | None,
    producer: str | None,
) -> ReportMetadata:
    manifest = manifest_metadata or {}
    document_fields = _extract_document_fields(markdown)
    report_producer = (
        metadata.engine
        or metadata.producer
        or producer
        or _text(front_matter.get("engine"))
        or _text(front_matter.get("producer"))
        or document_fields.get("engine")
        or str(manifest.get("producer") or DEFAULT_PRODUCER)
    )
    title = (
        metadata.title
        or _text(front_matter.get("title"))
        or document_fields.get("title")
        or _text(manifest.get("title"))
        or first_h1
        or "KubeOptix Report"
    )
    report_id = (
        metadata.report_id
        or _text(front_matter.get("report_id"))
        or _text(front_matter.get("reportId"))
        or document_fields.get("report_id")
        or _text(manifest.get("report_id"))
        or _text(manifest.get("reportId"))
    )
    revision = (
        metadata.revision
        or _text(front_matter.get("revision"))
        or document_fields.get("revision")
        or _text(manifest.get("revision"))
    )
    namespace = (
        metadata.namespace
        or _text(front_matter.get("namespace"))
        or document_fields.get("namespace")
        or _extract_namespace(markdown)
    )
    generated_at = (
        metadata.generated_at
        or _text(front_matter.get("generated_at"))
        or _text(front_matter.get("generatedAt"))
        or document_fields.get("generated_at")
        or _text(manifest.get("generated_at"))
    )
    language = _first_text(
        metadata.lang,
        front_matter.get("lang"),
        front_matter.get("babel-lang"),
        manifest.get("locale"),
        "en-US",
    )
    authors = metadata.authors or _model_list(
        Author, _first_nonempty(front_matter.get("authors"), manifest.get("authors"))
    )
    if not authors:
        authors = [Author(name=report_producer, role="Report Producer")]

    customers = metadata.customers or _model_list(
        Customer,
        _first_nonempty(
            front_matter.get("customers"),
            front_matter.get("customer_list"),
            manifest.get("customers"),
        ),
    )
    if not customers:
        customers = [
            Customer(
                company=namespace,
                role="Cluster Assessment",
                environment=f"Namespace: {namespace}",
            )
        ]

    history = metadata.version_history or _model_list(
        VersionHistory,
        _first_nonempty(
            front_matter.get("version_history"),
            front_matter.get("history"),
            manifest.get("version_history"),
        ),
    )
    if not history:
        history = [
            VersionHistory(
                version=revision or "0.1.0",
                date=_generation_date(
                    {**front_matter, "generated_at": generated_at}, manifest
                ),
                author=report_producer,
                changes="Initial automated assessment report",
            )
        ]

    return metadata.model_copy(
        update={
            "title": title,
            "subtitle": (
                metadata.subtitle
                or _text(front_matter.get("subtitle"))
                or _text(manifest.get("subtitle"))
                or DEFAULT_SUBTITLE
            ),
            "lang": language,
            "report_id": report_id,
            "revision": revision,
            "namespace": namespace,
            "generated_at": generated_at,
            "engine": (
                metadata.engine
                or _text(front_matter.get("engine"))
                or document_fields.get("engine")
                or report_producer
            ),
            "producer": metadata.producer or report_producer,
            "engine_version": (
                metadata.engine_version
                or _text(front_matter.get("engine_version"))
                or _text(front_matter.get("engineVersion"))
                or document_fields.get("engine_version")
                or _text(manifest.get("engine_version"))
            ),
            "snapshot_hash": (
                metadata.snapshot_hash
                or _text(front_matter.get("snapshot_hash"))
                or _text(front_matter.get("snapshotHash"))
                or document_fields.get("snapshot_hash")
                or _text(manifest.get("snapshot_hash"))
            ),
            "authors": authors,
            "customers": customers,
            "version_history": history,
        }
    )


def _main_toc(items: Sequence[TocItem]) -> list[TocItem]:
    appendix_index = next(
        (
            index
            for index, item in enumerate(items)
            if item.level == 1
            and _is_appendix_title(item.title)
        ),
        len(items),
    )
    main = items[:appendix_index]
    result = [
        item
        for item in main
        if item.level in {2, 3}
        and re.match(r"^\s*\d+(?:\.\d+)*[.)]?\s+", item.title)
    ]
    result.extend(
        item for item in items[appendix_index:] if item.level in {1, 2}
    )
    return result


def _split_inline_appendices(markdown: str) -> tuple[str, tuple[str, ...]]:
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").splitlines(
        keepends=True
    )
    report: list[str] = []
    current_appendix: list[str] | None = None
    appendices: list[str] = []
    fence_character: str | None = None
    fence_length = 0

    for line in lines:
        stripped = line.rstrip("\n")
        fence_match = re.match(
            r"^ {0,3}(?P<fence>`{3,}|~{3,})", stripped
        )
        heading_match = None if fence_character else re.match(
            r"^ {0,3}#[ \t]+(?P<title>.*?)[ \t]*#*[ \t]*$", stripped
        )

        if (
            heading_match
            and _is_appendix_title(heading_match.group("title"))
        ):
            if current_appendix is not None:
                appendices.append("".join(current_appendix).strip())
            current_appendix = [line]
            continue

        target = current_appendix if current_appendix is not None else report
        target.append(line)

        if fence_match:
            fence = fence_match.group("fence")
            if fence_character is None:
                fence_character = fence[0]
                fence_length = len(fence)
            elif (
                fence[0] == fence_character
                and len(fence) >= fence_length
            ):
                fence_character = None
                fence_length = 0

    if current_appendix is not None:
        appendices.append("".join(current_appendix).strip())
    return "".join(report).strip(), tuple(appendices)


def _manifest_context(
    manifest_path: str | Path | None,
) -> tuple[dict[str, Any], str | None]:
    if manifest_path is None:
        return {}, None
    try:
        value = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid document manifest: {manifest_path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Invalid document manifest: {manifest_path}")
    raw_metadata = value.get("metadata")
    metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
    return metadata, _text(value.get("producer"))


def _logo_data_uri(value: Path | bytes) -> str:
    if isinstance(value, bytes):
        media_type = _logo_media_type(value)
        content = value
    else:
        logo = _resolve_logo(value)
        media_type = (
            "image/svg+xml" if logo.suffix.lower() == ".svg" else "image/png"
        )
        content = logo.read_bytes()
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


def _logo_input(
    logo: str | Path | bytes | None,
    encoded: str | None = None,
    content: bytes | None = None,
    logo_path: str | Path | None = None,
) -> Path | bytes | None:
    supplied = sum(
        value is not None for value in (logo, encoded, content, logo_path)
    )
    if supplied > 1:
        raise ValueError(
            "Specify only one of logo, logo_path, logo_bytes and logo_base64"
        )
    if isinstance(logo, (str, Path)) or logo_path is not None:
        value = logo_path if logo_path is not None else logo
        assert isinstance(value, (str, Path))
        path = Path(value).expanduser().resolve()
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Logo file not found: {path}")
        if path.suffix.lower() not in {".png", ".svg"}:
            raise ValueError("Logo must be a PNG or SVG file")
        return path
    content = logo if isinstance(logo, bytes) else content
    if content is not None:
        _logo_media_type(content)
        return content
    if encoded is None:
        return None
    value = encoded.strip()
    if value.startswith("data:"):
        try:
            header, payload = value.split(",", 1)
        except ValueError as exc:
            raise ValueError("Invalid logo data URI") from exc
        declared_type = header[5:].split(";", 1)[0]
        if declared_type not in {"image/png", "image/svg+xml"}:
            raise ValueError("Logo must be a PNG or SVG file")
        value = payload
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid base64 logo") from exc
    _logo_media_type(decoded)
    return decoded


def _logo_media_type(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    stripped = content.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<svg") or re.match(br"<\?xml[^>]*\?>\s*<svg", stripped):
        return "image/svg+xml"
    raise ValueError("Logo bytes must contain a PNG or SVG")


def _generation_date(
    front_matter: Mapping[str, Any],
    manifest_metadata: Mapping[str, Any] | None = None,
) -> date:
    manifest = manifest_metadata or {}
    raw = _first_nonempty(
        front_matter.get("generated_at"),
        front_matter.get("generation_date"),
        front_matter.get("date"),
        manifest.get("generated_at"),
        manifest.get("generationDate"),
        manifest.get("date"),
    )
    if isinstance(raw, date):
        return raw
    if raw is not None:
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            pass
    return date.today()


def _extract_document_fields(markdown: str) -> dict[str, str]:
    aliases = {
        "report_id": "report_id",
        "document_id": "report_id",
        "reportid": "report_id",
        "revision": "revision",
        "namespace": "namespace",
        "generated_at": "generated_at",
        "generated": "generated_at",
        "generation_date": "generated_at",
        "engine": "engine",
        "producer": "engine",
        "engine_version": "engine_version",
        "snapshot_hash": "snapshot_hash",
        "title": "title",
    }
    fields: dict[str, str] = {}
    for line in markdown.replace("\r\n", "\n").splitlines():
        match = re.match(r"^\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$", line)
        if not match:
            continue
        key = _plain_table_text(match.group(1)).casefold()
        key = re.sub(r"[^a-z0-9]+", "_", key).strip("_")
        canonical = aliases.get(key)
        if canonical and canonical not in fields:
            value = _plain_table_text(match.group(2))
            if value and not re.fullmatch(r"[-: ]+", value):
                fields[canonical] = value
    return fields


def _plain_table_text(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("`", "").replace("*", "").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def _extract_namespace(markdown: str) -> str:
    patterns = (
        r"^\s*\|\s*namespace\s*\|\s*`?([^`|\n]+?)`?\s*\|\s*$",
        r"^\s*(?:[-*]\s*)?(?:\*\*)?namespace(?:\*\*)?\s*[:=]\s*`?([A-Za-z0-9][\w.-]*)",
        r"\bnamespace\s*[:=]\s*`([A-Za-z0-9][\w.-]*)`",
    )
    for pattern in patterns:
        match = re.search(pattern, markdown, flags=re.IGNORECASE | re.MULTILINE)
        if match:
            return match.group(1).strip()
    return "Unspecified Namespace"


def _model_list(model: type[Any], value: Any) -> list[Any]:
    if not isinstance(value, list):
        return []
    return [model.model_validate(item) for item in value if isinstance(item, dict)]


def _first_nonempty(*values: Any) -> Any:
    return next((value for value in values if value not in (None, "", [])), None)


def _first_text(*values: Any) -> str:
    return str(_first_nonempty(*values))


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _normalize_title(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[`*_~]", "", value)).strip().casefold()


def _is_appendix_title(value: str) -> bool:
    return bool(
        re.match(
            r"^\s*(appendix|appendices|apêndice|apendice|apéndice|anexo|annesso)\b",
            value,
            flags=re.IGNORECASE,
        )
    )


def _app_version() -> str:
    try:
        return version("kubeoptix-reporter")
    except PackageNotFoundError:
        return "0.1.0"


__all__ = ("build_report_pdf", "render_markdown_pdf")
