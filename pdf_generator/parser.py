from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal, Mapping, NamedTuple
from urllib.parse import quote

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.anchors import anchors_plugin
import yaml

if TYPE_CHECKING:
    from pdf_generator.loader import ReportBundle


SectionType = Literal["title", "section", "subsection"]
_REFERENCE_DEFINITION_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*)\[(?P<label>[^\]\n]+)\]:[ \t]*"
    r"(?:(?P<angle><)(?P<angle_destination>[^>\n]+)>|"
    r"(?P<destination>[^\s]+))",
    re.MULTILINE,
)
_FENCE_PATTERN = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")
_NAVIGATION_HEADING_PATTERN = re.compile(
    r"^ {0,3}###[ \t]+Report[ \t]+navigation[ \t]*#*[ \t]*$",
    re.IGNORECASE,
)
_HEADING_PATTERN = re.compile(r"^ {0,3}(?P<marks>#{1,3})[ \t]+")
_TABLE_CELL_PATTERN = re.compile(
    r"<td\b[^>]*>.*?</td>", re.IGNORECASE | re.DOTALL
)
_TABLE_PATTERN = re.compile(
    r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL
)
_TABLE_ROW_CELL_PATTERN = re.compile(r"<t[hd]\b[^>]*>", re.IGNORECASE)
_CODE_PATTERN = re.compile(
    r"<code\b[^>]*>.*?</code>", re.IGNORECASE | re.DOTALL
)
_CODE_BREAK_PATTERN = re.compile(r"([/.\-_,=])")
_ASSET_ID_PATTERN = re.compile(r"[^a-z0-9]+")

_EMOJI_REPLACEMENTS = {
    "🔴": ("●", "critical", "red"),
    "🟠": ("▲", "high", "orange"),
    "🟡": ("◆", "medium", "yellow"),
    "🔵": ("■", "info", "blue"),
    "🟢": ("✔", "success", "green"),
    "⚪": ("○", "neutral", "white"),
}
_STATUS_EMOJI_PATTERN = re.compile("|".join(_EMOJI_REPLACEMENTS))


@dataclass(frozen=True)
class TocItem:
    level: int
    title: str
    slug: str
    section_type: SectionType


class ParsedMarkdown(NamedTuple):
    metadata: dict[str, Any]
    html: str
    toc: list[TocItem]


def parse_markdown(
    markdown: str,
    assets_dir: str | Path | None = None,
    *,
    manifest_path: str | Path | None = None,
    asset_map: Mapping[str, str | Path] | None = None,
    remove_first_h1: str | None = None,
    heading_id_prefix: str | None = None,
) -> ParsedMarkdown:
    metadata, content = extract_front_matter(markdown)
    if remove_first_h1 is not None:
        content = _remove_first_matching_h1(content, remove_first_h1)
    content = _remove_report_navigation(content)
    assets = _collect_asset_paths(assets_dir, manifest_path, asset_map)
    content, image_replacements = _optimize_reference_images(content, assets)

    parser = MarkdownIt("gfm-like", {"html": False, "linkify": False}).use(
        anchors_plugin,
        min_level=1,
        max_level=3,
        permalink=False,
    )
    tokens = parser.parse(content)
    _replace_optimized_image_sources(tokens, image_replacements)
    if heading_id_prefix:
        _prefix_heading_ids(tokens, heading_id_prefix)
    toc = _toc(tokens)
    _replace_status_emoji_tokens(tokens)
    html = parser.renderer.render(tokens, parser.options, {})
    html = _mark_seven_column_tables(html)
    html = _break_long_table_code(html)
    return ParsedMarkdown(metadata=metadata, html=html, toc=toc)


def parse_report(bundle: ReportBundle) -> ParsedMarkdown:
    return parse_markdown(
        bundle.markdown,
        assets_dir=bundle.assets_dir,
        manifest_path=bundle.manifest_path,
        asset_map=bundle.asset_map,
    )


def extract_front_matter(markdown: str) -> tuple[dict[str, Any], str]:
    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    if not normalized.startswith("---\n"):
        return {}, normalized

    closing = normalized.find("\n---\n", 4)
    if closing == -1 and normalized.endswith("\n---"):
        closing = len(normalized) - 4
    if closing == -1:
        raise ValueError("YAML front matter is not closed")

    try:
        value = yaml.safe_load(normalized[4:closing])
    except yaml.YAMLError as exc:
        raise ValueError("Invalid YAML front matter") from exc
    if value is None:
        metadata: dict[str, Any] = {}
    elif isinstance(value, dict):
        metadata = dict(value)
    else:
        raise ValueError("YAML front matter must be a mapping")

    content_start = closing + 4
    if normalized[closing : closing + 5] == "\n---\n":
        content_start = closing + 5
    return metadata, normalized[content_start:]


