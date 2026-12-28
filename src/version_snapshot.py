import base64
import hashlib
import hmac
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from wrapper.i18n import UnsupportedLocaleError, validate_locale

CHECKSUM_RE = re.compile(r"^[0-9a-fA-F]{64}$")
AUTH_ERROR_CODES = {401: "UNAUTHORIZED", 403: "FORBIDDEN"}
UPSTREAM_ERROR_DETAILS = {
    "INVALID_MANIFEST": "Manifesto de versão inválido",
    "INCOMPLETE_VERSION": "Versão incompleta",
    "CHECKSUM_MISMATCH": "Checksum de componente divergente",
    "CONTENT_STORE_UNAVAILABLE": "Armazenamento de conteúdo indisponível",
}


class SnapshotPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    versionId: str | None = None
    id: str | None = None
    documentId: str | None = None
    version: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    snapshot: dict[str, Any] | None = None
    manifest: dict[str, Any] | None = None
    components: list[dict[str, Any]] | None = None


class SnapshotContractError(Exception):
    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SnapshotComponent:
    path: str
    kind: str
    content: bytes
    checksum: str
    content_type: str
    ordinal: int


@dataclass(frozen=True)
class VersionSnapshot:
    version_id: str
    metadata: dict[str, Any]
    components: tuple[SnapshotComponent, ...]


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def _required_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", f"Campo obrigatório ausente: {field}"
        )
    return value.strip()


def _records(value: Any, field: str) -> list[dict[str, str]]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    records: list[dict[str, str]] = []
    for item in values:
        if isinstance(item, str):
            records.append({"name": item})
            continue
        if not isinstance(item, dict):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", f"Campo inválido: {field}"
            )
        record = {
            key: str(item[key])
            for key in (
                "name",
                "displayName",
                "responsible",
                "responsibleName",
                "contact_name",
                "contactName",
                "position",
                "role",
                "email",
                "organization",
                "department",
                "company",
                "contact_email",
                "contactEmail",
                "contract_id",
                "contractId",
                "project_id",
                "projectId",
                "id",
            )
            if item.get(key) is not None
        }
        if "name" not in record and "displayName" in record:
            record["name"] = record["displayName"]
        if "name" not in record:
            for key in ("responsible", "responsibleName", "contact_name", "contactName"):
                if key in record:
                    record["name"] = record[key]
                    break
        records.append(record)
    return records


def _version_records(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    records: list[dict[str, str]] = []
    for item in values:
        if not isinstance(item, dict):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Campo inválido: metadata.versionHistory"
            )
        author = item.get("author")
        if isinstance(author, dict):
            author = _first_value(author.get("name"), author.get("displayName"))
        record = {
            "version": str(
                _first_value(
                    item.get("version"),
                    item.get("versionNumber"),
                    item.get("revision"),
                )
                or ""
            ),
            "date": str(
                _first_value(
                    item.get("date"),
                    item.get("createdAt"),
                    item.get("created_at"),
                    item.get("publishedAt"),
                )
                or ""
            ),
            "author": str(author or ""),
            "description": str(item.get("description") or ""),
        }
        if record["version"]:
            records.append(record)
    return records


def _component_path(component: dict[str, Any]) -> str | None:
    value = _first_value(
        component.get("path"),
        component.get("logicalPath"),
        component.get("relativePath"),
        component.get("name"),
    )
    return value if isinstance(value, str) else None


def _component_kind(component: dict[str, Any]) -> str:
    value = _first_value(
        component.get("kind"),
        component.get("type"),
        component.get("role"),
        component.get("category"),
        component.get("purpose"),
        component.get("componentType"),
    )
    normalized = str(value or "asset").strip().lower().replace("-", "_")
    aliases = {
        "main_report": "report",
        "markdown_report": "report",
        "appendice": "appendix",
        "appendixes": "appendix",
        "image": "asset",
        "company_logo": "logo",
        "customer_logo": "logo",
    }
    return aliases.get(normalized, normalized)


def _component_checksum(component: dict[str, Any]) -> str:
    checksum = _first_value(
        component.get("sha256"),
        component.get("sha256Checksum"),
        component.get("checksumSha256"),
        component.get("checksum"),
        component.get("digest"),
    )
    if isinstance(checksum, dict):
        algorithm = str(checksum.get("algorithm") or "").lower()
        if algorithm and algorithm not in {"sha256", "sha-256"}:
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "O manifesto deve usar SHA-256"
            )
        checksum = _first_value(checksum.get("value"), checksum.get("sha256"))
    checksum_text = str(checksum or "").strip()
    if checksum_text.lower().startswith("sha256:"):
        checksum_text = checksum_text.split(":", 1)[1]
    if not CHECKSUM_RE.fullmatch(checksum_text):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Checksum SHA-256 ausente ou inválido no manifesto"
        )
    return checksum_text.lower()


