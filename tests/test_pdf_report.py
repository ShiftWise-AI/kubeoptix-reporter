import base64
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.pdf_report import ReportMetadata, ReportPDFGenerator

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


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


def test_render_pdf_generates_pdf_file(tmp_path: Path) -> None:
    output = tmp_path / "report.pdf"

    ReportPDFGenerator(
        _metadata(logo_bytes=PNG_BYTES),
        "# Summary\n\nA localized report with UTF-8: ação.",
    ).generate_pdf(output)

    content = output.read_bytes()
    assert content.startswith(b"%PDF-")
    assert len(content) > 1000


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
