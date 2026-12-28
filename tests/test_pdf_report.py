import base64
import re
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from src.api import _stored_report_markdown
from src.pdf_report import ReportMetadata, ReportPDFGenerator

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SVG_BYTES = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10">'
    b'<rect width="20" height="10" fill="#000"/></svg>'
)


def _jpeg_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (20, 10), "white").save(buffer, format="JPEG")
    return buffer.getvalue()


def _metadata(**kwargs: object) -> ReportMetadata:
    values: dict[str, object] = {
        "title": "Kubernetes Assessment",
        "subtitle": "Namespace: applications-lab-2",
        "locale": "pt-BR",
        "authors": [
            {
                "name": "Ada Lovelace",
                "role": "Architect",
                "email": "ada@example.test",
                "organization": "ShiftWise",
            }
        ],
        "customer": {
            "name": "Operations",
            "company": "Example Corp",
            "contact_email": "ops@example.test",
            "contract_id": "CTR-42",
        },
        "customer_list": [
            {
                "name": "Grace Hopper",
                "department": "Platform",
                "role": "Owner",
                "email": "grace@example.test",
            }
        ],
        "version_history": [
            {
                "version": "1.2",
                "date": "2026-12-28",
                "author": "Ada Lovelace",
                "description": "Initial review",
            }
        ],
    }
    values.update(kwargs)
    return ReportMetadata.model_validate(values)


def test_render_html_preserves_tables_and_inline_code() -> None:
    generator = ReportPDFGenerator(
        _metadata(),
        """# Evidence

| Finding | Field | Status | Severity | Source | Owner | Evidence |
| :--- | :---: | ---: | :--- | :--- | :---: | ---: |
| `S-001` | `collection_status` | Pending | High | API | Platform | `trace-01` |
| `S-002` | `collection_status` | Approved | Low | Agent | Platform | `trace-02` |
""",
    )

    html = generator.render_html()

    assert "<table>" in html
    assert "<code>S-001</code>" in html
    assert "<code>collection_status</code>" in html
    assert 'style="text-align:center"' in html
    assert html.count("<td") >= 14
    assert "Kubernetes Assessment" in html
    assert "{{ report." not in html


def test_toc_links_hierarchical_unique_heading_ids() -> None:
    sections = ReportPDFGenerator(
        _metadata(),
        """# Summary

## Evidence

### Evidence

# Appendices

## Appendix A — Source and evidence register
""",
    ).parse_sections()
    html = ReportPDFGenerator(
        _metadata(),
        """# Summary

## Evidence

### Evidence

# Appendices

## Appendix A — Source and evidence register
""",
    ).render_html()

    assert [section.id for section in sections] == [
        "summary",
        "evidence",
        "evidence-2",
        "appendices",
        "appendix-a-source-and-evidence-register",
    ]
    assert '<h1 id="summary">' in html
    assert '<h2 id="evidence">' in html
    assert '<h3 id="evidence-2">' in html
    assert '<a href="#evidence-2">Evidence</a>' in html
    assert '<a href="#appendix-a-source-and-evidence-register">' in html
    assert re.search(
        r'<li class="toc-level-1">.*?<a href="#summary">Summary</a>.*?<ol>'
        r'.*?<li class="toc-level-2">.*?<a href="#evidence">Evidence</a>.*?<ol>'
        r'.*?<li class="toc-level-3">',
        html,
        re.DOTALL,
    )
    assert "content: leader('.') target-counter(attr(href), page);" in html


def test_appendix_hierarchy_uses_landscape_table_layout() -> None:
    generator = ReportPDFGenerator(
        _metadata(),
        """# Summary

Report content.

# Appendices

## Source evidence register

| Source ID | Domain/object | Resource | File or endpoint | Field/path | Collected/freshness | Findings |
| --- | --- | --- | --- | --- | --- | --- |
| `S-001` | `applications` | Pod | `_collection-metadata/run-4dfa-manifest/manifest.json` | `status.metadata` | 2026-12-28 | Valid |

### Collection details

Additional evidence.

# Notes

Not part of the appendix.
""",
    )

    sections = generator.parse_sections()
    html = generator.render_html()

    assert [
        (section.title, section.is_appendix, section.is_landscape)
        for section in sections
    ] == [
        ("Summary", False, False),
        ("Appendices", True, False),
        ("Source evidence register", True, True),
        ("Collection details", True, False),
        ("Notes", False, False),
    ]
    assert "@page landscape {" in html
    assert "size: A4 landscape;" in html
    assert ".report-section.landscape {" in html
    assert "page: landscape;" in html
    assert "thead { display: table-header-group; }" in html
    assert "tr { break-inside: avoid; }" in html
    assert "overflow-wrap: anywhere;" in html
    assert 'class="report-section appendix landscape"' in html