def _safe_component_path(raw_path: Any) -> str:
    path = _required_string(raw_path, "components[].path")
    candidate = Path(path.replace("\\", "/"))
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Caminho de componente inválido no manifesto"
        )
    return candidate.as_posix()


def _decode_inline_content(component: dict[str, Any], kind: str) -> bytes | None:
    encoding = str(
        _first_value(
            component.get("contentEncoding"), component.get("encoding")
        )
        or ""
    ).lower()
    raw_content = _first_value(
        component.get("content"),
        component.get("markdownContent"),
        component.get("contentText"),
        component.get("text"),
    )
    if (
        raw_content is not None
        and encoding != "base64"
        and not (isinstance(raw_content, str) and raw_content.startswith("data:"))
    ):
        if isinstance(raw_content, str):
            return raw_content.encode("utf-8")
        if isinstance(raw_content, (bytes, bytearray)):
            return bytes(raw_content)

    raw_data = _first_value(
        raw_content
        if encoding == "base64"
        or (isinstance(raw_content, str) and raw_content.startswith("data:"))
        else None,
        component.get("contentBase64"),
        component.get("binaryBase64"),
        component.get("base64"),
        component.get("dataBase64"),
        component.get("data"),
    )
    if not isinstance(raw_data, str):
        return None
    if raw_data.startswith("data:"):
        if "," not in raw_data:
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Data URI inválida no componente"
            )
        raw_data = raw_data.split(",", 1)[1]
    try:
        return base64.b64decode("".join(raw_data.split()), validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", f"Conteúdo base64 inválido para {kind}"
        ) from exc


def _same_origin(url: httpx.URL, base_url: httpx.URL) -> bool:
    def port(value: httpx.URL) -> int | None:
        return value.port or (443 if value.scheme == "https" else 80)

    return (url.scheme, url.host, port(url)) == (
        base_url.scheme,
        base_url.host,
        port(base_url),
    )


def _upstream_contract_error(
    response: httpx.Response,
    fallback_status: int,
    fallback_code: str,
    fallback_detail: str,
) -> SnapshotContractError:
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    code = payload.get("code") if isinstance(payload, dict) else None
    if code in UPSTREAM_ERROR_DETAILS:
        return SnapshotContractError(
            response.status_code, code, UPSTREAM_ERROR_DETAILS[code]
        )
    return SnapshotContractError(fallback_status, fallback_code, fallback_detail)


async def _component_content(
    client: httpx.AsyncClient,
    component: dict[str, Any],
    kind: str,
    authorization: str | None,
) -> tuple[bytes, str]:
    inline = _decode_inline_content(component, kind)
    if inline is not None:
        return inline, str(
            component.get("mimeType") or component.get("contentType") or ""
        )

    content_url = _first_value(
        component.get("contentUrl"),
        component.get("downloadUrl"),
        component.get("downloadPath"),
        component.get("contentPath"),
        component.get("url"),
        component.get("href"),
    )
    if not isinstance(content_url, str) or not content_url.strip():
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Conteúdo de componente ausente no snapshot"
        )

    request_url = httpx.URL(content_url)
    headers: dict[str, str] = {}
    if authorization and (
        not request_url.is_absolute_url
        or _same_origin(request_url, client.base_url)
    ):
        headers["Authorization"] = authorization
    try:
        response = await client.get(content_url, headers=headers)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code in AUTH_ERROR_CODES:
            raise SnapshotContractError(
                status_code, AUTH_ERROR_CODES[status_code], "Acesso negado ao snapshot"
            ) from exc
        if status_code == 404:
            raise SnapshotContractError(
                422, "INCOMPLETE_VERSION", "Componente declarado não encontrado"
            ) from exc
        raise _upstream_contract_error(
            exc.response,
            503,
            "CONTENT_STORE_UNAVAILABLE",
            "Armazenamento de conteúdo indisponível",
        ) from exc
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "CONTENT_STORE_UNAVAILABLE", "Armazenamento de conteúdo indisponível"
        ) from exc
    return response.content, response.headers.get("content-type", "")


