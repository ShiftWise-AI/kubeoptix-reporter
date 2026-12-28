# KubeOptix Reporter

> **One-line elevator pitch:** Store KubeOptix Markdown reports and render versioned, localized PDF documents from Configurations API metadata.

[![CI](https://img.shields.io/github/actions/workflow/status/ShiftWise-AI/kubeoptix-reporter/ci-release.yml?branch=main&style=flat-square)](https://github.com/ShiftWise-AI/kubeoptix-reporter/actions)
[![Release](https://img.shields.io/github/v/release/ShiftWise-AI/kubeoptix-reporter?style=flat-square)](https://github.com/ShiftWise-AI/kubeoptix-reporter/releases)
[![License](https://img.shields.io/github/license/ShiftWise-AI/kubeoptix-reporter?style=flat-square)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)

**Project status:** Active development.

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Architecture & Ecosystem Role](#architecture--ecosystem-role)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Usage & Examples](#usage--examples)
- [Development & Testing](#development--testing)
- [Contributing](#contributing)
- [Security](#security)
- [License](#license)

## Overview

KubeOptix Reporter is a FastAPI service that stores Markdown reports and generates ShiftWise AI PDF documents. It is designed to run as a non-root container on OpenShift and can be deployed with the Helm chart in this repository.

## Key Features

- Saves and serves Markdown report files through a FastAPI service.
- Renders immutable historical PDFs exclusively from Configurations version snapshots.
- Supports `pt-BR`, `en-US`, `es-ES`, and `it-IT` PDF content.
- Provides utilities for Markdown-to-PDF/DOCX conversion, table export, and image processing.
- Includes an OpenShift Helm chart with probes and optional persistent storage.

## Architecture & Ecosystem Role

The Dashboard sends PDF requests to Reporter with an immutable `versionId`. Reporter retrieves one aggregate snapshot/manifest from Configurations, verifies every component, and renders the PDF without consulting current report files or metadata.

```mermaid
flowchart LR
    Dashboard[KubeOptix Dashboard] --> Reporter[Reporter API]
    Reporter --> Files[Uploaded Markdown storage]
    Reporter --> Configurations[Configurations API]
    Configurations --> Metadata[(Document metadata and versions)]
    Reporter --> PDF[Localized PDF]
```

### Project Structure

- `src/api.py`: API layer that stores Markdown files and renders PDFs
- `src/pdf_report/`: validated report models, Markdown parsing, Jinja2 templates, CSS, and WeasyPrint PDF rendering
- `wrapper/`: conversion and formatting utilities
  - `md2pdf.py`: convert Markdown to PDF
  - `md2docx.py`: convert Markdown to DOCX
  - `md2excel.py`: convert Markdown tables to Excel worksheets
  - `md2images.py`: extract images from Markdown and convert them to PNG
  - `apply_pdf_template.py`: compatibility adapter for the modular PDF renderer
  - `i18n/`: locale catalogs and rendering helpers used to localize the generated report (`pt-BR`, `en-US`, `es-ES`, `it-IT`)
- `template/`: bundled fallback logo
- `helm/kubeoptix-reporter/`: Helm chart for deployment
- `install.sh`: validates access to OpenShift, installs or upgrades the Helm release, starts the build, and waits for the rollout
- `requeriments.txt`: pinned Python runtime dependencies

## Prerequisites

- Python 3.11+
- `pip` and a virtual environment
- local PDF generation requires the tools used by the selected wrapper:
   - `pandoc` (the API can use the bundled copy supplied by `pypandoc_binary`)
   - `weasyprint` for `wrapper/md2pdf.py`
   - `cairosvg`, Pillow, and the other Python packages in `requeriments.txt` for template image processing

The provided `Containerfile` installs Python, the required native libraries, Python dependencies, and DejaVu fonts.

## Quick Start

1. Create and activate a virtual environment:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. Install Python dependencies:

   ```bash
   pip install -r requeriments.txt
   ```

3. Start the API locally:

   ```bash
   uvicorn src.api:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Validate the service:

   ```bash
   curl http://localhost:8000/health
   ```

The API listens on port `8000` by default. For local execution, create the configured report directory before saving a report if it does not already exist:

```bash
mkdir -p /app/data/reports
```

## Configuration

The service reads the following environment variables:

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `DATA_DIR` | No | `/app/data/reports` | Directory where Markdown reports are stored |
| `PDF_TEMPLATE_DIR` | No | `/app/template` | Directory containing PDF template assets |
| `CONFIGURATIONS_API_URL` | No | `http://configurations-api:8000` | Configurations API base URL |
| `LOG_LEVEL` | No | `INFO` | Application log level |
Historical PDF rendering does not use environment metadata defaults. Report, locale, metadata, and every manifest-declared component must be present and verified in the version snapshot. A customer logo is optional; if declared, it must be versioned and verified.

## Usage & Examples

### API endpoints

### Health check

```http
GET /health
```

Returns:

```json
{ "status": "ok" }
```

### Save a Markdown report

```http
PUT /report/{filename}
POST /report/{filename}
```

The request body is the Markdown content. The filename must end in `.md`.

```bash
curl --data-binary @report.md \
   -X PUT http://localhost:8000/report/report.md
```

The endpoint accepts only a plain filename ending in `.md`; path traversal and subdirectories are rejected. The file is written atomically and returns:

```json
{ "filename": "report.md", "status": "saved" }
```

### Download a Markdown report

```http
GET /report/{filename}
```

The response has media type `text/markdown` and returns `404` when the file does not exist.

### Generate a PDF report

```http
GET /report/pdf?versionId={uuid}
```

This endpoint does not render Markdown from the upload storage. It requests:

```http
GET /versions/{versionId}/snapshot
```

The incoming `Authorization` header is forwarded to the Configurations API and same-origin component URLs. The snapshot manifest is authoritative: every component must exist, use a valid SHA-256 checksum, and match its declared size. Current settings, files, or metadata are never used as fallback. If the snapshot has no customer logo, the Reporter uses its bundled ShiftWise logo; a logo declared by snapshot metadata must be present and verified. The snapshot locale must be one of `pt-BR`, `en-US`, `es-ES`, or `it-IT`.

```bash
curl -f -o report.pdf \
   -H "Authorization: Bearer ${TOKEN}" \
   "http://localhost:8000/report/pdf?versionId=${VERSION_ID}"
```

The legacy route remains temporarily as an adapter:

```http
GET /report/{filename}/pdf?versionNumber=1.0
```

It resolves exactly one `versionId` before rendering. Zero matches return `404`; ambiguous aliases return `409`.

Reports stored directly in `DATA_DIR` can be rendered with:

```http
GET /report/{filename}/pdf
```

When a matching `{filename-stem}_appendix.md` exists, it is appended automatically. Relative assets are resolved from `DATA_DIR`.

The configurations API must be reachable from the reporter container. Its default base URL is `http://configurations-api:8000`.

### Report localization (i18n)

The generated report is fully localized from the locale copied into the immutable version snapshot. Only four BCP 47 locales are supported, with no fallback:

- `pt-BR`
- `en-US`
- `es-ES`
- `it-IT`

Translations are centralized in [`wrapper/i18n/`](wrapper/i18n), with one message-catalog module per locale (`pt_br.py`, `en_us.py`, `es_es.py`, `it_it.py`) and shared rendering/validation helpers in `wrapper/i18n/__init__.py`. This is the single place to add or adjust translated report text; the Markdown/AsciiDoc generation code in `wrapper/apply_pdf_template.py` never hardcodes locale-specific strings.

### Wrapper tools

### Convert Markdown to PDF

```bash
python wrapper/md2pdf.py input.md output.pdf
python wrapper/md2pdf.py ./docs ./pdf-output
```

This standalone wrapper uses the same Jinja2, Markdown, and WeasyPrint pipeline as the API.

### Convert Markdown to DOCX

```bash
python wrapper/md2docx.py report.md
```

### Extract Markdown images and convert them to PNG

```bash
python wrapper/md2images.py ./docs ./files --verbose
```

### Convert Markdown tables to Excel files

```bash
python wrapper/md2excel.py --md-file report.md --files-dir ./files --inventory-events ./events.tsv
```

### PDF generation details

The PDF renderer strips YAML front matter, preserves manifest ordering, and combines the report and appendices into localized linked sections. Markdown is parsed into HTML with table and inline-code support, rendered through [`src/pdf_report/templates/report.html`](src/pdf_report/templates/report.html) and [`src/pdf_report/templates/styles.css`](src/pdf_report/templates/styles.css), then exported as A4 PDF by WeasyPrint. All fixed report text is localized through [`wrapper/i18n`](wrapper/i18n), and metadata is validated by Pydantic before rendering.

## Development & Testing

Install the test dependencies and run `pytest`:

```bash
pip install -r requeriments.txt -r requirements-dev.txt
pytest
```

The suite covers the four locale catalogs, historical snapshot validation and checksum enforcement, report/appendix composition, internal links, front matter and assets, legacy ambiguity, localization, and PDF template preparation.

### Helm deployment

The Helm chart is located in:

- `helm/kubeoptix-reporter/`

It is intended primarily for OpenShift and includes:

- a `BuildConfig` that builds `Containerfile` from the configured Git repository;
- an `ImageStream` and a `StatefulSet` running one replica by default;
- a `ClusterIP` service on port `8000`;
- startup, readiness, and liveness probes using `/health`;
- an optional existing PVC mounted at `/app/data`, with reports stored at `/app/data/reports`;
- a single-replica policy enabled by default.

The example values expect an existing Git authentication Secret named `github-auth` and an existing PVC named `harvester-app-data`. Change these values for another cluster or disable the build/persistence features when appropriate.

### Install with `install.sh`

The script requires `oc`, `helm`, an authenticated OpenShift session, the Git Secret, and the values file:

```bash
oc login <cluster-url>
./install.sh --values helm/kubeoptix-reporter/values.example.yaml
```

The script creates the `shiftwise-ai` namespace when needed, runs `helm lint`, installs or upgrades the release, starts or follows the OpenShift build, waits for the rollout, and prints the service name. Override defaults with `NAMESPACE`, `RELEASE_NAME`, `TIMEOUT`, and the cleanup flags documented in the script's `--help` output.

For a plain Helm installation without the build helper:

```bash
helm lint helm/kubeoptix-reporter -f values.yaml
helm upgrade --install kubeoptix-reporter helm/kubeoptix-reporter \
   --namespace shiftwise-ai --create-namespace -f values.yaml
```

## Contributing

Contributions are welcome. Read the repository's [CONTRIBUTING.md](CONTRIBUTING.md) before submitting a pull request.

## Security

Report content and Configurations metadata can contain confidential business information. Restrict access to report storage and avoid including credentials in report files or issues. Do not report vulnerabilities through public issues; contact project maintainers through a private channel.

### Third-party notices

Technical product names and links in report content remain the property of their respective trademark owners. Third-party dependencies and components remain subject to their respective license terms.

## Notes

- The project is designed for OpenShift-style environments and expects a Configurations API to provide document metadata, version history, participant data, and optionally a logo.
- The conversion wrappers may require package installation on the host environment before use.
- The container runs as UID `1001` after the image build and keeps `/app` group-writable for OpenShift-compatible arbitrary UID behavior.
- The project uses English as the code-comment language, while generated document content and metadata can be customized by environment variables and API responses.

## License

Unless otherwise noted, the original source code and project configuration are licensed under the [Apache License 2.0](LICENSE).
