from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Mapping

from pdf_generator.models import Author, Customer, ReportMetadata, VersionHistory
from pdf_generator.parser import extract_document_fields, summary_engine_version


DEFAULT_CONFIG_DIR = "/app/data/configuration"
MISSING = "—"


class ConfigurationError(ValueError):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.status_code = status_code


@dataclass(frozen=True)
class ResolvedDocument:
    metadata: ReportMetadata
    locale: str | None
    reports: tuple[str, ...]
    appendices: tuple[str, ...]


def resolve_document(
    identifier: str | None = None,
    *,
    version_id: str | None = None,
    version_number: str | None = None,
    markdown: str | None = None,
) -> ResolvedDocument | None:
    """Return None when documents.json cannot satisfy the lookup.

    ``markdown`` is the on-disk report; without it the stored components are used.
    """
    data = _load_documents()
    if data is None:
        return None
    versions = _mapping(data.get("documentVersions"))
    record = _find_record(data, identifier or version_id)
    if record is None:
        records = _mapping(data.get("records"))
        deleted_match = identifier is not None and any(
            isinstance(item, dict)
            and item.get("deletedAt") is not None
            and identifier in (key, item.get("id"), item.get("name"), item.get("title"))
            for key, item in records.items()
        )
        if deleted_match or version_id in versions or identifier in versions:
            raise ConfigurationError("Documento ou versão não encontrada", 404)
        return None

    if version_id is None and identifier in versions:
        version_id = identifier
    if version_number is not None:
        version = next(
            (
                item
                for item in _record_versions(data, record)
                if version_number
                in (str(item.get("versionLabel")), str(item.get("sequence")))
            ),
            None,
        )
    else:
        version = versions.get(version_id or record.get("currentVersionId"))
    if (
        not isinstance(version, dict)
        or version.get("document") != record.get("id")
        or version.get("deletedAt") is not None
    ):
        raise ConfigurationError("Versão não encontrada no documento", 404)

    reports, appendices = (
        _components(data, version) if markdown is None else ((), ())
    )
    summary = extract_document_fields(
        markdown if markdown is not None else "\n\n".join(reports)
    )
    snapshot = _snapshot(version)
    namespace = _text(
        snapshot.get("namespace")
        or record.get("namespace")
        or summary.get("namespace")
    )
    locale = record.get("locale")
    metadata = ReportMetadata(
        from_configuration=True,
        report_id=_text(record.get("id")),
        document_id=_text(record.get("id")),
        revision=_revision(version),
        snapshot_hash=_text(version.get("manifestSha256")),
        project_manager=_text(
            snapshot.get("projectManager") or record.get("projectManager")
        ),
        description=_text(
            version.get("description")
            or snapshot.get("description")
            or record.get("description")
        ),
        generated_at=_timestamp(version.get("createdAt") or record.get("updatedAt")),
        openshift_version=_text(
            _pick(snapshot, "openshiftVersion", "ocpVersion", "platformVersion")
            or summary.get("openshift_version")
        ),
        engine_version=_text(
            _pick(snapshot, "engineVersion", "coreAiVersion")
            or summary_engine_version(summary)
            or os.getenv("APP_VERSION")
        ),
        namespace=namespace,
        customer_name=_text(
            _mapping(snapshot.get("customer") or snapshot.get("costumer")).get(
                "displayName"
            )
        ),
        authors=_authors(data, snapshot),
        customers=_customers(data, snapshot, namespace),
        version_history=_history(data, record),
    )
    return ResolvedDocument(
        metadata=metadata,
        locale=str(locale) if locale else None,
        reports=reports,
        appendices=appendices,
    )


def _load_documents() -> dict[str, Any] | None:
    path = Path(os.getenv("KUBEOPTIX_CONFIG_DIR", DEFAULT_CONFIG_DIR)) / (
        "documents.json"
    )
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigurationError("documents.json inválido ou ilegível", 500) from exc
    if not isinstance(value, dict):
        raise ConfigurationError("documents.json deve conter um objeto", 500)
    return value


