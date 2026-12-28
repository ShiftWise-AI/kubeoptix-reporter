import base64
import hashlib
from pathlib import Path
from typing import get_type_hints

import httpx
import pytest

from src import api
from src import version_snapshot as snapshots

_RealAsyncClient = httpx.AsyncClient
PNG = b"\x89PNG\r\n\x1a\nsnapshot-logo"


def test_markdown_document_type_annotations_resolve() -> None:
    assert get_type_hints(api._MarkdownDocument)["component"] is snapshots.SnapshotComponent


class _StubAsyncClient:
    def __init__(self, handler, *_, **__):
        self._client = _RealAsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://configurations-api:8000",
        )

    async def __aenter__(self):
        return self._client

    async def __aexit__(self, *exc_info):
        await self._client.aclose()


def _component(path: str, kind: str, content: bytes, ordinal: int = 0) -> dict:
    return {
        "path": path,
        "kind": kind,
        "ordinal": ordinal,
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "contentBase64": base64.b64encode(content).decode(),
    }


def _manifest_payload() -> dict:
    components = [
        _component("report.md", "report", b"# Historical report\n\n![A](assets/a.png)\n"),
        _component("appendices/details.md", "appendix", b"## Appendix\n", 10),
        _component("assets/a.png", "asset", PNG, 20),
        _component("logo.png", "logo", PNG, 30),
    ]
    manifest = [
        {key: value for key, value in component.items() if key != "contentBase64"}
        for component in components
    ]
    return {
        "versionId": "version-1",
        "version": {
            "id": "version-1",
            "documentId": "report-1",
            "versionNumber": "7",
            "status": "published",
            "createdAt": "2025-02-03T10:00:00+00:00",
        },
        "metadata": {
            "title": "Historical title",
            "description": "Historical description",
            "project": "Historical project",
            "projectManager": "Historical manager",
            "authors": [
                {"name": "Author One", "position": "Architect"},
                {"name": "Author Two", "position": "Reviewer"},
            ],
            "customers": [{"name": "Customer One"}, {"name": "Customer Two"}],
            "locale": "it-IT",
            "status": "approved",
            "confidentiality": "restricted",
            "revision": "7-rev2",
            "logo": {"path": "logo.png"},
        },
        "manifest": {"algorithm": "sha256", "components": manifest},
        "components": [
            {"path": component["path"], "contentBase64": component["contentBase64"]}
            for component in components
        ],
    }


@pytest.mark.asyncio
async def test_fetch_version_snapshot_uses_one_immutable_snapshot(monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_manifest_payload())

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    result = await snapshots.fetch_version_snapshot(
        "http://configurations-api:8000",
        "version-1",
        "Bearer secret",
    )

    assert len(requests) == 1
    assert requests[0].url.path == "/versions/version-1/snapshot"
    assert requests[0].headers["Authorization"] == "Bearer secret"
    assert result.metadata["locale"] == "it-IT"
    assert result.metadata["revision"] == "7-rev2"
    assert len(result.metadata["authors"]) == 2
    assert len(result.metadata["customers"]) == 2
    assert {component.kind for component in result.components} == {
        "report",
        "appendix",
        "asset",
        "logo",
    }


@pytest.mark.asyncio
async def test_fetch_version_snapshot_rejects_checksum_mismatch(monkeypatch) -> None:
    payload = _manifest_payload()
    payload["components"][0]["contentBase64"] = base64.b64encode(
        b"# changed outside manifest"
    ).decode()

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        await snapshots.fetch_version_snapshot(
            "http://configurations-api:8000", "version-1"
        )

    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "CHECKSUM_MISMATCH"


@pytest.mark.asyncio
async def test_fetch_version_snapshot_rejects_incomplete_manifest(monkeypatch) -> None:
    payload = _manifest_payload()
    payload["manifest"]["components"] = [
        component
        for component in payload["manifest"]["components"]
        if component["path"] != "logo.png"
    ]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        await snapshots.fetch_version_snapshot(
            "http://configurations-api:8000", "version-1"
        )

    assert exc_info.value.code == "INCOMPLETE_VERSION"


@pytest.mark.asyncio
async def test_fetch_version_snapshot_uses_bundled_logo_when_snapshot_has_only_assets(
    monkeypatch,
) -> None:
    payload = _manifest_payload()
    payload["metadata"].pop("logo")
    payload["manifest"]["components"] = [
        component
        for component in payload["manifest"]["components"]
        if component["path"] != "logo.png"
    ]
    payload["components"] = [
        component
        for component in payload["components"]
        if component["path"] != "logo.png"
    ]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    result = await snapshots.fetch_version_snapshot(
        "http://configurations-api:8000", "version-1"
    )

    assert {component.kind for component in result.components} == {
        "report",
        "appendix",
        "asset",
    }


@pytest.mark.asyncio
async def test_fetch_version_snapshot_rejects_non_snapshot_locale(monkeypatch) -> None:
    payload = _manifest_payload()
    payload["metadata"]["locale"] = "fr-FR"

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        await snapshots.fetch_version_snapshot(
            "http://configurations-api:8000", "version-1"
        )

    assert exc_info.value.code == "INVALID_MANIFEST"


@pytest.mark.asyncio
async def test_fetch_version_snapshot_forwards_auth_to_manifest_component(
    monkeypatch,
) -> None:
    payload = _manifest_payload()
    asset_manifest = next(
        component
        for component in payload["manifest"]["components"]
        if component["path"] == "assets/a.png"
    )
    asset_manifest["contentUrl"] = "/versions/version-1/components/asset-a"
    payload["components"] = [
        component
        for component in payload["components"]
        if component["path"] != "assets/a.png"
    ]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/versions/version-1/snapshot":
            return httpx.Response(200, json=payload)
        if request.url.path == "/versions/version-1/components/asset-a":
            assert request.headers["Authorization"] == "Bearer secret"
            return httpx.Response(200, content=PNG)
        return httpx.Response(404)

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    await snapshots.fetch_version_snapshot(
        "http://configurations-api:8000", "version-1", "Bearer secret"
    )

    assert [request.url.path for request in requests] == [
        "/versions/version-1/snapshot",
        "/versions/version-1/components/asset-a",
    ]


