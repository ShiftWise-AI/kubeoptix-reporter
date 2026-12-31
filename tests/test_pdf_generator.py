import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re

import pytest

from pdf_generator.loader import ReportLoadError, load_report
from pdf_generator.models import DEFAULT_LOGO_PATH, ReportMetadata
from pdf_generator.parser import parse_markdown


def test_metadata_uses_only_an_existing_custom_logo(tmp_path: Path) -> None:
    logo = tmp_path / "logo.svg"
    logo.write_text("<svg/>", encoding="utf-8")

    assert ReportMetadata(logo_path=logo).logo_path == logo
    assert (
        ReportMetadata(logo_path=tmp_path / "missing.svg").logo_path
        == DEFAULT_LOGO_PATH
    )


def test_loader_falls_back_to_markdown_and_maps_relative_assets(
    tmp_path: Path,
) -> None:
    (tmp_path / "report.md").write_text(
        "---\ntitle: Front matter title\n---\n# Report\n\n![Chart](report_assets/chart.png)\n",
        encoding="utf-8",
    )
    (tmp_path / "report_appendix.md").write_text(
        "# Appendix\n", encoding="utf-8"
    )
    assets = tmp_path / "report_assets"
    assets.mkdir()
    (assets / "chart.png").write_bytes(b"png")

    bundle = load_report(tmp_path)

    assert bundle.metadata.title == "Front matter title"
    assert [item.path.name for item in bundle.components[:2]] == [
        "report.md",
        "report_appendix.md",
    ]
    assert bundle.asset_map["report_assets/chart.png"] == assets / "chart.png"
    assert bundle.assets_dir == assets


