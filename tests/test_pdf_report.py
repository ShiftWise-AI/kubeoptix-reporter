import asyncio

import pytest

from src.api import health, render
from src.pdf_report.models import RenderRequest
from src.pdf_report.renderer import render_pdf


PIXEL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
    "AScY42YAAAAASUVORK5CYII="
)


def test_render_pdf_preserves_markdown_tables_and_base64_images():
    result = render_pdf(
        RenderRequest(
            markdown=(
                "---\n"
                "lang: pt-BR\n"
                "report_id: REP-42\n"
                "revision: 3\n"
                "---\n"
                "# Relatório\n\n"
                "| Item | Valor |\n"
                "| :--- | ---: |\n"
                "| CPU | 4 |\n\n"
                f"![Figura][fig]\n\n[fig]: {PIXEL}\n"
            )
        )
    )

    assert result.content.startswith(b"%PDF-")
    assert result.filename == "REP-42.pdf"


def test_render_pdf_requires_supported_language():
    with pytest.raises(ValueError, match="Unsupported report language"):
        render_pdf(RenderRequest(markdown="---\nlang: de-DE\n---\n# Bericht\n"))


def test_render_pdf_rejects_non_mapping_yaml_front_matter():
    with pytest.raises(ValueError, match="must be a mapping"):
        render_pdf(RenderRequest(markdown="---\n- invalid\n---\n# Report\n"))


def test_api_endpoints_return_health_and_pdf():
    assert asyncio.run(health()) == {"status": "ok"}
    response = asyncio.run(render(RenderRequest(markdown="# Report\n")))

    assert response.media_type == "application/pdf"
    assert response.body.startswith(b"%PDF-")
    assert response.headers["content-disposition"] == 'inline; filename="report.pdf"'
