from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from os import path as os_path
from pathlib import Path
import re
from typing import Any, Literal, Mapping
from urllib.parse import unquote, urlsplit

import yaml

from pdf_generator.models import ReportMetadata


DEFAULT_REPORTS_PATH = Path("/app/data/reports")
MANIFEST_SCHEMA_VERSION = 1
_CHECKSUM_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_APPENDIX_PATTERN = re.compile(r"_appendix(?:.*)?\.md$", re.IGNORECASE)
_INLINE_IMAGE_PATTERN = re.compile(
    r"!\[[^\]]*\]\(\s*(?:<([^>]+)>|([^\s)]+))",
    re.MULTILINE,
)
_REFERENCE_PATTERN = re.compile(
    r"^\s*\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))",
    re.MULTILINE,
)
_MEDIA_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".webp": "image/webp",
    ".md": "text/markdown",
}


class ReportLoadError(ValueError):
    pass


@dataclass(frozen=True)
class ReportComponent:
    type: Literal["report", "appendix", "asset"]
    path: Path
    logical_path: str
    ordinal: int
    media_type: str
    content: bytes
    size_bytes: int
    sha256: str

    def text(self) -> str:
        if self.type == "asset":
            raise TypeError(f"Asset component is not text: {self.logical_path}")
        try:
            return self.content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReportLoadError(
                f"Markdown component is not valid UTF-8: {self.logical_path}"
            ) from exc


@dataclass(frozen=True)
class ReportBundle:
    root: Path
    manifest_path: Path | None
    reports: tuple[ReportComponent, ...]
    appendices: tuple[ReportComponent, ...]
    assets: tuple[ReportComponent, ...]
    metadata: ReportMetadata
    asset_map: Mapping[str, Path]

    @property
    def components(self) -> tuple[ReportComponent, ...]:
        return tuple(
            sorted(
                (*self.reports, *self.appendices, *self.assets),
                key=lambda component: component.ordinal,
            )
        )

    @property
    def report(self) -> ReportComponent:
        return self.reports[0]

    @property
    def markdown(self) -> str:
        return "\n\n".join(
            component.text() for component in (*self.reports, *self.appendices)
        )

    @property
    def assets_dir(self) -> Path | None:
        if not self.assets:
            return None
        asset_roots = {
            self.root / Path(component.logical_path).parts[0]
            if len(Path(component.logical_path).parts) > 1
            else component.path.parent
            for component in self.assets
        }
        if len(asset_roots) == 1:
            return asset_roots.pop()
        parents = {component.path.parent for component in self.assets}
        if len(parents) == 1:
            return parents.pop()
        return Path(os_path.commonpath([component.path for component in self.assets]))


def load_report(
    reports_path: str | Path = DEFAULT_REPORTS_PATH,
    metadata: ReportMetadata | Mapping[str, Any] | None = None,
) -> ReportBundle:
    source = Path(reports_path).resolve()
    if source.is_file():
        if source.suffix.lower() == ".md":
            return _load_fallback_bundle(source.parent, metadata, source)
        if (
            source.name != "manifest.json"
            and not source.name.endswith(".manifest.json")
        ) or source.is_symlink():
            raise ReportLoadError(f"Invalid document manifest: {source}")
        return _load_manifest_bundle(source.parent, source, metadata)

    root = source
    if not root.is_dir():
        raise ReportLoadError(f"Reports directory not found: {root}")

    manifests = sorted(
        path
        for path in root.iterdir()
        if path.is_file()
        and (path.name == "manifest.json" or path.name.endswith(".manifest.json"))
    )
    if len(manifests) > 1:
        raise ReportLoadError(
            "Reports directory contains multiple manifests; specify one bundle"
        )

    if manifests:
        return _load_manifest_bundle(root, manifests[0], metadata)
    return _load_fallback_bundle(root, metadata)


load_report_bundle = load_report


