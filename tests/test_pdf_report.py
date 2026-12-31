import asyncio
import base64
import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

from src import api
from src.api import get_report, get_report_pdf, health, render, save_report
from src.pdf_report.models import RenderRequest
from src.pdf_report.renderer import render_pdf
from src.version_snapshot import SnapshotComponent, VersionSnapshot, fetch_version_snapshot


PIXEL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
    "AScY42YAAAAASUVORK5CYII="
)


def test_snapshot_markdown_preserves_indented_code_at_component_boundaries(
    tmp_path: Path,
) -> None:
    report = b"    first: value\n"
    appendix = b"    nested:\n      value: 1\n"
    combined = api._snapshot_markdown(
        tmp_path,
        (
            SnapshotComponent("report.md", "report", report, 0),
            SnapshotComponent("appendix.md", "appendix", appendix, 0),
        ),
    )
    assert combined == report.decode() + "\n\n" + appendix.decode()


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


@pytest.mark.parametrize("include", [True, False])
def test_render_endpoint_filters_inline_appendix(
    monkeypatch: pytest.MonkeyPatch, include: bool
) -> None:
    import pdf_generator.renderer as renderer

    captured: list[str] = []
    original = renderer.HTML

    def capture(*args: object, **kwargs: object):
        captured.append(str(kwargs["string"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", capture)
    response = TestClient(api.app).post(
        "/render",
        json={
            "markdown": "# Report\n\n## 17. End\n\nExecutive\n\n# Appendix A\n\nRaw appendix\n",
            "include_appendix": include,
        },
    )
    assert response.status_code == 200
    assert "Executive" in captured[-1]
    assert ("Raw appendix" in captured[-1]) is include


@pytest.mark.parametrize("include", [True, False])
def test_snapshot_appendix_component_with_non_appendix_heading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, include: bool
) -> None:
    import pdf_generator.renderer as renderer

    monkeypatch.setenv("KUBEOPTIX_CONFIG_DIR", str(tmp_path))

    async def fetch(*args: object, **kwargs: object) -> VersionSnapshot:
        return VersionSnapshot(
            "remote", {},
            (
                SnapshotComponent("report.md", "report", b"# Report\n", 0),
                SnapshotComponent("appendix.md", "appendix", b"# Raw data\n\nSnapshot appendix\n", 1),
            ),
        )

    captured: list[str] = []
    original = renderer.HTML

    def capture(*args: object, **kwargs: object):
        captured.append(str(kwargs["string"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(api, "fetch_version_snapshot", fetch)
    monkeypatch.setattr(renderer, "HTML", capture)
    response = TestClient(api.app).get(
        "/report/pdf", params={"versionId": "remote", "include_appendix": str(include).lower()}
    )
    assert response.status_code == 200
    assert ("Snapshot appendix" in captured[-1]) is include
    assert ('<section class="appendix-landscape">' in captured[-1]) is include


@pytest.mark.parametrize("include", [True, False])
def test_legacy_file_appendix_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, include: bool
) -> None:
    import pdf_generator.renderer as renderer

    monkeypatch.setattr(api, "REPORTS_DIR", tmp_path)
    monkeypatch.setenv("KUBEOPTIX_CONFIG_DIR", str(tmp_path))
    (tmp_path / "report.md").write_text("# Report\n", encoding="utf-8")
    (tmp_path / "report_appendix.md").write_text("# Raw data\n\nFile appendix\n", encoding="utf-8")
    captured: list[str] = []
    original = renderer.HTML

    def capture(*args: object, **kwargs: object):
        captured.append(str(kwargs["string"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", capture)
    response = TestClient(api.app).get(
        "/report/report.md/pdf", params={"include_appendix": str(include).lower()}
    )
    assert response.status_code == 200
    assert ("File appendix" in captured[-1]) is include
    assert ('<section class="appendix-landscape">' in captured[-1]) is include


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


@pytest.mark.parametrize(
    "failure",
    [None, "not_found", "missing_component", "checksum", "invalid_archive", "wrong_version"],
)
def test_dashboard_pdf_uses_document_scoped_version_archive(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    document_id = "document-42"
    version_id = "version-42"
    files = {
        "report.md": b"# Historical report\n\n![Logo](assets/logo.png)\n",
        "appendix.md": b"# Historical appendix\n",
        "assets/logo.png": base64.b64decode(PIXEL.split(",", 1)[1]),
    }
    manifest = {
        "versionId": version_id,
        "documentId": document_id,
        "versionLabel": "7.0",
        "components": [
            {
                "type": kind,
                "path": path,
                "ordinal": 0,
                "sha256": hashlib.sha256(content).hexdigest(),
                "sizeBytes": len(content),
            }
            for (path, content), kind in zip(
                files.items(), ("report", "appendix", "asset")
            )
        ],
    }
    if failure == "missing_component":
        del files["appendix.md"]
    elif failure == "checksum":
        files["report.md"] = b"# Incorrect content\n"
    elif failure == "wrong_version":
        manifest["versionId"] = "version-99"
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    archive_bytes = buffer.getvalue()
    if failure == "invalid_archive":
        archive_bytes = b"Invalid ZIP"
    requests: list[str] = []
    version_path = f"/documents/{document_id}/versions/{version_id}"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer token"
        if request.url.path == version_path:
            if failure == "not_found":
                return httpx.Response(404)
            return httpx.Response(200, json={
                "id": version_id,
                "documentId": document_id,
                "versionLabel": "7.0",
                "metadata": {"title": "Historical assessment"},
                "components": manifest["components"],
            })
        if request.url.path == f"{version_path}/manifest":
            return httpx.Response(200, json=manifest)
        assert request.url.path == f"{version_path}/archive"
        assert request.headers["Accept"] == "application/octet-stream, application/zip"
        return httpx.Response(200, content=archive_bytes)

    real_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        return real_client(*args, **kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr("src.version_snapshot.httpx.AsyncClient", mock_client)
    rendered_markdown: list[str] = []
    real_render = api.render_pdf

    def capture_render(request: RenderRequest, *, base_url: Path, appendices=()):
        rendered_markdown.append(request.markdown)
        assert (base_url / "assets/logo.png").read_bytes() == files["assets/logo.png"]
        if appendices:
            assert appendices == ("# Historical appendix\n",)
        return real_render(request, base_url=base_url, appendices=appendices)

    monkeypatch.setattr(api, "render_pdf", capture_render)
    response = TestClient(api.app).get(
        "/report/pdf",
        params={"documentId": document_id, "versionId": version_id},
        headers={"Authorization": "Bearer token"},
    )

    if failure is None:
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        assert response.content.startswith(b"%PDF-")
        assert rendered_markdown == [
            "# Historical report\n\n![Logo](assets/logo.png)\n"
        ]
        assert requests == [version_path, f"{version_path}/manifest", f"{version_path}/archive"]
    else:
        expected_status, expected_code = {
            "not_found": (404, "VERSION_NOT_FOUND"),
            "missing_component": (422, "INCOMPLETE_VERSION"),
            "checksum": (422, "CHECKSUM_MISMATCH"),
            "invalid_archive": (502, "INVALID_SNAPSHOT"),
            "wrong_version": (422, "INVALID_MANIFEST"),
        }[failure]
        assert response.status_code == expected_status
        assert response.json()["detail"]["code"] == expected_code
        assert not rendered_markdown
