import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from pdf_generator import build_report_pdf
import pdf_generator.renderer as renderer


PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
    "AScY42YAAAAASUVORK5CYII="
)


@pytest.fixture
def report_bundle(tmp_path: Path) -> Path:
    reports = tmp_path / "reports"
    reports.mkdir()
    assets = reports / "report_assets"
    assets.mkdir()
    image = assets / "fig-cluster-overview.png"
    image.write_bytes(base64.b64decode(PIXEL))
    report = reports / "cluster-report.md"
    report.write_text(
        "---\n"
        "lang: pt-BR\n"
        "report_id: REP-42\n"
        "revision: 3\n"
        "title: Cluster Optimization\n"
        "---\n"
        "# Cluster Report\n\n"
        "## Findings\n\n"
        "🟠 Oversized workload\n\n"
        "🟢 Healthy service\n\n"
        "![Overview][fig-cluster-overview]\n\n"
        "[fig-cluster-overview]: data:image/png;base64," + PIXEL + "\n",
        encoding="utf-8",
    )
    appendix = reports / "cluster-report_appendix.md"
    long_path = "/".join(["platform"] + ["very-long-segment"] * 20)
    appendix.write_text(
        "# Appendix\n\n"
        "| Resource | Path |\n"
        "| --- | --- |\n"
        f"| Deployment | `{long_path}` |\n",
        encoding="utf-8",
    )

    entries = [
        _manifest_entry("report", report, reports, 0),
        _manifest_entry("appendix", appendix, reports, 1),
        _manifest_entry("asset", image, reports, 2),
    ]
    manifest = {
        "schemaVersion": 1,
        "producer": "kubeoptix-analyzer",
        "manifestSha256": hashlib.sha256(
            json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest(),
        "sizeBytes": sum(entry["sizeBytes"] for entry in entries),
        "components": entries,
    }
    manifest_path = reports / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return reports


@pytest.fixture
def metadata_json(tmp_path: Path) -> Path:
    path = tmp_path / "metadata.json"
    path.write_text(
        json.dumps(
            {
                "authors": [
                    {
                        "name": "Ada Lovelace",
                        "role": "Platform Engineer",
                        "organization": "ShiftWise",
                    }
                ],
                "customer list": [
                    {
                        "company": "Example",
                        "contact_name": "Grace Hopper",
                        "environment": "production",
                    }
                ],
                "version_history": [
                    {
                        "version": "3",
                        "date": "2026-12-28",
                        "author": "Ada Lovelace",
                        "changes": "Initial release",
                    }
                ],
                "title": "Cluster Capacity Report",
                "classification": "Confidential",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_build_report_pdf_uses_default_logo(
    report_bundle: Path,
    metadata_json: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered_html: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered_html.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return self.delegate.write_pdf(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    output = tmp_path / "report.pdf"

    result = build_report_pdf(
        input_dir=report_bundle,
        output=output,
        metadata_json=metadata_json,
    )

    assert result == output.resolve()
    assert output.read_bytes().startswith(b"%PDF-")
    assert output.stat().st_size > 100
    assert "data:image/png;base64," in rendered_html[0]
    assert rendered_html[0].count('<section class="appendix-landscape">') == 1


def test_build_report_pdf_uses_custom_logo_and_omits_appendix(
    report_bundle: Path,
    metadata_json: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logo = tmp_path / "customer-logo.svg"
    logo.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        '<rect width="20" height="20" fill="blue"/></svg>',
        encoding="utf-8",
    )
    rendered_html: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered_html.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return self.delegate.write_pdf(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)
    output = tmp_path / "executive.pdf"

    build_report_pdf(
        manifest=report_bundle / "manifest.json",
        output=output,
        metadata_json=metadata_json,
        logo=logo,
        no_appendix=True,
    )

    assert output.read_bytes().startswith(b"%PDF-")
    encoded_logo = base64.b64encode(logo.read_bytes()).decode("ascii")
    assert f"data:image/svg+xml;base64,{encoded_logo}" in rendered_html[0]
    assert "very-long-segment" not in rendered_html[0]


def test_build_report_pdf_generates_complete_document_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "report.md").write_text(
        "# Production Assessment\n\n"
        "## Summary\n\n"
        "Preliminary details\n\n"
        "## 1. Cluster\n\n"
        "Namespace: demo-prod\n\n"
        "### 1.1 Capacity\n\n"
        "## 6. HPA\n\n"
        "```yaml\nspec:\n  minReplicas: 2\n```\n\n"
        "# Appendix\n\n"
        "## Raw Data\n",
        encoding="utf-8",
    )
    rendered_html: list[str] = []
    original_html = renderer.HTML

    class CapturingHTML:
        def __init__(self, *args: object, **kwargs: object) -> None:
            rendered_html.append(str(kwargs["string"]))
            self.delegate = original_html(*args, **kwargs)

        def write_pdf(self, *args: object, **kwargs: object) -> bytes:
            return self.delegate.write_pdf(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", CapturingHTML)

    build_report_pdf(input_dir=reports, output=tmp_path / "fallback.pdf")

    html = rendered_html[0]
    assert "Red Hat OpenShift Technical Assessment Report" in html
    assert "kubeoptix-core-ai" in html
    assert "demo-prod" in html
    assert "Cluster Assessment" in html
    assert "Initial automated assessment report" in html
    assert '<h1 id="production-assessment">' not in html
    assert '<a class="toc-label" href="#1-cluster">' in html
    assert 'href="#summary"' not in html
    assert '<a class="toc-label" href="#appendix-1-appendix">' in html
    assert '<a class="toc-label" href="#appendix-1-raw-data">' in html
    assert html.count('<section class="appendix-landscape">') == 1
    assert "spec:\n  minReplicas: 2" in html


def test_cli_builds_pdf_from_specific_manifest(
    report_bundle: Path, metadata_json: Path, tmp_path: Path
) -> None:
    output = tmp_path / "cli-report.pdf"

    subprocess.run(
        [
            sys.executable,
            "-m",
            "pdf_generator.cli",
            "--manifest",
            str(report_bundle / "manifest.json"),
            "--output",
            str(output),
            "--metadata-json",
            str(metadata_json),
            "--no-appendix",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )

    assert output.read_bytes().startswith(b"%PDF-")
    assert output.stat().st_size > 100


@pytest.mark.parametrize("flag", ["--no-appendix", "--no-include-appendix"])
def test_cli_excludes_inline_and_separate_appendices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    from pdf_generator.cli import main

    (tmp_path / "report.md").write_text(
        "# Report\n\n## 17. End\n\nExecutive text\n\n# Appendix A\n\nInline secret\n",
        encoding="utf-8",
    )
    (tmp_path / "report_appendix.md").write_text(
        "# Raw data\n\nSeparate secret\n", encoding="utf-8"
    )
    captured: list[str] = []
    original_html = renderer.HTML

    def capture(*args: object, **kwargs: object):
        captured.append(str(kwargs["string"]))
        return original_html(*args, **kwargs)

    monkeypatch.setattr(renderer, "HTML", capture)
    assert main(["--input-dir", str(tmp_path), "--output", str(tmp_path / "out.pdf"), flag]) == 0
    assert "Executive text" in captured[0]
    assert "Inline secret" not in captured[0]
    assert "Separate secret" not in captured[0]
    assert '<section class="appendix-landscape">' not in captured[0]


def _manifest_entry(
    component_type: str, path: Path, root: Path, ordinal: int
) -> dict[str, object]:
    content = path.read_bytes()
    media_type = {
        ".md": "text/markdown",
        ".png": "image/png",
    }[path.suffix]
    return {
        "type": component_type,
        "path": path.relative_to(root).as_posix(),
        "ordinal": ordinal,
        "mediaType": media_type,
        "sizeBytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
