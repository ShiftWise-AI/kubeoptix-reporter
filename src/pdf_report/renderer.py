import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from unicodedata import normalize

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markdown_it.token import Token
from weasyprint import HTML

from src.pdf_report.models import ReportMetadata, ReportSection
from wrapper.i18n import format_document_date, translate

FRONT_MATTER_RE = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n.*?\r?\n(?:---|\.\.\.)[ \t]*\r?\n",
    re.DOTALL,
)
ANCHOR_MARKER_RE = re.compile(
    r"(?m)^KOPTIXPDFANCHOR(?P<id>KOPTIX[A-Z0-9]+)[ \t]*$"
)
ATX_HEADING_RE = re.compile(
    r"^(?P<level>#{1,6})[ \t]+(?P<title>.*?)[ \t]*$"
)
FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")
INLINE_MARKUP_RE = re.compile(r"[`*_~]")
EXPLICIT_ID_RE = re.compile(r"[ \t]+\{#[^}]+\}[ \t]*$")
APPENDIX_RE = re.compile(
    r"\b(appendix|appendices|apêndice|apêndices|apéndice|apéndices|appendice|appendici)\b",
    re.IGNORECASE,
)


class ReportRenderError(RuntimeError):
    pass


@dataclass
class TableOfContentsEntry:
    id: str
    title: str
    level: int
    children: list["TableOfContentsEntry"] = field(default_factory=list)