def test_loader_validates_and_sorts_manifest_components(tmp_path: Path) -> None:
    report = tmp_path / "report.md"
    appendix = tmp_path / "report_appendix.md"
    asset = tmp_path / "report_assets" / "chart.png"
    report.write_text(
        "---\ntitle: Manifest report\n---\n# Report\n\n![Chart](report_assets/chart.png)\n",
        encoding="utf-8",
    )
    appendix.write_text("# Appendix\n", encoding="utf-8")
    asset.parent.mkdir()
    asset.write_bytes(b"png")

    entries = [
        _manifest_entry("appendix", appendix, tmp_path, 1),
        _manifest_entry("asset", asset, tmp_path, 2),
        _manifest_entry("report", report, tmp_path, 0),
    ]
    ordered_entries = sorted(entries, key=lambda item: item["ordinal"])
    manifest = {
        "schemaVersion": 1,
        "producer": "kubeoptix-analyzer",
        "manifestSha256": hashlib.sha256(
            json.dumps(
                ordered_entries, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest(),
        "sizeBytes": sum(item["sizeBytes"] for item in ordered_entries),
        "components": entries,
    }
    (tmp_path / "report.manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    bundle = load_report(tmp_path)

    assert [item.type for item in bundle.components] == [
        "report",
        "appendix",
        "asset",
    ]
    assert [item.path for item in bundle.reports] == [report]
    assert [item.path for item in bundle.appendices] == [appendix]


def test_loader_rejects_manifest_checksum_changes(tmp_path: Path) -> None:
    report = tmp_path / "report.md"
    report.write_text("# Report\n", encoding="utf-8")
    entry = _manifest_entry("report", report, tmp_path, 0)
    manifest = {
        "schemaVersion": 1,
        "producer": "kubeoptix-analyzer",
        "manifestSha256": hashlib.sha256(
            json.dumps([entry], ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest(),
        "sizeBytes": entry["sizeBytes"],
        "components": [entry],
    }
    (tmp_path / "report.manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    report.write_text("# Changed\n", encoding="utf-8")

    with pytest.raises(ReportLoadError, match="checksum mismatch"):
        load_report(tmp_path)


def test_parser_removes_front_matter_navigation_and_builds_toc() -> None:
    parsed = parse_markdown(
        "---\ntitle: Report\nlang: pt-BR\ndir: ltr\n---\n"
        "# Report\n\n"
        "### Report navigation\n\n- [Findings](#findings)\n\n"
        "## Findings\n\n### Repeated heading\n\n"
        "## Findings\n"
    )

    assert parsed.metadata == {
        "title": "Report",
        "lang": "pt-BR",
        "dir": "ltr",
    }
    assert "Report navigation" not in parsed.html
    assert [(item.level, item.slug) for item in parsed.toc] == [
        (1, "report"),
        (2, "findings"),
        (3, "repeated-heading"),
        (2, "findings-1"),
    ]


def test_parser_optimizes_reference_image_and_sanitizes_html(
    tmp_path: Path,
) -> None:
    assets = tmp_path / "report_assets"
    assets.mkdir()
    image = assets / "findings_pareto.svg"
    image.write_text("<svg/>", encoding="utf-8")
    data_uri = "data:image/png;base64," + ("A" * 1000)

    parsed = parse_markdown(
        "# 🔴 Findings\n\n"
        "![Pareto][fig-findings-pareto]\n\n"
        f"[fig-findings-pareto]: {data_uri}\n\n"
        "| Resource | Path |\n| --- | --- |\n"
        "| Pod | `/a.long/path-name_value,part=1` |\n"
        "<script>alert(1)</script>",
        assets,
    )

    assert f'src="{image.as_uri()}"' in parsed.html
    assert data_uri not in parsed.html
    assert 'class="ko-badge status-indicator status-critical status-red"' in parsed.html
    assert "/<wbr>" in parsed.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in parsed.html
    assert parsed.toc[0].title == "🔴 Findings"


def test_parser_preserves_fenced_code_whitespace_without_word_breaks() -> None:
    parsed = parse_markdown(
        "## 6. Scaling\n\n"
        "```yaml\n"
        "spec:\n"
        "  minReplicas: 2\n"
        "  metrics:\n"
        "    - type: Resource\n"
        "```\n"
        "| Resource | Path |\n"
        "| --- | --- |\n"
        "| Pod | `/api/v1/namespaces/demo` |\n"
    )

    assert "spec:\n  minReplicas: 2\n  metrics:\n    - type: Resource" in parsed.html
    assert "<pre><code" in parsed.html
    pre = parsed.html.split("<pre>", 1)[1].split("</pre>", 1)[0]
    assert "<wbr>" not in pre
    assert "/<wbr>api" in parsed.html


def test_navigation_cleanup_keeps_eof_image_references_and_code() -> None:
    parsed = parse_markdown(
        "![Chart][fig-chart]\n\n"
        "```text\n### Navegação do relatório\n  untouched: /a-b\n```\n\n"
        "### Navegação do relatório\n\n- [Item](#item)\n\n"
        "[fig-chart]: data:image/png;base64,AAAA\n"
    )
    assert 'src="data:image/png;base64,AAAA"' in parsed.html
    assert "### Navegação do relatório\n  untouched: /a-b\n" in parsed.html
    assert "<wbr>" not in parsed.html


def test_final_html_preserves_yaml_figures_badges_and_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pdf_generator.renderer as renderer

    rendered: list[str] = []

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered.append(str(kwargs["string"]))

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return b"%PDF"

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    yaml = (
        "kind: HorizontalPodAutoscaler\n"
        "spec:\n"
        "  behavior:\n"
        "    scaleUp:\n"
        "      policies:\n"
        "        - type: Pods\n"
        "          value: 1\n"
    )
    markdown = (
        "# Report\n\n"
        "### Navegação do relatório\n\n- [Item](#item)\n\n"
        "## 🔴 Item\n\n"
        "```yaml\n" + yaml + "```\n\n"
        "Inline `/a:b`.\n\n"
        "![Chart][fig-chart]\n\n"
        "_*Legenda:* 🔴 🟠 🟡 🔵 🟢 ⚪_\n\n"
        "| Probes |\n| --- |\n| 🟢 R·🟠 L·🟠 S |\n\n"
        "_Legenda de probes: 🟢 configurada, 🟠 ausente._\n\n"
        "## Apêndice\n\n- Apêndice: report_appendix.md\n\n"
        "# Appendix A\n\n![Other][fig-other]\n\n"
        "[fig-chart]: data:image/png;base64,AAAA\n"
        "[fig-other]: data:image/png;base64,BBBB\n"
    )
    renderer.render_markdown_pdf(markdown)
    html = rendered[0]
    pre = html.split("<pre>", 1)[1].split("</pre>", 1)[0]
    assert yaml in pre
    assert "<wbr>" not in pre
    assert "/<wbr>a:<wbr>b" in html
    assert '<figure>\n<p><img src="data:image/png;base64,AAAA"' in html
    assert "</p>\n<p><em><em>Legenda:" in html
    assert "</p>\n</figure>" in html
    assert 'src="data:image/png;base64,BBBB"' in html
    for symbol, color in (("●", "red"), ("▲", "orange"), ("◆", "yellow"),
                          ("■", "blue"), ("✔", "green"), ("○", "white")):
        assert re.search(rf'class="ko-badge [^"]*status-{color}"[^>]*>{symbol}</span>', html)
    assert not any(emoji in html for emoji in "🔴🟠🟡🔵🟢⚪")
    assert "Navegação do relatório" not in html
    assert "report_appendix.md" not in html
    assert '<h2 id="apêndice">' not in html
    assert not re.search(r'<main class="report-body">\s*<h1', html)


def test_wide_png_and_caption_fit_together_in_page_layout() -> None:
    from PIL import Image
    from weasyprint import CSS, HTML
    from weasyprint.formatting_structure.boxes import Box

    image = BytesIO()
    Image.new("RGB", (2400, 600), "white").save(image, format="PNG")
    encoded = base64.b64encode(image.getvalue()).decode("ascii")
    parsed = parse_markdown(
        "![Chart][fig-chart]\n\n_*Legenda:* Chart_\n\n"
        f"[fig-chart]: data:image/png;base64,{encoded}\n"
    )
    styles = Path(__file__).resolve().parents[1] / "pdf_generator/templates/styles.css"
    document = HTML(string=parsed.html).render(stylesheets=[CSS(filename=styles)])

    def boxes(box: Box) -> list[Box]:
        return [box, *(item for child in getattr(box, "children", ())
                       for item in boxes(child))]

    page_boxes = [boxes(page._page_box) for page in document.pages]
    figure_page, figure = next(
        (index, box) for index, page in enumerate(page_boxes)
        for box in page if box.element_tag == "figure"
    )
    image_page, image_box = next(
        (index, box) for index, page in enumerate(page_boxes)
        for box in page if box.element_tag == "img"
    )
    assert figure_page == image_page
    assert image_box.position_x >= figure.position_x
    assert image_box.position_x + image_box.width <= figure.position_x + figure.width + 0.01
    assert figure.height > image_box.height


@pytest.mark.parametrize("heading", ["Apêndice", "Appendix"])
def test_appendix_link_is_removed_only_when_appendix_included(
    monkeypatch: pytest.MonkeyPatch, heading: str
) -> None:
    import pdf_generator.renderer as renderer

    rendered: list[str] = []

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered.append(str(kwargs["string"]))

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return b"%PDF"

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    report = f"# Report\n\n## {heading}\n\n- {heading}: report_appendix.md\n"
    renderer.render_markdown_pdf(report)
    renderer.render_markdown_pdf(report, appendices=("# Appendix A\n",))
    renderer.render_markdown_pdf(
        report + "- Another item\n", appendices=("# Appendix A\n",)
    )
    assert "report_appendix.md" in rendered[0]
    assert "report_appendix.md" not in rendered[1]
    assert "report_appendix.md" in rendered[2]


@pytest.mark.parametrize(
    (
        "language",
        "governance",
        "toc",
        "confidential",
        "page_label",
        "role",
        "history",
    ),
    [
            (
                "pt-BR",
                "Controle do Documento",
                "Sumário",
                "Confidencial",
                "Página",
                "Cargo / Papel",
                "Histórico de Versões",
            ),
            (
                "en-US",
                "Document Control",
                "Table of Contents",
                "Confidential",
                "Page",
                "Role",
                "Version History",
            ),
            (
                "es-ES",
                "Control del Documento",
                "Tabla de Contenidos",
                "Confidencial",
                "Página",
                "Cargo / Rol",
                "Historial de Versiones",
            ),
            (
                "it-IT",
                "Controllo del Documento",
                "Sommario",
                "Riservato",
                "Pagina",
                "Ruolo / Incarico",
                "Cronologia delle Versioni",
            ),
    ],
)
def test_complete_template_localizes_required_sections_and_metadata(
    language: str,
    governance: str,
    toc: str,
    confidential: str,
    page_label: str,
    role: str,
    history: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pdf_generator.renderer as renderer

    rendered_html: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered_html.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return self.delegate.write_pdf(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    markdown = (
        f"---\nlang: {language}\ntitle: Assessment\n---\n"
        "# Assessment\n\n"
        "| Report ID | REP-123 |\n"
        "| --- | --- |\n"
        "| Namespace | demo |\n"
        "| Engine Version | 9.2 |\n\n"
        "## 1. Findings\n\n"
        "### 1.1 Network\n\n"
        "# Appendix A\n\n"
        "| ID | Type | Name | Description | Recommendation | Risk | Ref |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| S-1000 | `a` | b | c | d | high | 1 |\n"
    )

    _, metadata = renderer.render_markdown_pdf(markdown)

    html = rendered_html[0]
    assert '<section class="cover-page"' in html
    assert governance in html
    assert f">{toc}</h1>" in html
    assert confidential in html
    assert page_label in html
    assert role in html
    assert history in html
    assert "REP-123" in html
    assert "demo" in html
    assert "9.2" in html
    assert metadata.report_id == "REP-123"
    assert metadata.namespace == "demo"
    assert metadata.customers[0].company == "demo"
    assert '<main class="report-body">' in html
    assert not re.search(r'<main class="report-body">\s*<h1', html)
    assert '<section class="appendix-landscape">' in html
    assert '<table class="seven-column-table">' in html
    assert "ShiftWise AI · KubeOptix · Rev" in html
    assert "Red Hat OpenShift" in html
    assert "cover-kicker" not in html


def test_render_uses_logo_configured_in_configuration_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pdf_generator.renderer as renderer

    logo = tmp_path / "system-logo.svg"
    logo_content = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        "<text>configured-logo</text></svg>"
    ).encode()
    logo.write_bytes(logo_content)
    monkeypatch.setenv("KUBEOPTIX_CONFIG_DIR", str(tmp_path))

    rendered_html: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered_html.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return self.delegate.write_pdf(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    renderer.render_markdown_pdf("# Assessment\n")

    encoded_logo = base64.b64encode(logo_content).decode("ascii")
    assert rendered_html[0].count(
        f"data:image/svg+xml;base64,{encoded_logo}"
    ) == 2


def test_pdf_styles_keep_yaml_and_appendix_layout_requirements() -> None:
    styles = (
        Path(__file__).resolve().parents[1]
        / "pdf_generator"
        / "templates"
        / "styles.css"
    ).read_text(encoding="utf-8")

    assert "margin: 12mm 10mm 14mm 10mm;" in styles
    assert "@page appendix_page {\n  size: A4 landscape;" in styles
    assert "page: appendix_page;" in styles
    assert "table-layout: fixed;" in styles
    assert "font-size: 6.8pt;" in styles
    assert "white-space: pre-wrap;" in styles
    for declaration in (
        "border: 1px solid #E2E8F0;",
        "border-left: 3px solid #2563EB;",
        "background: #F8FAFC;",
        "color: #0F172A;",
        'font-family: "DejaVu Sans Mono", monospace;',
        "font-size: 7.8pt;",
        "tab-size: 2;",
        "max-width: 100% !important;",
        "height: auto !important;",
        "max-height: 205mm;",
        "margin: 8px auto;",
        "margin: 0 2px;",
    ):
        assert declaration in styles
    assert "width: 6%;" in styles
    assert "width: 15%;" in styles
    assert "width: 17%;" in styles
    assert "width: 24%;" in styles
    assert "width: 19%;" in styles
    assert "width: 11%;" in styles
    assert "width: 8%;" in styles
    assert "target-counter(attr(href), page)" in styles
    for column, width in enumerate((6, 15, 17, 24, 19, 11, 8), 1):
        assert re.search(
            rf"\.appendix-landscape \.seven-column-table th:nth-child\({column}\),\s*"
            rf"\.appendix-landscape \.seven-column-table td:nth-child\({column}\)\s*"
            rf"\{{\s*width:\s*{width}%;",
            styles,
        )
    assert re.search(
        r"td:nth-child\(1\)\s*\{\s*width:\s*6%;\s*white-space:\s*nowrap;",
        styles,
    )


def test_appendix_tables_render_on_landscape_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pdf_generator.renderer as renderer

    rendered = []
    markup: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            markup.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            document = self.delegate.render(*args, **kwargs)
            rendered.append(document)
            return document.write_pdf()

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    seven = "| " + " | ".join(["Source ID", "Domain", "Resource", "Endpoint", "Path", "Freshness", "Finding"]) + " |\n"
    six = "| " + " | ".join(["A"] * 6) + " |\n"
    two = "| A | B |\n| --- | --- |\n| a | b |\n"
    renderer.render_markdown_pdf(
        "# Report\n\n## 17. End\n\nText\n",
        appendices=(
            "# Appendix A\n\n" + seven + "| " + " | ".join(["---"] * 7) + " |\n"
            + "".join(
                f"| S-{index:04d} | domain | resource | endpoint | path | fresh | finding |\n"
                for index in range(1884, 1964)
            ) + "\n"
            + six + "| " + " | ".join(["---"] * 6) + " |\n"
            + "| a | b | c | d | e | f |\n\n" + two,
        ),
    )
    pages = rendered[0].pages
    assert any(page.width < page.height for page in pages)
    assert pages[-1].width == pytest.approx(297 * 96 / 25.4)
    assert pages[-1].height == pytest.approx(210 * 96 / 25.4)
    landscape = [page for page in pages if page.width > page.height]
    assert len(landscape) <= 4
    table = next(
        box
        for box in landscape[0]._page_box.descendants()
        if box.__class__.__name__ == "TableBox"
        and box.element.get("class") == "seven-column-table"
    )
    cells = [
        box for box in table.descendants()
        if box.__class__.__name__ == "TableCellBox" and box.element_tag == "th"
    ][:7]
    widths = [cell.border_width() for cell in cells]
    assert len(widths) == 7
    assert [width / sum(widths) for width in widths] == pytest.approx(
        [0.06, 0.15, 0.17, 0.24, 0.19, 0.11, 0.08], abs=0.002
    )
    assert '<table class="seven-column-table">' in markup[0]
    assert '<table class="six-column-table">' in markup[0]
    styles = (renderer.TEMPLATE_DIR / "styles.css").read_text(encoding="utf-8")
    assert re.search(
        r"table:not\(\.six-column-table\):not\(\.seven-column-table\)\s*"
        r"\{\s*table-layout:\s*auto;\s*font-size:\s*7\.5pt;",
        styles,
    )
    assert "padding: 2.5px 4px;" in styles


def _manifest_entry(
    component_type: str, path: Path, root: Path, ordinal: int
) -> dict[str, object]:
    content = path.read_bytes()
    return {
        "type": component_type,
        "path": path.relative_to(root).as_posix(),
        "ordinal": ordinal,
        "mediaType": (
            "text/markdown"
            if path.suffix == ".md"
            else "image/png"
        ),
        "sizeBytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
