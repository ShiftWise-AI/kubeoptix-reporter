from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from pdf_generator.loader import DEFAULT_REPORTS_PATH
from pdf_generator.renderer import build_report_pdf


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build a KubeOptix PDF from an analyzer report bundle."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--input-dir",
        type=Path,
        help=f"report bundle directory or Markdown file (default: {DEFAULT_REPORTS_PATH})",
    )
    source.add_argument(
        "--manifest",
        type=Path,
        help="specific .manifest.json report bundle",
    )
    parser.add_argument("--output", type=Path, required=True, help="output PDF path")
    parser.add_argument(
        "--metadata-json",
        type=Path,
        help="JSON file with report metadata",
    )
    logo_source = parser.add_mutually_exclusive_group()
    logo_source.add_argument(
        "--logo",
        type=Path,
        help="PNG, SVG, JPEG or WebP logo to use in the report",
    )
    logo_source.add_argument(
        "--logo-base64",
        help="base64-encoded or data URI PNG, SVG, JPEG or WebP logo",
    )
    parser.add_argument(
        "--no-appendix",
        dest="include_appendix",
        action="store_false",
        help="omit report appendices",
    )
    parser.add_argument(
        "--include-appendix",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include report appendices (default: enabled)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        output = build_report_pdf(
            input_dir=args.input_dir or DEFAULT_REPORTS_PATH,
            output=args.output,
            manifest=args.manifest,
            metadata_json=args.metadata_json,
            logo=args.logo,
            logo_base64=args.logo_base64,
            include_appendix=args.include_appendix,
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