def _remove_first_matching_h1(markdown: str, expected_title: str) -> str:
    lines = markdown.splitlines(keepends=True)
    fence_character: str | None = None
    fence_length = 0
    expected = _normalize_heading_title(expected_title)

    for index, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        fence_match = _FENCE_PATTERN.match(stripped)
        if fence_match:
            fence = fence_match.group("fence")
            if fence_character is None:
                fence_character = fence[0]
                fence_length = len(fence)
            elif fence[0] == fence_character and len(fence) >= fence_length:
                fence_character = None
                fence_length = 0
            continue
        if fence_character is not None:
            continue
        match = re.match(r"^ {0,3}#[ \t]+(?P<title>.*?)[ \t]*#*[ \t]*$", stripped)
        if match and _normalize_heading_title(match.group("title")) == expected:
            del lines[index]
            if index < len(lines) and not lines[index].strip():
                del lines[index]
            break
    return "".join(lines)


def _normalize_heading_title(value: str) -> str:
    plain = re.sub(r"[`*_~]", "", value)
    plain = re.sub(r"<[^>]+>", "", plain)
    return re.sub(r"\s+", " ", plain).strip().casefold()


def _remove_report_navigation(markdown: str) -> str:
    lines = markdown.splitlines(keepends=True)
    result: list[str] = []
    skipping = False
    fence_character: str | None = None
    fence_length = 0

    for line in lines:
        stripped = line.rstrip("\r\n")
        fence_match = _FENCE_PATTERN.match(stripped)
        if fence_match:
            fence = fence_match.group("fence")
            if fence_character is None:
                fence_character = fence[0]
                fence_length = len(fence)
            elif fence[0] == fence_character and len(fence) >= fence_length:
                fence_character = None
                fence_length = 0
            if not skipping:
                result.append(line)
            continue

        if fence_character is None:
            if skipping:
                heading_match = _HEADING_PATTERN.match(stripped)
                if heading_match:
                    skipping = False
                else:
                    continue
            if _NAVIGATION_HEADING_PATTERN.fullmatch(stripped):
                skipping = True
                continue
        elif not skipping:
            result.append(line)
            continue

        if not skipping:
            result.append(line)
    return "".join(result)


def _collect_asset_paths(
    assets_dir: str | Path | None,
    manifest_path: str | Path | None,
    asset_map: Mapping[str, str | Path] | None,
) -> tuple[Path, ...]:
    paths: dict[Path, None] = {}

    def add(path: str | Path) -> None:
        candidate = Path(path)
        if candidate.is_file() and not candidate.is_symlink():
            paths[candidate.resolve()] = None

    if asset_map is not None:
        for path in asset_map.values():
            add(path)

    if manifest_path is not None:
        _add_manifest_assets(Path(manifest_path), add)

    if assets_dir is not None:
        source = Path(assets_dir)
        if source.is_file():
            _add_manifest_assets(source, add)
        elif source.is_dir() and not source.is_symlink():
            manifests = sorted(source.glob("*.manifest.json"))
            if len(manifests) == 1:
                _add_manifest_assets(manifests[0], add)
            elif source.name.endswith("_assets"):
                for path in source.rglob("*"):
                    add(path)

    return tuple(sorted(paths, key=lambda path: str(path)))


def _add_manifest_assets(
    manifest_path: Path, add: Callable[[str | Path], None]
) -> None:
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return
    if not isinstance(manifest, dict) or not isinstance(
        manifest.get("components"), list
    ):
        return

    root = manifest_path.parent.resolve()
    for component in manifest["components"]:
        if not isinstance(component, dict) or component.get("type") != "asset":
            continue
        logical_path = component.get("path")
        if not isinstance(logical_path, str):
            continue
        relative = Path(logical_path)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        add(candidate)


def _optimize_reference_images(
    markdown: str, assets: Iterable[Path]
) -> tuple[str, dict[str, str]]:
    assets_by_id: dict[str, list[Path]] = {}
    for asset in assets:
        if asset.suffix.lower() not in {".png", ".svg"}:
            continue
        assets_by_id.setdefault(_asset_id(asset.stem), []).append(asset)

    replacements: dict[str, str] = {}

    def replace_reference(match: re.Match[str]) -> str:
        group_name = (
            "angle_destination" if match.group("angle_destination") else "destination"
        )
        destination = match.group(group_name)
        if not destination.lower().startswith("data:image/"):
            return match.group(0)

        asset = _find_equivalent_asset(match.group("label"), assets_by_id)
        if asset is None:
            return match.group(0)

        placeholder = f"https://kubeoptix.invalid/assets/{quote(match.group('label'))}"
        replacements[placeholder] = asset.as_uri()
        start, end = match.span(group_name)
        relative_start = start - match.start()
        relative_end = end - match.start()
        original = match.group(0)
        return original[:relative_start] + placeholder + original[relative_end:]

    return _REFERENCE_DEFINITION_PATTERN.sub(replace_reference, markdown), replacements