def _merge_components(
    manifest_components: list[Any],
    content_components: list[Any],
) -> list[dict[str, Any]]:
    supplemental_by_path: dict[str, dict[str, Any]] = {}
    for item in content_components:
        if not isinstance(item, dict):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Componente de conteúdo inválido"
            )
        path = _component_path(item)
        if path:
            supplemental_by_path[path] = item

    merged: list[dict[str, Any]] = []
    for item in manifest_components:
        if not isinstance(item, dict):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Manifesto de componentes inválido"
            )
        path = _component_path(item)
        supplemental = supplemental_by_path.get(path, {}) if path else {}
        supplemental = {
            key: value
            for key, value in supplemental.items()
            if key
            in {
                "content",
                "contentBase64",
                "binaryBase64",
                "base64",
                "dataBase64",
                "data",
                "markdownContent",
                "contentText",
                "text",
                "contentEncoding",
                "encoding",
                "contentUrl",
                "downloadUrl",
                "downloadPath",
                "contentPath",
                "url",
                "href",
            }
        }
        merged.append({**item, **supplemental})
    return merged


def _normalize_metadata(
    root: dict[str, Any],
    version_data: dict[str, Any],
    metadata: dict[str, Any],
) -> dict[str, Any]:
    dates = metadata.get("dates")
    dates = dates if isinstance(dates, dict) else {}
    title = _required_string(
        _first_value(
            metadata.get("title"),
            metadata.get("documentTitle"),
            metadata.get("description"),
        ),
        "metadata.title",
    )
    version = _required_string(
        str(
            _first_value(
                version_data.get("versionNumber"),
                version_data.get("versionLabel"),
                metadata.get("version"),
                metadata.get("versionNumber"),
                metadata.get("revision"),
            )
            or ""
        ),
        "versionNumber",
    )
    status = _required_string(
        _first_value(metadata.get("status"), version_data.get("status")),
        "metadata.status",
    )
    created_at = _required_string(
        _first_value(
            version_data.get("createdAt"),
            version_data.get("publishedAt"),
            metadata.get("createdAt"),
            metadata.get("publishedAt"),
            metadata.get("created_at"),
            metadata.get("published_at"),
            dates.get("createdAt"),
            dates.get("publishedAt"),
        ),
        "metadata.dates",
    )
    try:
        locale = validate_locale(
            _first_value(
                metadata.get("locale"),
                metadata.get("language"),
                metadata.get("babelLang"),
            )
        )
    except UnsupportedLocaleError as exc:
        raise SnapshotContractError(422, "INVALID_MANIFEST", str(exc)) from exc

    authors = _records(
        _first_value(metadata.get("authors"), metadata.get("author")),
        "metadata.authors",
    )
    customers = _records(
        _first_value(
            metadata.get("customers"),
            metadata.get("clients"),
            metadata.get("costumers"),
            metadata.get("customer"),
            metadata.get("costumer"),
        ),
        "metadata.customers",
    )
    project_value = _first_value(metadata.get("project"), metadata.get("projectName"))
    if isinstance(project_value, dict):
        project_value = _first_value(project_value.get("name"), project_value.get("id"))
    project_manager = _first_value(
        metadata.get("projectManager"),
        metadata.get("manager"),
        metadata.get("project_manager"),
    )

    customers_label = ", ".join(
        item["name"] for item in customers if item.get("name")
    )
    if not customers_label and isinstance(metadata.get("customerName"), str):
        customers_label = metadata["customerName"]
        customers = [{"name": customers_label}]
    if not authors or not all(author.get("name") for author in authors):
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Autores ausentes no snapshot"
        )
    if not customers or not customers_label:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Clientes ausentes no snapshot"
        )
    if not isinstance(project_value, str) or not project_value.strip():
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Projeto ausente no snapshot"
        )
    if not isinstance(project_manager, str) or not project_manager.strip():
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Gerente de projeto ausente no snapshot"
        )
    logo_reference = metadata.get("logo")
    if isinstance(logo_reference, dict):
        logo_reference = _first_value(
            logo_reference.get("path"),
            logo_reference.get("logicalPath"),
            logo_reference.get("componentId"),
        )
    version_history = _version_records(
        _first_value(
            metadata.get("versionHistory"),
            metadata.get("version_history"),
            metadata.get("versions"),
        )
    )
    if not version_history:
        version_history = [
            {
                "version": version,
                "date": created_at,
                "author": next(
                    (item.get("name") for item in authors if item.get("name")), ""
                ),
                "description": str(
                    _first_value(
                        metadata.get("description"), metadata.get("summary"), ""
                    )
                    or ""
                ),
            }
        ]
    return {
        "title": title,
        "description": str(
            _first_value(metadata.get("description"), metadata.get("summary"), title)
        ),
        "customer": customers_label,
        "customers": customers,
        "authors": authors,
        "author": next(
            (item.get("name") for item in authors if item.get("name")), ""
        ),
        "project": project_value,
        "project_manager": project_manager,
        "locale": locale,
        "version": version,
        "revision": str(_first_value(metadata.get("revision"), version) or version),
        "version_history": version_history,
        "status": status,
        "created_at": created_at,
        "confidentiality": str(
            _first_value(
                metadata.get("confidentiality"), metadata.get("classification")
            )
            or ""
        ),
        "report_id": str(
            _first_value(
                metadata.get("reportId"),
                metadata.get("report_id"),
                version_data.get("documentId"),
                root.get("documentId"),
            )
            or ""
        ),
        "logo_reference": str(logo_reference or ""),
    }