@pytest.mark.asyncio
async def test_resolve_legacy_version_id_rejects_ambiguous_aliases(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/versions"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "version-1",
                    "documentName": "report::author-1::customer-1",
                    "versionNumber": "1",
                },
                {
                    "id": "version-2",
                    "documentName": "report::author-2::customer-2",
                    "versionNumber": "1",
                },
            ],
        )

    monkeypatch.setattr(
        snapshots.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _StubAsyncClient(handler),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        await snapshots.resolve_legacy_version_id(
            "http://configurations-api:8000", "report", "1"
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "AMBIGUOUS_VERSION"


def test_materialize_snapshot_includes_appendices_and_authorized_assets(
    tmp_path: Path,
) -> None:
    snapshot = snapshots.VersionSnapshot(
        version_id="version-1",
        metadata={"locale": "en-US"},
        components=(
            snapshots.SnapshotComponent(
                "report.md",
                "report",
                b"# Report\n\n![asset](assets/a.png)\n",
                "0" * 64,
                "text/markdown",
                0,
            ),
            snapshots.SnapshotComponent(
                "appendix.md",
                "appendix",
                b"## Historical appendix\n",
                "0" * 64,
                "text/markdown",
                1,
            ),
            snapshots.SnapshotComponent(
                "assets/a.png",
                "asset",
                PNG,
                "0" * 64,
                "image/png",
                0,
            ),
            snapshots.SnapshotComponent(
                "logo.png",
                "logo",
                PNG,
                "0" * 64,
                "image/png",
                0,
            ),
        ),
    )

    report, logo = api.materialize_snapshot(snapshot, tmp_path)

    rendered = report.read_text(encoding="utf-8")
    assert "Historical appendix" in rendered
    assert str((tmp_path / "assets" / "a.png").resolve()) in rendered
    assert logo.read_bytes() == PNG


def test_materialize_snapshot_composes_ordered_appendices_and_internal_links(
    tmp_path: Path,
) -> None:
    snapshot = snapshots.VersionSnapshot(
        version_id="version-historical",
        metadata={"locale": "en-US"},
        components=(
            snapshots.SnapshotComponent(
                "report.md",
                "report",
                (
                    b"---\ntitle: Historical report\ndraft: report-only\n---\n"
                    b"# Report title\n\n## Overview {#overview}\n\n"
                    b"[Details](appendices/details.md#details)\n\n"
                    b"![Diagram](assets/diagram.png)\n"
                ),
                "0" * 64,
                "text/markdown",
                0,
            ),
            snapshots.SnapshotComponent(
                "appendices/details.md",
                "appendix",
                (
                    b"---\ntitle: Details\ndraft: appendix-only\n---\n"
                    b"# Details\n\n## Context\n\n[Back](../report.md#overview)\n"
                    b"\n![Diagram](../assets/diagram.png)\n"
                ),
                "0" * 64,
                "text/markdown",
                20,
            ),
            snapshots.SnapshotComponent(
                "appendices/summary.md",
                "appendix",
                b"---\ndraft: summary-only\n---\n# Summary\n\nHistorical summary.\n",
                "0" * 64,
                "text/markdown",
                10,
            ),
            snapshots.SnapshotComponent(
                "assets/diagram.png",
                "asset",
                PNG,
                "0" * 64,
                "image/png",
                30,
            ),
        ),
    )

    report, logo = api.materialize_snapshot(snapshot, tmp_path)

    rendered = report.read_text(encoding="utf-8")
    assert "draft:" not in rendered
    assert "{#overview}" not in rendered
    assert rendered.index("Appendix: Summary") < rendered.index("Appendix: Details")
    assert "## Appendices" in rendered
    assert "[Details](#koptixdoc3heading1)" in rendered
    assert "[Back](#koptixdoc1heading2)" in rendered
    assert str((tmp_path / "assets" / "diagram.png").resolve()) in rendered
    assert "KOPTIXPDFANCHORKOPTIXDOC3HEADING1" in rendered
    assert "KOPTIXPDFANCHORKOPTIXDOC1HEADING2" in rendered
    assert logo is None


def test_materialize_snapshot_rejects_missing_declared_logo(tmp_path: Path) -> None:
    snapshot = snapshots.VersionSnapshot(
        version_id="version-1",
        metadata={"locale": "en-US", "logo_reference": "missing-logo.png"},
        components=(
            snapshots.SnapshotComponent(
                "report.md", "report", b"# Report\n", "0" * 64, "text/markdown", 0
            ),
        ),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        api.materialize_snapshot(snapshot, tmp_path)

    assert exc_info.value.code == "INCOMPLETE_VERSION"


def test_materialize_snapshot_rejects_missing_linked_appendix(tmp_path: Path) -> None:
    snapshot = snapshots.VersionSnapshot(
        version_id="version-1",
        metadata={"locale": "en-US"},
        components=(
            snapshots.SnapshotComponent(
                "report.md",
                "report",
                b"# Report\n\n[Appendix](appendices/missing.md)\n",
                "0" * 64,
                "text/markdown",
                0,
            ),
        ),
    )

    with pytest.raises(snapshots.SnapshotContractError) as exc_info:
        api.materialize_snapshot(snapshot, tmp_path)

    assert exc_info.value.code == "INCOMPLETE_VERSION"