def _find_equivalent_asset(
    label: str, assets_by_id: Mapping[str, list[Path]]
) -> Path | None:
    identifier = _asset_id(label)
    candidates = {
        identifier,
        *(identifier.removeprefix(prefix) for prefix in ("fig_", "figure_")),
    }
    for candidate in candidates:
        matches = assets_by_id.get(candidate, [])
        if matches:
            return min(
                matches,
                key=lambda path: (path.suffix.lower() != ".svg", str(path)),
            )
    return None


def _asset_id(value: str) -> str:
    normalized = _ASSET_ID_PATTERN.sub("_", value.casefold()).strip("_")
    return normalized


def _replace_optimized_image_sources(
    tokens: list[Any], replacements: Mapping[str, str]
) -> None:
    if not replacements:
        return
    for token in tokens:
        children = token.children
        if children:
            for child in children:
                if child.type == "image":
                    source = child.attrGet("src")
                    if source in replacements:
                        child.attrSet("src", replacements[source])


def _prefix_heading_ids(tokens: list[Any], prefix: str) -> None:
    for token in tokens:
        if token.type != "heading_open":
            continue
        slug = str(token.attrGet("id") or "")
        if slug:
            token.attrSet("id", f"{prefix}{slug}")


def _toc(tokens: list[Any]) -> list[TocItem]:
    items: list[TocItem] = []
    for index, token in enumerate(tokens[:-1]):
        if token.type != "heading_open" or token.tag not in {"h1", "h2", "h3"}:
            continue
        inline = tokens[index + 1]
        if inline.type != "inline":
            continue
        level = int(token.tag[1])
        slug = str(token.attrGet("id") or "")
        items.append(
            TocItem(
                level=level,
                title=_inline_text(inline),
                slug=slug,
                section_type=_section_type(level),
            )
        )
    return items


def _inline_text(token: Any) -> str:
    values: list[str] = []
    for child in token.children or []:
        if child.type in {"text", "code_inline", "emoji"}:
            values.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            values.append(" ")
        elif child.type == "image":
            values.append(child.content)
    return "".join(values).strip()


def _section_type(level: int) -> SectionType:
    if level == 1:
        return "title"
    if level == 2:
        return "section"
    return "subsection"


def _replace_status_emoji_tokens(tokens: list[Token]) -> None:
    for token in tokens:
        children = token.children
        if not children:
            continue
        token.children = _replace_status_emoji_children(children)


def _replace_status_emoji_children(children: list[Token]) -> list[Token]:
    replaced: list[Token] = []
    for child in children:
        if child.children:
            child.children = _replace_status_emoji_children(child.children)
        if child.type != "text" or not _STATUS_EMOJI_PATTERN.search(child.content):
            replaced.append(child)
            continue

        position = 0
        for match in _STATUS_EMOJI_PATTERN.finditer(child.content):
            if match.start() > position:
                text = Token("text", "", 0, level=child.level)
                text.content = child.content[position : match.start()]
                replaced.append(text)
            symbol, semantic, color = _EMOJI_REPLACEMENTS[match.group(0)]
            indicator = Token("html_inline", "", 0, level=child.level)
            indicator.content = (
                f'<span class="status-indicator status-{semantic} status-{color}" '
                f'aria-label="{semantic}" role="img">{symbol}</span>'
            )
            replaced.append(indicator)
            position = match.end()
        if position < len(child.content):
            text = Token("text", "", 0, level=child.level)
            text.content = child.content[position:]
            replaced.append(text)
    return replaced


def _break_long_table_code(html: str) -> str:
    def break_cell(match: re.Match[str]) -> str:
        cell = match.group(0)

        def break_code(code_match: re.Match[str]) -> str:
            code = code_match.group(0)
            opening_end = code.index(">") + 1
            closing_start = code.rfind("</")
            if len(re.sub(r"<[^>]+>", "", code[opening_end:closing_start])) <= 16:
                return code
            return (
                code[:opening_end]
                + _CODE_BREAK_PATTERN.sub(r"\1<wbr>", code[opening_end:closing_start])
                + code[closing_start:]
            )

        chunks = re.split(
            r"(<pre\b[^>]*>.*?</pre>)",
            cell,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return "".join(
            chunk
            if chunk.lower().lstrip().startswith("<pre")
            else _CODE_PATTERN.sub(break_code, chunk)
            for chunk in chunks
        )

    return _TABLE_CELL_PATTERN.sub(break_cell, html)


def _mark_seven_column_tables(html: str) -> str:
    def mark_table(match: re.Match[str]) -> str:
        table = match.group(0)
        first_row_end = table.find("</tr>")
        first_row = table if first_row_end == -1 else table[:first_row_end]
        if len(_TABLE_ROW_CELL_PATTERN.findall(first_row)) != 7:
            return table
        return re.sub(
            r"<table\b",
            '<table class="seven-column-table"',
            table,
            count=1,
            flags=re.IGNORECASE,
        )

    return _TABLE_PATTERN.sub(mark_table, html)