def _snapshot_values(
    root: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[Any], list[Any]]:
    snapshot = root.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    version = root.get("version")
    if not isinstance(version, dict):
        version = snapshot.get("version")
    if not isinstance(version, dict):
        version = {
            key: root[key]
            for key in (
                "versionId",
                "id",
                "documentId",
                "versionNumber",
                "versionLabel",
                "status",
                "createdAt",
                "publishedAt",
            )
            if key in root
        }
    metadata = _first_value(
        root.get("metadata"),
        snapshot.get("metadata"),
        snapshot.get("metadataSnapshot"),
        snapshot if {"title", "locale"}.issubset(snapshot) else None,
        root if {"title", "locale"}.issubset(root) else None,
    )
    manifest = _first_value(root.get("manifest"), snapshot.get("manifest"))
    if not isinstance(metadata, dict):
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Metadados ausentes no snapshot"
        )
    if not isinstance(manifest, dict):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Manifesto ausente no snapshot"
        )
    if (
        manifest.get("complete") is False
        or snapshot.get("complete") is False
        or root.get("complete") is False
    ):
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Snapshot marcado como incompleto"
        )
    algorithm = str(manifest.get("algorithm") or "").lower()
    if algorithm and algorithm not in {"sha256", "sha-256"}:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "O manifesto deve usar SHA-256"
        )
    manifest_components = _first_value(
        manifest.get("components"), manifest.get("files"), manifest.get("entries")
    )
    content_components = _first_value(
        root.get("components"), snapshot.get("components")
    )
    if not isinstance(manifest_components, list):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Componentes ausentes no manifesto"
        )
    if content_components is None:
        content_components = []
    if not isinstance(content_components, list):
        raise SnapshotContractError(
            422, "INVALID_SNAPSHOT", "Lista de componentes inválida"
        )
    return version, metadata, manifest, manifest_components, content_components