def test_render_pdf_generates_pdf_file(tmp_path: Path) -> None:
    output = tmp_path / "report.pdf"

    ReportPDFGenerator(
        _metadata(logo_bytes=PNG_BYTES),
        "# Summary\n\nA localized report with UTF-8: ação.",
    ).generate_pdf(output)

    content = output.read_bytes()
    assert content.startswith(b"%PDF-")
    assert len(content) > 1000


def test_stored_report_combines_matching_appendix(tmp_path: Path) -> None:
    reports_dir = tmp_path / "reports"
    workspace = tmp_path / "workspace"
    reports_dir.mkdir()
    workspace.mkdir()
    report_path = reports_dir / "assessment.md"
    report_path.write_text(
        """---
title: "Stored report"
lang: pt-BR
---

# Relatório armazenado

Corpo visível.
""",
        encoding="utf-8",
    )
    report_path.with_name("assessment_appendix.md").write_text(
        """# Apêndices

## Apêndice A

| Source ID | Domain/object | Resource | File or endpoint | Field/path | Collected/freshness | Findings |
| --- | --- | --- | --- | --- | --- | --- |
| `S-001` | application | Pod | `long/path/manifest.json` | `status` | Agora | — |
""",
        encoding="utf-8",
    )

    combined_path, metadata = _stored_report_markdown(report_path, workspace)
    generator = ReportPDFGenerator(metadata, combined_path, base_url=reports_dir)
    html = generator.render_html()

    assert metadata.title == "Relatório armazenado"
    assert metadata.locale == "pt-BR"
    assert "Corpo visível." in html
    assert "Source ID" in html
    assert "S-001" in html
    assert 'class="report-section appendix landscape"' in html


def test_institutional_pages_precede_toc_and_include_governance_data() -> None:
    html = ReportPDFGenerator(
        _metadata(),
        "# Summary\n\nReport content.",
    ).render_html()

    cover_position = html.index('class="cover"')
    history_position = html.index("Histórico de Versionamento")
    authors_position = html.index("Dados dos Autores")
    customer_position = html.index("Dados do Cliente")
    toc_position = html.index("class=\"toc\"")

    assert cover_position < history_position < authors_position < customer_position
    assert customer_position < toc_position
    assert "Descrição da Alteração" in html
    assert "Customer List" in html
    assert "Example Corp" in html
    assert "Operations" in html
    assert "CTR-42" in html
    assert ".toc, .governance-page, .terms { break-before: page; }" in html


def test_empty_customer_list_and_version_history_render_defaults() -> None:
    html = ReportPDFGenerator(
        _metadata(customer_list=[], version_history=[]),
        "# Summary\n\nReport content.",
    ).render_html()

    assert "Versão inicial" in html
    assert html.count('class="empty-state"') == 1
    assert ">N/A</td>" in html


@pytest.mark.parametrize(
    ("logo_bytes", "media_type"),
    [
        (PNG_BYTES, "image/png"),
        (_jpeg_bytes(), "image/jpeg"),
        (SVG_BYTES, "image/svg+xml"),
    ],
)
def test_cover_embeds_supported_logo_formats(
    logo_bytes: bytes, media_type: str
) -> None:
    html = ReportPDFGenerator(
        _metadata(logo_bytes=logo_bytes),
        "# Summary\n\nReport content.",
    ).render_html()

    assert f'src="data:{media_type};base64,' in html
    assert 'class="cover-logo-area"' in html
    assert 'class="cover-logo"' in html


def test_cover_has_required_metadata_and_no_logo_container_when_unset() -> None:
    html = ReportPDFGenerator(
        _metadata(
            document_date="December 2026",
            report_id="REPORT-42",
            revision="v2",
            customer={
                "name": "Operations",
                "company": "Example Corp",
                "id": "CLIENT-42",
            },
        ),
        "# Summary\n\nReport content.",
    ).render_html()

    assert 'class="cover-logo-area"' not in html
    assert "December 2026" in html
    assert "REPORT-42" in html
    assert "v2" in html
    assert "CLIENT-42" in html
    assert "@page cover" in html
    assert "page: cover" in html
    assert "page-break-after: always" in html
    assert "max-height: 45mm" in html
    assert "object-fit: contain" in html
    assert "@bottom-center { content: none; }" in html


@pytest.mark.parametrize("logo_path", ["missing.png", "invalid.gif"])
def test_metadata_rejects_missing_or_unsupported_logo(
    tmp_path: Path, logo_path: str
) -> None:
    path = tmp_path / logo_path
    if path.suffix == ".gif":
        path.write_bytes(b"GIF89a")

    with pytest.raises(ValidationError):
        _metadata(logo_path=path)


def test_metadata_rejects_invalid_logo_bytes() -> None:
    with pytest.raises(ValidationError):
        _metadata(logo_bytes=b"not-an-image")