def _find_record(
    data: Mapping[str, Any], identifier: str | None
) -> dict[str, Any] | None:
    if not identifier:
        return None
    records = {
        key: value
        for key, value in _mapping(data.get("records")).items()
        if isinstance(value, dict) and value.get("deletedAt") is None
    }
    if identifier in records:
        return records[identifier]
    version = _mapping(data.get("documentVersions")).get(identifier)
    if isinstance(version, dict):
        return records.get(version.get("document"))
    for field in ("id", "name", "title"):
        matches = [item for item in records.values() if item.get(field) == identifier]
        if len(matches) > 1:
            raise ConfigurationError(
                "Mais de um documento corresponde ao identificador", 409
            )
        if matches:
            return matches[0]
    return None


def _record_versions(
    data: Mapping[str, Any], record: Mapping[str, Any]
) -> list[dict[str, Any]]:
    return sorted(
        (
            item
            for item in _mapping(data.get("documentVersions")).values()
            if isinstance(item, dict)
            and item.get("document") == record.get("id")
            and item.get("deletedAt") is None
        ),
        key=lambda item: item.get("sequence") or 0,
    )


def _snapshot(version: Mapping[str, Any]) -> dict[str, Any]:
    value = version.get("metadataSnapshot")
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ConfigurationError("metadataSnapshot inválido") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigurationError("metadataSnapshot deve conter um objeto")
    return value


def _components(
    data: Mapping[str, Any], version: Mapping[str, Any]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    selected = sorted(
        (
            item
            for item in _mapping(data.get("components")).values()
            if isinstance(item, dict)
            and item.get("version") == version.get("id")
            and item.get("componentType") in {"report", "appendix"}
        ),
        key=lambda item: item.get("ordinal") or 0,
    )
    if any(not isinstance(item.get("contentText"), str) for item in selected):
        raise ConfigurationError("Componente sem contentText")
    reports, appendices = (
        tuple(
            item["contentText"]
            for item in selected
            if item["componentType"] == kind
        )
        for kind in ("report", "appendix")
    )
    if not reports:
        raise ConfigurationError("Versão sem componente de relatório")
    return reports, appendices


def _authors(data: Mapping[str, Any], snapshot: Mapping[str, Any]) -> list[Author]:
    catalog = _mapping(data.get("authors"))
    items = snapshot.get("authors") or [
        {"referenceId": key} for key in snapshot.get("authorIds") or []
    ]
    result: list[Author] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        fallback = _mapping(catalog.get(item.get("referenceId")))
        name, position, email = (
            _text(item.get(key) or fallback.get(key))
            for key in ("name", "position", "email")
        )
        if name:
            result.append(Author(name=name, role=position, email=email))
    return result


def _customers(
    data: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    namespace: str | None,
) -> list[Customer]:
    customer = _mapping(snapshot.get("customer") or snapshot.get("costumer"))
    catalog = _mapping(data.get("customers"))
    display_name = _text(customer.get("displayName"))
    result: list[Customer] = []
    for reference in customer.get("referenceIds") or []:
        entry = _mapping(catalog.get(reference))
        if not entry:
            raise ConfigurationError("Cliente referenciado não encontrado")
        result.append(
            Customer(
                company=_text(entry.get("displayName")) or display_name or MISSING,
                contact_name=_text(entry.get("name")) or MISSING,
                role=_text(entry.get("position")) or MISSING,
                email=_text(entry.get("email")) or MISSING,
                environment=_text(entry.get("namespace")) or namespace or MISSING,
            )
        )
    if not result and display_name:
        result.append(
            Customer(
                company=display_name,
                contact_name=MISSING,
                role=MISSING,
                email=MISSING,
                environment=MISSING,
            )
        )
    return result


def _history(
    data: Mapping[str, Any], record: Mapping[str, Any]
) -> list[VersionHistory]:
    return [
        VersionHistory(
            version=_revision(version) or MISSING,
            date=_timestamp(version.get("createdAt")) or MISSING,
            author=", ".join(
                author.name for author in _authors(data, _snapshot(version))
            )
            or _text(version.get("createdBy")),
            changes=_text(version.get("description")) or MISSING,
        )
        for version in _record_versions(data, record)
    ]


def _revision(version: Mapping[str, Any]) -> str | None:
    return _text(version.get("versionLabel") or version.get("sequence"))


def _timestamp(value: Any) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _pick(values: Mapping[str, Any], *keys: str) -> Any:
    return next((values[key] for key in keys if values.get(key)), None)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return None if value in (None, "") else str(value)
