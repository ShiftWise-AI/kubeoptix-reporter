import hashlib
import json
from pathlib import Path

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
    assert 'class="status-indicator status-critical status-red"' in parsed.html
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