class ReportPDFGenerator:
    def __init__(
        self,
        metadata: ReportMetadata | dict[str, Any],
        markdown: str | Path,
        *,
        base_url: str | Path | None = None,
        template_dir: str | Path | None = None,
    ) -> None:
        self.metadata = (
            metadata
            if isinstance(metadata, ReportMetadata)
            else ReportMetadata.model_validate(metadata)
        )
        if isinstance(markdown, Path):
            if not markdown.is_file():
                raise FileNotFoundError(f"Markdown não encontrado: {markdown}")
            self.markdown = markdown.read_text(encoding="utf-8")
            self.base_url = base_url or markdown.parent.resolve()
        else:
            self.markdown = markdown
            self.base_url = base_url or Path.cwd()
        package_templates = Path(__file__).resolve().parent / "templates"
        self.template_dir = (
            Path(template_dir).resolve() if template_dir else package_templates
        )
        self.environment = Environment(
            loader=FileSystemLoader(self.template_dir),
            autoescape=select_autoescape(("html", "xml")),
        )

    @staticmethod
    def _slug(value: str) -> str:
        ascii_value = normalize("NFKD", value).encode("ascii", "ignore").decode()
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_value).strip("-").lower()
        return slug or "section"

    def _markdown_parser(self) -> MarkdownIt:
        parser = MarkdownIt("commonmark", {"html": True})
        parser.enable(["table", "strikethrough"])
        return parser

    @staticmethod
    def _has_wide_table(tokens: list[Token]) -> bool:
        in_header_row = False
        header_columns = 0
        for token in tokens:
            if token.type == "thead_open":
                in_header_row = True
                header_columns = 0
            elif token.type == "th_open" and in_header_row:
                header_columns += 1
            elif token.type == "tr_close" and in_header_row:
                if header_columns >= 7:
                    return True
                in_header_row = False
        return False

    def _section_chunks(self, markdown: str) -> list[tuple[str, int, str]]:
        content = FRONT_MATTER_RE.sub("", markdown, count=1).lstrip("\n")
        content = ANCHOR_MARKER_RE.sub(
            lambda match: (
                f'<span class="section-anchor" id="{match.group("id").lower()}"></span>'
            ),
            content,
        )
        chunks: list[tuple[str, int, str]] = []
        current: list[str] = []
        current_level = 1
        current_title = ""
        fence: str | None = None

        def flush() -> None:
            if not any(line.strip() for line in current):
                return
            chunks.append(("\n".join(current).strip(), current_level, current_title))

        for line in content.splitlines():
            fence_match = FENCE_RE.match(line)
            if fence_match is not None:
                marker = fence_match.group("fence")[0]
                fence = None if fence == marker else marker
            heading = ATX_HEADING_RE.match(line) if fence is None else None
            if heading is not None:
                flush()
                current = []
                current_level = len(heading.group("level"))
                current_title = EXPLICIT_ID_RE.sub("", heading.group("title")).strip()
            current.append(line)
        flush()

        if not chunks:
            return []
        return chunks

    def parse_sections(self) -> list[ReportSection]:
        parser = self._markdown_parser()
        sections: list[ReportSection] = []
        used_ids: dict[str, int] = {}
        appendix_level: int | None = None
        for index, (markdown, level, raw_title) in enumerate(
            self._section_chunks(self.markdown), start=1
        ):
            title = INLINE_MARKUP_RE.sub("", raw_title).strip() or f"Section {index}"
            if appendix_level is not None and level <= appendix_level:
                appendix_level = None
            title_is_appendix = bool(APPENDIX_RE.search(title))
            is_appendix = appendix_level is not None or title_is_appendix
            if title_is_appendix and appendix_level is None:
                appendix_level = level
            root_id = self._slug(title)
            occurrence = used_ids.get(root_id, 0)
            used_ids[root_id] = occurrence + 1
            section_id = f"{root_id}-{occurrence + 1}" if occurrence else root_id
            tokens = parser.parse(markdown)
            heading_token = next(
                (
                    token
                    for token in tokens
                    if token.type == "heading_open" and token.tag == f"h{level}"
                ),
                None,
            )
            if heading_token is not None:
                heading_token.attrSet("id", section_id)
            sections.append(
                ReportSection(
                    id=section_id,
                    title=title,
                    level=level,
                    content_html=parser.renderer.render(tokens, parser.options, {}),
                    is_appendix=is_appendix,
                    is_landscape=is_appendix and self._has_wide_table(tokens),
                )
            )
        return sections

    @staticmethod
    def _table_of_contents(
        sections: list[ReportSection],
    ) -> list[TableOfContentsEntry]:
        roots: list[TableOfContentsEntry] = []
        parents: list[TableOfContentsEntry] = []
        for section in sections:
            if section.level > 3:
                continue
            entry = TableOfContentsEntry(
                id=section.id,
                title=section.title,
                level=section.level,
            )
            while parents and parents[-1].level >= entry.level:
                parents.pop()
            if parents:
                parents[-1].children.append(entry)
            else:
                roots.append(entry)
            parents.append(entry)
        return roots

    def _template_context(self) -> dict[str, Any]:
        sections = self.parse_sections()
        metadata = self.metadata.model_copy(update={"sections": sections})
        participants = cast(dict[str, str], translate(metadata.locale, "participants"))
        version_history = cast(
            dict[str, str], translate(metadata.locale, "version_history")
        )
        governance = cast(dict[str, str], translate(metadata.locale, "governance"))
        terms = cast(dict[str, Any], translate(metadata.locale, "terms"))
        current_version = (
            metadata.revision
            or (metadata.version_history[-1].version if metadata.version_history else "")
        )
        generation_date = metadata.document_date or format_document_date(
            metadata.locale, datetime.now()
        )
        client_identifier = (
            metadata.customer.contract_id
            or metadata.customer.company
            or metadata.customer.name
            or metadata.project
        )
        project_identifier = (
            metadata.customer.contract_id or metadata.project or metadata.report_id
        )
        return {
            "report": metadata,
            "toc": self._table_of_contents(sections),
            "logo_data_uri": metadata.logo_data_uri(),
            "generation_date": generation_date,
            "current_version": current_version,
            "client_identifier": client_identifier,
            "project_identifier": project_identifier,
            "styles": (self.template_dir / "styles.css").read_text(encoding="utf-8"),
            "labels": {
                "toc": translate(metadata.locale, "toc_title"),
                "participants": participants,
                "version_history": version_history,
                "governance": governance,
                "terms": terms,
                "document": cast(
                    dict[str, str], translate(metadata.locale, "document_labels")
                ),
            },
        }

    def render_html(self) -> str:
        try:
            template = self.environment.get_template("report.html")
            return template.render(**self._template_context())
        except OSError as exc:
            raise ReportRenderError(f"Não foi possível carregar o template: {exc}") from exc

    def generate_pdf(self, output_path: str | Path) -> Path:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        html = self.render_html()
        try:
            HTML(string=html, base_url=str(self.base_url)).write_pdf(str(output))
        except (OSError, ValueError) as exc:
            raise ReportRenderError("Não foi possível renderizar o PDF") from exc
        if not output.is_file() or output.stat().st_size == 0:
            raise ReportRenderError("O PDF não foi gerado")
        return output

    def render_pdf(self, output_path: str | Path) -> Path:
        return self.generate_pdf(output_path)