def _load_manifest_bundle(
    root: Path,
    manifest_path: Path,
    metadata: ReportMetadata | Mapping[str, Any] | None,
) -> ReportBundle:
    manifest = _read_manifest(manifest_path)
    entries = manifest.get("components")
    if (
        manifest.get("schemaVersion") != MANIFEST_SCHEMA_VERSION
        or manifest.get("producer") != "kubeoptix-analyzer"
        or not isinstance(entries, list)
        or not entries
    ):
        raise ReportLoadError("Document manifest is incomplete")

    components: list[ReportComponent] = []
    seen_paths: set[str] = set()
    seen_ordinals: set[int] = set()
    for entry in entries:
        component = _load_manifest_component(root, entry)
        if component.logical_path in seen_paths:
            raise ReportLoadError(
                f"Duplicate manifest component path: {component.logical_path}"
            )
        if component.ordinal in seen_ordinals:
            raise ReportLoadError(
                f"Duplicate manifest component ordinal: {component.ordinal}"
            )
        seen_paths.add(component.logical_path)
        seen_ordinals.add(component.ordinal)
        components.append(component)

    components.sort(
        key=lambda component: (
            component.ordinal,
            component.type,
            component.logical_path,
        )
    )
    reports = tuple(component for component in components if component.type == "report")
    appendices = tuple(
        component for component in components if component.type == "appendix"
    )
    assets = tuple(component for component in components if component.type == "asset")
    if len(reports) != 1:
        raise ReportLoadError("Document manifest requires exactly one report")

    _validate_manifest_integrity(manifest, components)
    merged_metadata = _merge_metadata(reports[0].text(), metadata)
    return ReportBundle(
        root=root,
        manifest_path=manifest_path,
        reports=reports,
        appendices=appendices,
        assets=assets,
        metadata=merged_metadata,
        asset_map=_asset_map(root, components, reports + appendices),
    )


def _load_fallback_bundle(
    root: Path,
    metadata: ReportMetadata | Mapping[str, Any] | None,
    report_path: Path | None = None,
) -> ReportBundle:
    paths = sorted(
        (
            path
            for path in root.glob("*.md")
            if path.is_file()
            and not path.is_symlink()
            and (
                report_path is None
                or path == report_path
                or path.name == f"{report_path.stem}_appendix.md"
            )
        ),
        key=lambda path: (bool(_APPENDIX_PATTERN.search(path.name)), path.name),
    )
    if not paths:
        raise ReportLoadError(f"No Markdown reports found in: {root}")

    reports = tuple(
        _component_from_file(root, path, "report", ordinal)
        for ordinal, path in enumerate(paths)
        if not _APPENDIX_PATTERN.search(path.name)
    )
    appendices = tuple(
        _component_from_file(root, path, "appendix", ordinal)
        for ordinal, path in enumerate(paths)
        if _APPENDIX_PATTERN.search(path.name)
    )
    if not reports:
        raise ReportLoadError("Standalone report bundle requires a main Markdown file")

    markdown_components = (*reports, *appendices)
    merged_metadata = _merge_metadata(reports[0].text(), metadata)
    asset_components = _discover_fallback_assets(root, reports, markdown_components)
    return ReportBundle(
        root=root,
        manifest_path=None,
        reports=reports,
        appendices=appendices,
        assets=tuple(asset_components),
        metadata=merged_metadata,
        asset_map=_asset_map(root, asset_components, markdown_components),
    )