async def fetch_version_snapshot(
    configurations_api_url: str,
    version_id: str,
    authorization: str | None = None,
) -> VersionSnapshot:
    resolved_version_id = _required_string(version_id, "versionId")
    headers = {"Authorization": authorization} if authorization else {}
    try:
        async with httpx.AsyncClient(
            base_url=configurations_api_url, timeout=10.0
        ) as client:
            response = await client.get(
                f"/versions/{quote(resolved_version_id, safe='')}/snapshot",
                headers=headers,
            )
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                if status_code == 404:
                    raise SnapshotContractError(
                        404, "VERSION_NOT_FOUND", "Versão não encontrada"
                    ) from exc
                if status_code in AUTH_ERROR_CODES:
                    raise SnapshotContractError(
                        status_code,
                        AUTH_ERROR_CODES[status_code],
                        "Acesso negado ao snapshot",
                    ) from exc
                raise _upstream_contract_error(
                    exc.response,
                    503,
                    "SNAPSHOT_UNAVAILABLE",
                    "Snapshot de versão indisponível",
                ) from exc
            try:
                root = SnapshotPayload.model_validate(response.json()).model_dump(
                    exclude_none=True
                )
            except (ValidationError, ValueError) as exc:
                raise SnapshotContractError(
                    502, "INVALID_SNAPSHOT", "Resposta de snapshot inválida"
                ) from exc

            version_data, raw_metadata, _, manifest_components, content_components = (
                _snapshot_values(root)
            )
            payload_version_id = _first_value(
                root.get("versionId"),
                root.get("id"),
                version_data.get("versionId"),
                version_data.get("id"),
            )
            if payload_version_id and str(payload_version_id) != resolved_version_id:
                raise SnapshotContractError(
                    422,
                    "INVALID_MANIFEST",
                    "O snapshot não corresponde ao versionId solicitado",
                )
            metadata = _normalize_metadata(root, version_data, raw_metadata)
            merged = _merge_components(manifest_components, content_components)

            components: list[SnapshotComponent] = []
            seen_paths: set[str] = set()
            for component in merged:
                path = _safe_component_path(_component_path(component))
                if path in seen_paths:
                    raise SnapshotContractError(
                        422, "INVALID_MANIFEST", "Caminho duplicado no manifesto"
                    )
                seen_paths.add(path)
                kind = _component_kind(component)
                if kind == "asset" and path == metadata["logo_reference"]:
                    kind = "logo"
                checksum = _component_checksum(component)
                content, content_type = await _component_content(
                    client, component, kind, authorization
                )
                if not hmac.compare_digest(
                    hashlib.sha256(content).hexdigest(), checksum
                ):
                    raise SnapshotContractError(
                        422,
                        "CHECKSUM_MISMATCH",
                        f"Checksum divergente para o componente {path}",
                    )
                declared_size = _first_value(
                    component.get("size"), component.get("sizeBytes")
                )
                if (
                    declared_size is not None
                    and str(declared_size).isdigit()
                    and int(declared_size) != len(content)
                ):
                    raise SnapshotContractError(
                        422,
                        "CHECKSUM_MISMATCH",
                        f"Tamanho divergente para o componente {path}",
                    )
                try:
                    ordinal = int(
                        _first_value(
                            component.get("ordinal"),
                            component.get("order"),
                            component.get("orderIndex"),
                            0,
                        )
                    )
                except (TypeError, ValueError) as exc:
                    raise SnapshotContractError(
                        422, "INVALID_MANIFEST", "Ordenação de componente inválida"
                    ) from exc
                components.append(
                    SnapshotComponent(
                        path=path,
                        kind=kind,
                        content=content,
                        checksum=checksum,
                        content_type=str(
                            component.get("mimeType")
                            or component.get("contentType")
                            or content_type
                        ),
                        ordinal=ordinal,
                    )
                )
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Configurations API indisponível"
        ) from exc

    reports = [component for component in components if component.kind == "report"]
    logos = [component for component in components if component.kind == "logo"]
    if len(reports) != 1:
        raise SnapshotContractError(
            422,
            "INCOMPLETE_VERSION",
            "O snapshot deve conter exatamente um report",
        )
    if len(logos) > 1:
        raise SnapshotContractError(
            422,
            "INVALID_MANIFEST",
            "O snapshot não pode conter mais de uma logomarca",
        )
    if metadata["logo_reference"] and not logos:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Logomarca declarada ausente no snapshot"
        )
    return VersionSnapshot(
        version_id=resolved_version_id,
        metadata=metadata,
        components=tuple(components),
    )


async def resolve_legacy_version_id(
    configurations_api_url: str,
    document_name: str,
    version_number: str,
    authorization: str | None = None,
) -> str:
    headers = {"Authorization": authorization} if authorization else {}
    try:
        async with httpx.AsyncClient(
            base_url=configurations_api_url, timeout=10.0
        ) as client:
            response = await client.get("/versions", headers=headers)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                if status_code in AUTH_ERROR_CODES:
                    raise SnapshotContractError(
                        status_code,
                        AUTH_ERROR_CODES[status_code],
                        "Acesso negado à API de versões",
                    ) from exc
                raise
            payload = response.json()
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Não foi possível resolver a versão legada"
        ) from exc
    except ValueError as exc:
        raise SnapshotContractError(
            502, "INVALID_SNAPSHOT", "Resposta inválida ao resolver versão legada"
        ) from exc
    if not isinstance(payload, list):
        raise SnapshotContractError(
            502, "INVALID_SNAPSHOT", "Resposta inválida ao resolver versão legada"
        )

    matches: set[str] = set()
    for version in payload:
        if not isinstance(version, dict):
            continue
        stored_name = version.get("documentName")
        if (
            not isinstance(stored_name, str)
            or (
                stored_name != document_name
                and not stored_name.startswith(f"{document_name}::")
            )
            or str(version.get("versionNumber")) != version_number
        ):
            continue
        identifier = _first_value(version.get("versionId"), version.get("id"))
        if identifier is not None:
            matches.add(str(identifier))
    if not matches:
        raise SnapshotContractError(
            404, "VERSION_NOT_FOUND", "Versão legada não encontrada"
        )
    if len(matches) > 1:
        raise SnapshotContractError(
            409,
            "AMBIGUOUS_VERSION",
            "A combinação legada resolve mais de uma versão",
        )
    return next(iter(matches))
