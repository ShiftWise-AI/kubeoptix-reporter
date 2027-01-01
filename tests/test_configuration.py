import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from pdf_generator import renderer
from pdf_generator.configuration import ConfigurationError, resolve_document
from pdf_generator.parser import extract_document_fields, summary_engine_version
from src import api


SUMMARY = (
    "| Namespace | Generated at | Core-AI version |\n"
    "| :--- | :--- | :--- |\n"
    "| applications-lab-2 | 2026-01-02 10:00 UTC | 3.4.5 |\n"
)


@pytest.fixture
def configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def version(identifier: str, sequence: int, **snapshot: object) -> dict:
        return {
            "id": identifier,
            "document": "doc-1",
            "sequence": sequence,
            "versionLabel": f"0.{sequence}",
            "manifestSha256": str(sequence) * 64,
            "createdAt": f"2026-01-0{sequence}T12:30:00.000Z",
            "createdBy": "system-user",
            "description": f"Change {sequence}",
            "metadataSnapshot": json.dumps(snapshot),
        }

    record = {
        "id": "doc-1",
        "name": "ml-applications-lab-2",
        "currentVersionId": "ver-2",
        "locale": "pt-BR",
        "deletedAt": None,
    }
    data = {
        "records": {
            "doc-0": {**record, "id": "doc-0", "deletedAt": "2025-01-01T00:00:00Z"},
            "doc-1": record,
        },
        "documentVersions": {
            "ver-2": version(
                "ver-2",
                2,
                projectManager="Paula PM",
                openshiftVersion="4.18",
                authors=[{"referenceId": "author-1", "name": "", "email": ""}],
                customer={
                    "displayName": "ACME",
                    "referenceIds": ["customer-1"],
                },
            ),
            "ver-1": version("ver-1", 1, authorIds=["author-1"]),
        },
        "authors": {
            "author-1": {
                "name": "Ana Author",
                "position": "Architect",
                "email": "ana@example.com",
            }
        },
        "customers": {
            "customer-1": {
                "name": "Carlos Contact",
                "position": "CTO",
                "email": "carlos@example.com",
                "displayName": "ACME",
            }
        },
        "components": {
            key: {
                "version": version_id,
                "ordinal": ordinal,
                "componentType": kind,
                "contentText": text,
            }
            for key, version_id, ordinal, kind, text in (
                ("c3", "ver-2", 2, "appendix", "# Appendix\n\n## Raw data\n"),
                ("c2", "ver-2", 1, "report", f"# Assessment\n\n{SUMMARY}"),
                ("c1", "ver-1", 0, "report", "# Old assessment\n"),
            )
        },
    }
    (tmp_path / "documents.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("KUBEOPTIX_CONFIG_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def rendered_html(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    captured: list[str] = []
    original_html = renderer.HTML

    def capture(*args: object, **kwargs: object):
        captured.append(str(kwargs["string"]))
        return original_html(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", capture)
    return captured


@pytest.mark.parametrize("identifier", ["ml-applications-lab-2", "doc-1", "ver-2"])
def test_resolves_current_version(configuration: Path, identifier: str) -> None:
    document = resolve_document(identifier)

    assert document is not None
    metadata = document.metadata
    assert (metadata.report_id, metadata.revision) == ("doc-1", "0.2")
    assert metadata.snapshot_hash == "2" * 64
    assert metadata.namespace == "applications-lab-2"
    assert metadata.engine_version == "3.4.5"
    assert metadata.openshift_version == "4.18"
    assert metadata.project_manager == "Paula PM"
    assert metadata.authors[0].role == "Architect"
    assert metadata.authors[0].email == "ana@example.com"
    assert metadata.customers[0].model_dump() == {
        "company": "ACME",
        "contact_name": "Carlos Contact",
        "role": "CTO",
        "environment": "applications-lab-2",
        "email": "carlos@example.com",
    }
    assert [
        (item.version, item.date, item.author, item.changes)
        for item in metadata.version_history
    ] == [
        ("0.1", "2026-01-01 12:30 UTC", "Ana Author", "Change 1"),
        ("0.2", "2026-01-02 12:30 UTC", "Ana Author", "Change 2"),
    ]
    assert document.appendices == ("# Appendix\n\n## Raw data\n",)


@pytest.mark.parametrize(
    "url",
    ["/report/doc-1/pdf", "/report/doc-1.md/pdf", "/report/pdf?versionId=ver-2"],
)
def test_document_appendix_flag(
    configuration: Path,
    rendered_html: list[str],
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    monkeypatch.setattr(api, "REPORTS_DIR", configuration)
    client = TestClient(api.app)
    assert client.get(url).status_code == 200
    assert "Raw data" in rendered_html[-1]
    assert '<section class="appendix-landscape">' in rendered_html[-1]
    separator = "&" if "?" in url else "?"
    assert client.get(f"{url}{separator}include_appendix=false").status_code == 200
    assert "Raw data" not in rendered_html[-1]
    assert '<section class="appendix-landscape">' not in rendered_html[-1]


def test_requested_version_and_unknown_identifier(configuration: Path) -> None:
    old = resolve_document("doc-1", version_id="ver-1")

    assert old is not None and old.metadata.revision == "0.1"
    assert old.reports == ("# Old assessment\n",)
    assert old.metadata.customers == []
    with pytest.raises(ConfigurationError) as error:
        resolve_document("doc-1", version_id="unknown")
    assert error.value.status_code == 404
    assert resolve_document("unknown") is None


@pytest.mark.parametrize(
    "url",
    [
        "/report/ml-applications-lab-2/pdf",
        "/report/ml-applications-lab-2.md/pdf",
    ],
)
def test_pdf_endpoints_use_documents_json(
    configuration: Path,
    rendered_html: list[str],
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    monkeypatch.setattr(api, "REPORTS_DIR", configuration)
    (configuration / "ml-applications-lab-2.md").write_text(
        f"# Assessment\n\n{SUMMARY}", encoding="utf-8"
    )

    response = TestClient(api.app).get(url)

    assert response.status_code == 200
    assert 'filename="doc-1.pdf"' in response.headers["content-disposition"]
    html = rendered_html[-1]
    control = html[html.index('class="governance-page') : html.index("<nav")]
    assert "Relatório de Assessment Técnico — Red Hat OpenShift" in html
    assert "<td>applications-lab-2</td>" in control
    assert "Carlos Contact" in control
    assert "Generated at" not in control
    assert "Kubernetes" not in html
    assert "0.1.0" not in html


def test_real_summary_and_catalog_fallbacks(
    configuration: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = configuration / "documents.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data["documentVersions"]["ver-2"]
    snapshot = json.loads(version["metadataSnapshot"])
    snapshot.pop("openshiftVersion")
    snapshot["customer"]["referenceIds"] = ["customer-1", "customer-2"]
    data["customers"]["customer-1"].pop("displayName")
    data["customers"]["customer-2"] = {
        "id": "customer-2", "name": "Second Contact", "position": "Manager",
        "email": "second@example.com", "createdAt": "2026-01-01T00:00:00",
    }
    version["metadataSnapshot"] = json.dumps(snapshot)
    version["createdAt"] = "2026-12-30T18:26:22.63185198"
    data["records"]["doc-1"]["locale"] = None
    data["components"]["c2"]["contentText"] = (
        "---\ntitle: Assessment\nlang: pt-BR\nbabel-lang: brazil\n---\n"
        "# Assessment\n\n"
        "| Namespace | Gerado em | Versão do Core-AI | Workloads analisados | "
        "Nós Worker considerados | ML local | Completude geral |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
        "| `applications-lab-2` | 2026-12-30 18:24 UTC | `kubeoptix-core-ai` "
        "| 8 | 1 | Ativo | Parcial |\n"
    )
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.delenv("APP_VERSION", raising=False)

    document = resolve_document("ml-applications-lab-2")
    assert document is not None
    assert document.metadata.namespace == "applications-lab-2"
    assert document.metadata.engine_version is None
    assert document.metadata.openshift_version is None
    assert document.metadata.customer_name == "ACME"
    assert [customer.company for customer in document.metadata.customers] == ["ACME", "ACME"]
    assert document.metadata.version_history[-1].date == "2026-12-30 18:26 UTC"

    monkeypatch.setenv("APP_VERSION", "4.5.6")
    document = resolve_document("ml-applications-lab-2")
    assert document is not None
    assert document.metadata.engine_version == "4.5.6"


def test_column_header_without_data_never_becomes_namespace() -> None:
    assert extract_document_fields(
        "| Namespace | Generated at |\n| :--- | :--- |\n"
    ) == {}
    assert extract_document_fields(
        "| Namespace | Generated at |\n| :--- | :--- |\n"
        "| actual-ns | 2026-12-30 |\n"
    )["namespace"] == "actual-ns"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("kubeoptix-core-ai", None),
        ("kubeoptix-core-ai Generated by 2026", None),
        ("kubeoptix-core-ai v2.4.0", "v2.4.0"),
        ("2.4.0", "2.4.0"),
    ],
)
def test_summary_engine_version_rejects_producer_text(
    value: str, expected: str | None
) -> None:
    assert summary_engine_version({"engine_version": value}) == expected


def test_invalid_document_version_never_uses_another_document(
    configuration: Path,
) -> None:
    response = TestClient(api.app).get(
        "/report/unknown/pdf", params={"versionId": "ver-2"}
    )
    assert response.status_code == 404


def test_deleted_document_and_its_versions_are_not_rendered(
    configuration: Path,
) -> None:
    path = configuration / "documents.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["records"]["doc-1"]["deletedAt"] = "2026-01-03T00:00:00Z"
    path.write_text(json.dumps(data), encoding="utf-8")
    client = TestClient(api.app)
    assert client.get("/report/doc-1/pdf").status_code == 404
    assert client.get("/report/pdf", params={"versionId": "ver-2"}).status_code == 404


def test_load_direct_markdown_path(
    configuration: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    markdown = tmp_path / "ml-applications-lab-2.md"
    markdown.write_text(f"# Direct report\n\n{SUMMARY}", encoding="utf-8")
    (tmp_path / "other.md").write_text("# Other\n", encoding="utf-8")
    (tmp_path / "ml-applications-lab-2_appendix.md").write_text(
        "# Appendix\n", encoding="utf-8"
    )
    bundle = renderer.load_report(markdown)
    assert [item.path.name for item in bundle.reports] == [markdown.name]
    assert len(bundle.appendices) == 1
    output = renderer.build_report_pdf(markdown, tmp_path / "result.pdf")
    assert output.read_bytes().startswith(b"%PDF-")


def test_missing_markdown_uses_local_components(
    configuration: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "REPORTS_DIR", configuration)
    client = TestClient(api.app)
    assert client.get("/report/ml-applications-lab-2.md").status_code == 404
    response = client.get("/report/ml-applications-lab-2.md/pdf")
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")


@pytest.mark.parametrize(
    ("language", "subtitle"),
    [
        ("pt-BR", "Relatório de Assessment Técnico — Red Hat OpenShift"),
        ("en-US", "Red Hat OpenShift Technical Assessment Report"),
        ("es-ES", "Informe de Evaluación Técnica — Red Hat OpenShift"),
        ("it-IT", "Report di Assessment Tecnico — Red Hat OpenShift"),
    ],
)
def test_localized_platform_labels(
    rendered_html: list[str], language: str, subtitle: str
) -> None:
    renderer.render_markdown_pdf(f"---\nlang: {language}\n---\n# Report\n")
    assert rendered_html[-1].count(subtitle) == 1
    assert ">Red Hat OpenShift</p>" in rendered_html[-1]
    assert "Kubernetes" not in rendered_html[-1]


def test_unresolved_customer_reference_fails_explicitly(configuration: Path) -> None:
    path = configuration / "documents.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["customers"].clear()
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Cliente referenciado"):
        resolve_document("doc-1")