def _read_manifest(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ReportLoadError(f"Document manifest cannot be a symlink: {path.name}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReportLoadError(f"Invalid document manifest: {path.name}") from exc
    if not isinstance(value, dict):
        raise ReportLoadError("Document manifest must be a JSON object")
    return value


def _load_manifest_component(root: Path, entry: object) -> ReportComponent:
    if not isinstance(entry, dict):
        raise ReportLoadError("Invalid manifest component")

    component_type = entry.get("type")
    logical_path = entry.get("path")
    ordinal = entry.get("ordinal")
    media_type = entry.get("mediaType")
    size_bytes = entry.get("sizeBytes")
    checksum = entry.get("sha256")
    if (
        component_type not in {"report", "appendix", "asset"}
        or not isinstance(logical_path, str)
        or not _is_int(ordinal)
        or ordinal < 0
        or not isinstance(media_type, str)
        or not _is_int(size_bytes)
        or size_bytes < 0
        or not isinstance(checksum, str)
        or not _CHECKSUM_PATTERN.fullmatch(checksum)
    ):
        raise ReportLoadError("Invalid manifest component")

    path = _resolve_logical_path(root, logical_path)
    if not path.is_file() or path.is_symlink():
        raise ReportLoadError(f"Invalid package component: {logical_path}")
    content = path.read_bytes()
    actual_checksum = hashlib.sha256(content).hexdigest()
    actual_media_type = _MEDIA_TYPES.get(path.suffix.lower())
    if (
        len(content) != size_bytes
        or actual_checksum != checksum.lower()
        or actual_media_type != media_type
    ):
        raise ReportLoadError(f"Manifest checksum mismatch: {logical_path}")
    if component_type in {"report", "appendix"} and not content:
        raise ReportLoadError(f"Markdown component cannot be empty: {logical_path}")

    return ReportComponent(
        type=component_type,
        path=path,
        logical_path=logical_path,
        ordinal=ordinal,
        media_type=media_type,
        content=content,
        size_bytes=size_bytes,
        sha256=actual_checksum,
    )


def _component_from_file(
    root: Path,
    path: Path,
    component_type: Literal["report", "appendix", "asset"],
    ordinal: int,
) -> ReportComponent:
    content = path.read_bytes()
    logical_path = path.relative_to(root).as_posix()
    media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return ReportComponent(
        type=component_type,
        path=path,
        logical_path=logical_path,
        ordinal=ordinal,
        media_type=media_type,
        content=content,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def _discover_fallback_assets(
    root: Path,
    reports: tuple[ReportComponent, ...],
    markdown_components: tuple[ReportComponent, ...],
) -> list[ReportComponent]:
    discovered: set[Path] = set()
    for report in reports:
        assets_dir = root / f"{report.path.stem}_assets"
        if assets_dir.is_dir() and not assets_dir.is_symlink():
            discovered.update(
                path
                for path in assets_dir.rglob("*")
                if path.is_file() and not path.is_symlink()
            )

    generic_assets = root / "assets"
    if generic_assets.is_dir() and not generic_assets.is_symlink():
        discovered.update(
            path
            for path in generic_assets.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    for component in markdown_components:
        for target in _image_targets(component.text()):
            candidate = _resolve_local_reference(root, component.path.parent, target)
            if candidate is not None and candidate.is_file():
                discovered.add(candidate)

    return [
        _component_from_file(root, path, "asset", ordinal)
        for ordinal, path in enumerate(
            sorted(discovered, key=lambda item: item.relative_to(root).as_posix()),
            start=len(markdown_components),
        )
    ]


def _asset_map(
    root: Path,
    components: tuple[ReportComponent, ...] | list[ReportComponent],
    markdown_components: tuple[ReportComponent, ...],
) -> Mapping[str, Path]:
    result: dict[str, Path] = {
        component.logical_path: component.path
        for component in components
        if component.type == "asset"
    }
    for markdown_component in markdown_components:
        for target in _image_targets(markdown_component.text()):
            candidate = _resolve_local_reference(
                root, markdown_component.path.parent, target
            )
            if candidate is not None and candidate.is_file():
                result[target] = candidate
    return result


def _image_targets(markdown: str) -> tuple[str, ...]:
    targets: set[str] = set()
    for pattern in (_INLINE_IMAGE_PATTERN, _REFERENCE_PATTERN):
        for match in pattern.finditer(markdown):
            target = match.group(1) or match.group(2)
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or target.startswith(("#", "/")):
                continue
            targets.add(unquote(parsed.path))
    return tuple(sorted(targets))


def _resolve_local_reference(
    root: Path, markdown_dir: Path, target: str
) -> Path | None:
    try:
        candidate = _resolve_logical_path(markdown_dir, target)
        candidate.relative_to(root.resolve())
    except ReportLoadError:
        return None
    except ValueError:
        return None
    return candidate


def _resolve_logical_path(root: Path, logical_path: str) -> Path:
    relative = Path(logical_path)
    if (
        not logical_path
        or relative.is_absolute()
        or "\\" in logical_path
        or logical_path.startswith("~")
    ):
        raise ReportLoadError("Component path must be relative")
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ReportLoadError("Component path escapes the bundle") from exc
    return resolved


def _validate_manifest_integrity(
    manifest: Mapping[str, Any], components: list[ReportComponent]
) -> None:
    entries = [
        {
            "type": component.type,
            "path": component.logical_path,
            "ordinal": component.ordinal,
            "mediaType": component.media_type,
            "sizeBytes": component.size_bytes,
            "sha256": component.sha256,
        }
        for component in components
    ]
    expected_manifest_checksum = hashlib.sha256(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if (
        manifest.get("manifestSha256") != expected_manifest_checksum
        or manifest.get("sizeBytes")
        != sum(component.size_bytes for component in components)
    ):
        raise ReportLoadError("Document manifest integrity check failed")


def _merge_metadata(
    markdown: str,
    supplied: ReportMetadata | Mapping[str, Any] | None,
) -> ReportMetadata:
    if isinstance(supplied, ReportMetadata):
        values = supplied.model_dump(exclude_none=True)
    elif supplied is None:
        values = {}
    else:
        values = dict(supplied)

    if values.get("title") is None:
        front_matter = _front_matter(markdown)
        title = front_matter.get("title")
        if title is not None:
            values["title"] = str(title)
    return ReportMetadata.model_validate(values)


def _front_matter(markdown: str) -> dict[str, Any]:
    normalized = markdown.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}
    closing = normalized.find("\n---\n", 4)
    if closing == -1:
        return {}
    try:
        value = yaml.safe_load(normalized[4:closing])
    except yaml.YAMLError as exc:
        raise ReportLoadError("Invalid YAML front matter") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ReportLoadError("YAML front matter must be a mapping")
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
