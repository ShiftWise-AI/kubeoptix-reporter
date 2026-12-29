import asyncio
import base64
import hashlib
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

from src import api
from src.api import get_report, get_report_pdf, health, render, save_report
from src.pdf_report.models import RenderRequest
from src.pdf_report.renderer import render_pdf
from src.version_snapshot import fetch_version_snapshot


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


def test_render_pdf_accepts_base64_logo():
    logo = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        '<rect width="20" height="20" fill="blue"/></svg>'
    ).encode()
    result = render_pdf(
        RenderRequest(
            markdown="# Report\n",
            logo_base64=base64.b64encode(logo).decode(),
        )
    )

    assert result.content.startswith(b"%PDF-")


def test_render_pdf_rejects_non_mapping_yaml_front_matter():
    with pytest.raises(ValueError, match="must be a mapping"):
        render_pdf(RenderRequest(markdown="---\n- invalid\n---\n# Report\n"))


def test_api_endpoints_return_health_and_pdf():
    assert asyncio.run(health()) == {"status": "ok"}
    response = asyncio.run(render(RenderRequest(markdown="# Report\n")))

    assert response.media_type == "application/pdf"
    assert response.body.startswith(b"%PDF-")
    assert response.headers["content-disposition"] == 'inline; filename="report.pdf"'


class _Request:
    def __init__(self, content: bytes) -> None:
        self.content = content

    async def stream(self):
        yield self.content


def test_dashboard_can_save_read_and_render_legacy_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "REPORTS_DIR", tmp_path)
    request = _Request(
        b"---\nlang: pt-BR\nreport_id: dashboard-42\n---\n# Dashboard\n"
    )

    result = asyncio.run(save_report(request, "dashboard.md"))
    stored = asyncio.run(get_report("dashboard.md"))
    response = asyncio.run(
        get_report_pdf(request, "dashboard.md", version_number=None, version_id=None)
    )

    assert result == {"filename": "dashboard.md", "status": "saved"}
    assert (tmp_path / "dashboard.md").read_bytes() == request.content
    assert stored.media_type == "text/markdown; charset=utf-8"
    assert response.body.startswith(b"%PDF-")
    assert "dashboard-42.pdf" in response.headers["content-disposition"]


def test_dashboard_rejects_path_traversal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(api, "REPORTS_DIR", tmp_path)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(save_report(_Request(b"# Report\n"), "../report.md"))

    assert exc_info.value.status_code == 400


def test_dashboard_routes_keep_cors_and_static_pdf_route_available() -> None:
    client = TestClient(api.app)

    preflight = client.options(
        "/report/dashboard.md",
        headers={
            "Origin": "http://dashboard.example",
            "Access-Control-Request-Method": "PUT",
        },
    )
    missing_version = client.get("/report/pdf")

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "*"
    assert "PUT" in preflight.headers["access-control-allow-methods"]
    assert missing_version.status_code == 422


def test_fetch_version_snapshot_preserves_dashboard_version_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    markdown = b"# Historical report\n"
    payload = {
        "versionId": "version-42",
        "metadata": {"locale": "pt-BR", "reportId": "REP-42"},
        "version": {"versionNumber": "7"},
        "manifest": {
            "components": [
                {
                    "path": "report.md",
                    "kind": "report",
                    "ordinal": 0,
                    "sha256": hashlib.sha256(markdown).hexdigest(),
                }
            ]
        },
        "components": [
            {
                "path": "report.md",
                "contentBase64": base64.b64encode(markdown).decode(),
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/versions/version-42/snapshot"
        assert request.headers["Authorization"] == "Bearer token"
        return httpx.Response(200, json=payload)

    real_client = httpx.AsyncClient

    class AsyncClientContext:
        def __init__(self, *args, **kwargs) -> None:
            self.client = real_client(
                transport=httpx.MockTransport(handler),
                base_url="http://configurations-api:8000",
            )

        async def __aenter__(self):
            return await self.client.__aenter__()

        async def __aexit__(self, *args):
            return await self.client.__aexit__(*args)

    monkeypatch.setattr(
        "src.version_snapshot.httpx.AsyncClient", AsyncClientContext
    )

    snapshot = asyncio.run(
        fetch_version_snapshot(
            "http://configurations-api:8000", "version-42", "Bearer token"
        )
    )

    assert snapshot.version_id == "version-42"
    assert snapshot.metadata["locale"] == "pt-BR"
    assert snapshot.metadata["revision"] == "7"
    assert snapshot.components[0].content == markdown
