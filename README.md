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

The Dashboard sends PDF requests to Reporter with immutable `documentId` and `versionId` values. Reporter retrieves the version metadata, manifest, and archive from Configurations' `/documents/{documentId}/versions/{versionId}` endpoints, verifies every component, and renders the PDF without consulting current report files or metadata. Version-only requests retain the aggregate snapshot contract for compatibility.

```mermaid
flowchart LR
    Dashboard[KubeOptix Dashboard] --> Reporter[Reporter API]
    Reporter --> Files[Uploaded Markdown storage]
    Reporter --> Configurations[Configurations API]
    Configurations --> Metadata[(Document metadata and versions)]
    Reporter --> PDF[Localized PDF]
```

### Project Structure

- `src/api.py`: FastAPI entrypoint
- `src/pdf_report/`: request models, Markdown parsing, templates, styles, and WeasyPrint rendering
- `pdf_generator/`: report metadata models and analyzer manifest/bundle loading
- `assets/default-logo.svg`: default corporate logo used when metadata does not provide an existing logo
- `helm/kubeoptix-reporter/`: Helm chart for deployment
- `install.sh`: validates access to OpenShift, installs or upgrades the Helm release, starts the build, and waits for the rollout
- `pyproject.toml`: runtime and test dependencies

## Prerequisites

- Python 3.11+
- `pip` and a virtual environment
- WeasyPrint native libraries: Pango, HarfBuzz, Fontconfig, and fonts

The provided `Containerfile` uses Red Hat UBI 9 with Python 3.11 and installs the required native libraries.

## Quick Start

1. Create and activate a virtual environment:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. Install Python dependencies:

   ```bash
   pip install '.[test]'
   ```

3. Start the API locally:

   ```bash
   python3 -m uvicorn src.api:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Validate the service:

   ```bash
   curl http://localhost:8000/health
   ```

The API listens on port `8000` by default.

## Configuration

The service reads the following environment variables:

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `KUBEOPTIX_API_HOST` | No | `0.0.0.0` | Container API bind host |
| `KUBEOPTIX_API_PORT` | No | `8000` | Container API port |
| `CONFIGURATIONS_API_URL` | No | `http://configurations-api:8000` | Configurations API base URL |
| `LOG_LEVEL` | No | `INFO` | Application log level |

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

### Generate a PDF report

```http
POST /render
```

The JSON body contains Markdown and optional rendering metadata:

```json
{
  "markdown": "---\nlang: pt-BR\nreport_id: REP-42\nrevision: 3\n---\n# Relatório\n",
  "lang": "pt-BR",
  "report_id": "REP-42",
  "revision": "3"
}
```

```bash
curl -f -o report.pdf \
  -H 'Content-Type: application/json' \
  --data @request.json \
  http://localhost:8000/render
```

Supported locales are `pt-BR`, `en-US`, `es-ES`, and `it-IT`. Request values override matching YAML front matter values.

### Dashboard compatibility endpoints

- `PUT` or `POST /report/{filename}` stores raw Markdown.
- `GET /report/{filename}` returns stored Markdown.
- `GET /report/{filename}/pdf` renders a stored Markdown report.
- `GET /report/{versionId}/pdf` and `GET /report/pdf?versionId=...` render an
  immutable snapshot retrieved from Configurations. An incoming `Authorization`
  header is forwarded only to the Configurations service and its same-origin
  component URLs.
- `GET /report/pdf?documentId=...&versionId=...` renders a document-scoped
  immutable version using its metadata, manifest, and ZIP archive. This is the
  Dashboard version history contract; a missing version fails explicitly rather
  than exporting the current report.

### Report localization (i18n)

The generated report is fully localized from the locale copied into the immutable version snapshot. Only four BCP 47 locales are supported, with no fallback:

- `pt-BR`
- `en-US`
- `es-ES`
- `it-IT`

### PDF generation details

YAML front matter is parsed as metadata, Markdown tables and internal anchors are preserved, and EOF Base64 image references are passed to WeasyPrint. The renderer applies a fresh Jinja2 template and CSS, then exports an A4 PDF. CPU-bound rendering runs in a worker thread from the async endpoint.

## Development & Testing

Install the test dependencies and run `pytest`:

```bash
pip install '.[test]'
python -m pytest tests
```

The suite covers CI release automation, API rendering, supported locales, YAML front matter, Markdown tables, and Base64 image references.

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
