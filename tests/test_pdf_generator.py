import hashlib
import json
from pathlib import Path

import pytest

from pdf_generator.loader import ReportLoadError, load_report
from pdf_generator.models import DEFAULT_LOGO_PATH, ReportMetadata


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
