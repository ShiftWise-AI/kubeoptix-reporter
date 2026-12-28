from pathlib import Path

from wrapper.apply_pdf_template import (
    prepare_markdown,
    resolve_local_image_path,
    restore_pdf_anchor_markers,
)


PNG_DATA_URI = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAJCAIAAAC0SDtlAAAACXBIWXMA"
    "AB7CAAAewgFu0HU+AAAAJklEQVR4nGP8//8/AymABZlzXUMDqyLNGzfgb"
    "CaSjB+pGhhJjQcAAqUJDaeYu+cAAAAASUVORK5CYII="
)


def test_prepare_markdown_materializes_referenced_png_data_uri(
    tmp_path: Path,
) -> None:
    source = tmp_path / "report.md"
    source.write_text(
        f"![Architecture][fig-arch]\n\n[fig-arch]: {PNG_DATA_URI}\n",
        encoding="utf-8",
    )
    temp_dir = tmp_path / "pdf-input"

    prepared = prepare_markdown(source, temp_dir)

    content = prepared.read_text(encoding="utf-8")
    assert "data:image" not in content
    image = temp_dir / "embedded-images" / "inline-image-1.png"
    assert image.is_file()
    assert f"[fig-arch]: {image.resolve()}" in content


def test_resolve_local_image_path_ignores_data_uri(tmp_path: Path) -> None:
    assert resolve_local_image_path(PNG_DATA_URI, tmp_path) is None


def test_restore_pdf_anchor_markers_preserves_internal_link_targets() -> None:
    content = "KOPTIXPDFANCHORKOPTIXDOC2HEADING1\n"

    assert restore_pdf_anchor_markers(content) == "[[koptixdoc2heading1]]\n"
