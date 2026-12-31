import base64
from dataclasses import dataclass
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

import httpx


SUPPORTED_LANGUAGES = {"pt-BR", "en-US", "es-ES", "it-IT"}


class SnapshotContractError(Exception):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SnapshotComponent:
    path: str
    kind: str
    content: bytes
    ordinal: int


@dataclass(frozen=True)
class VersionSnapshot:
    version_id: str
    metadata: dict[str, Any]
    components: tuple[SnapshotComponent, ...]


def _first(*values: Any) -> Any:
    return next((value for value in values if value not in (None, "")), None)


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _component_path(component: dict[str, Any]) -> str:
    value = _first(
        component.get("path"),
        component.get("logicalPath"),
        component.get("relativePath"),
        component.get("name"),
    )
    if not isinstance(value, str) or not value.strip():
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Caminho de componente ausente"
        )
    path = Path(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Caminho de componente inválido"
        )
    return path.as_posix()


def _component_kind(component: dict[str, Any]) -> str:
    raw = _first(
        component.get("kind"),
        component.get("type"),
        component.get("role"),
        component.get("componentType"),
    )
    kind = str(raw or "asset").lower().replace("-", "_")
    aliases = {
        "main_report": "report",
        "markdown_report": "report",
        "appendice": "appendix",
        "appendices": "appendix",
        "image": "asset",
        "company_logo": "logo",
        "customer_logo": "logo",
    }
    return aliases.get(kind, kind)


def _inline_content(component: dict[str, Any]) -> bytes | None:
    encoding = str(
        _first(component.get("contentEncoding"), component.get("encoding")) or ""
    ).lower()
    value = _first(
        component.get("content"),
        component.get("markdownContent"),
        component.get("contentText"),
        component.get("text"),
    )
    if value is not None and encoding != "base64" and not (
        isinstance(value, str) and value.startswith("data:")
    ):
        if isinstance(value, str):
            return value.encode("utf-8")
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)

    encoded = _first(
        value if encoding == "base64" or str(value).startswith("data:") else None,
        component.get("contentBase64"),
        component.get("binaryBase64"),
        component.get("base64"),
        component.get("dataBase64"),
        component.get("data"),
    )
    if encoded is None:
        return None
    if not isinstance(encoded, str):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Conteúdo de componente inválido"
        )
    if encoded.startswith("data:"):
        if "," not in encoded:
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Data URI de componente inválida"
            )
        encoded = encoded.split(",", 1)[1]
    try:
        return base64.b64decode("".join(encoded.split()), validate=True)
    except ValueError as exc:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Conteúdo Base64 inválido"
        ) from exc


def _same_origin(url: httpx.URL, base_url: httpx.URL) -> bool:
    return (url.scheme, url.host, url.port) == (
        base_url.scheme,
        base_url.host,
        base_url.port,
    )


async def _component_content(
    client: httpx.AsyncClient,
    component: dict[str, Any],
    authorization: str | None,
) -> bytes:
    content = _inline_content(component)
    if content is not None:
        return content

    location = _first(
        component.get("contentUrl"),
        component.get("downloadUrl"),
        component.get("downloadPath"),
        component.get("contentPath"),
        component.get("url"),
        component.get("href"),
    )
    if not isinstance(location, str) or not location:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Conteúdo de componente ausente"
        )
    request_url = httpx.URL(location)
    headers: dict[str, str] = {}
    if authorization and (
        not request_url.is_absolute_url or _same_origin(request_url, client.base_url)
    ):
        headers["Authorization"] = authorization
    try:
        response = await client.get(location, headers=headers)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in {401, 403}:
            raise SnapshotContractError(
                status, "UNAUTHORIZED", "Acesso negado ao snapshot"
            ) from exc
        if status == 404:
            raise SnapshotContractError(
                422, "INCOMPLETE_VERSION", "Componente ausente no snapshot"
            ) from exc
        raise SnapshotContractError(
            503, "CONTENT_STORE_UNAVAILABLE", "Armazenamento indisponível"
        ) from exc
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "CONTENT_STORE_UNAVAILABLE", "Armazenamento indisponível"
        ) from exc
    return response.content


def _checksum(component: dict[str, Any]) -> str:
    value = _first(
        component.get("sha256"),
        component.get("sha256Checksum"),
        component.get("checksumSha256"),
        component.get("checksum"),
        component.get("digest"),
    )
    if isinstance(value, dict):
        value = _first(value.get("value"), value.get("sha256"))
    if not isinstance(value, str):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Checksum SHA-256 ausente"
        )
    value = value.strip().lower()
    if value.startswith("sha256:"):
        value = value.split(":", 1)[1]
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Checksum SHA-256 inválido"
        )
    return value


def _snapshot_values(
    root: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    snapshot = _mapping(root.get("snapshot"))
    metadata = _mapping(
        _first(
            root.get("metadata"),
            snapshot.get("metadata"),
            snapshot.get("metadataSnapshot"),
        )
    )
    version = _mapping(_first(root.get("version"), snapshot.get("version")))
    if not version:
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
            )
            if key in root
        }
    manifest = _mapping(_first(root.get("manifest"), snapshot.get("manifest")))
    manifest_components = _first(
        manifest.get("components"), manifest.get("files"), manifest.get("entries")
    )
    content_components = _first(root.get("components"), snapshot.get("components"))
    if not metadata:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Metadados ausentes no snapshot"
        )
    if not isinstance(manifest_components, list):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Componentes ausentes no manifesto"
        )
    if content_components is None:
        content_components = []
    if not isinstance(content_components, list):
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Lista de conteúdos inválida"
        )

    supplemental: dict[str, dict[str, Any]] = {}
    for item in content_components:
        if isinstance(item, dict):
            supplemental[_component_path(item)] = item
    components: list[dict[str, Any]] = []
    for item in manifest_components:
        if not isinstance(item, dict):
            raise SnapshotContractError(
                422, "INVALID_MANIFEST", "Componente inválido no manifesto"
            )
        path = _component_path(item)
        components.append({**item, **supplemental.get(path, {})})

    metadata = {**metadata, **version}
    metadata["locale"] = _first(
        metadata.get("locale"),
        metadata.get("language"),
        metadata.get("lang"),
        metadata.get("babelLang"),
        "en-US",
    )
    metadata["report_id"] = _first(
        metadata.get("reportId"),
        metadata.get("report_id"),
        version.get("documentId"),
        root.get("documentId"),
    )
    metadata["revision"] = _first(
        metadata.get("revision"),
        version.get("versionNumber"),
        version.get("versionLabel"),
    )
    if metadata["locale"] not in SUPPORTED_LANGUAGES:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", f"Idioma não suportado: {metadata['locale']}"
        )
    return metadata, version, components


async def fetch_version_snapshot(
    configurations_api_url: str,
    version_id: str,
    authorization: str | None = None,
    *,
    document_id: str | None = None,
) -> VersionSnapshot:
    normalized_version_id = version_id.strip()
    if not normalized_version_id:
        raise SnapshotContractError(400, "INVALID_VERSION_ID", "versionId inválido")
    normalized_document_id = document_id.strip() if document_id is not None else None
    if normalized_document_id == "":
        raise SnapshotContractError(400, "INVALID_DOCUMENT_ID", "documentId inválido")
    headers = {"Authorization": authorization} if authorization else {}
    try:
        async with httpx.AsyncClient(
            base_url=configurations_api_url.rstrip("/"), timeout=10.0
        ) as client:
            version_path = (
                f"/documents/{quote(normalized_document_id, safe='')}"
                f"/versions/{quote(normalized_version_id, safe='')}"
                if normalized_document_id is not None
                else f"/versions/{quote(normalized_version_id, safe='')}/snapshot"
            )
            response = await client.get(version_path, headers=headers)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise SnapshotContractError(
                    502, "INVALID_SNAPSHOT", "Resposta de snapshot inválida"
                )
            if normalized_document_id is not None:
                manifest_response = await client.get(
                    f"{version_path}/manifest", headers=headers
                )
                manifest_response.raise_for_status()
                manifest = manifest_response.json()
                if not isinstance(manifest, dict):
                    raise SnapshotContractError(
                        502, "INVALID_SNAPSHOT", "Resposta de manifesto inválida"
                    )
                if (
                    payload.get("id") != normalized_version_id
                    or payload.get("documentId") != normalized_document_id
                    or manifest.get("versionId") != normalized_version_id
                    or manifest.get("documentId") != normalized_document_id
                ):
                    raise SnapshotContractError(
                        422, "INVALID_MANIFEST", "Snapshot não corresponde à versão"
                    )
                payload = {**payload, "manifest": manifest}
            metadata, version, raw_components = _snapshot_values(payload)
            if normalized_document_id is not None:
                archive_response = await client.get(
                    f"{version_path}/archive",
                    headers={
                        **headers,
                        "Accept": "application/octet-stream, application/zip",
                    },
                )
                archive_response.raise_for_status()
                with ZipFile(BytesIO(archive_response.content)) as archive:
                    for component in raw_components:
                        path = _component_path(component)
                        try:
                            component["content"] = archive.read(path)
                        except KeyError as exc:
                            raise SnapshotContractError(
                                422, "INCOMPLETE_VERSION", f"Componente ausente: {path}"
                            ) from exc
            components: list[SnapshotComponent] = []
            seen_paths: set[str] = set()
            for raw_component in raw_components:
                path = _component_path(raw_component)
                if path in seen_paths:
                    raise SnapshotContractError(
                        422, "INVALID_MANIFEST", "Caminho duplicado no manifesto"
                    )
                seen_paths.add(path)
                content = await _component_content(
                    client, raw_component, authorization
                )
                expected_checksum = _checksum(raw_component)
                if not hmac.compare_digest(
                    hashlib.sha256(content).hexdigest(), expected_checksum
                ):
                    raise SnapshotContractError(
                        422,
                        "CHECKSUM_MISMATCH",
                        f"Checksum divergente: {path}",
                    )
                declared_size = _first(
                    raw_component.get("size"), raw_component.get("sizeBytes")
                )
                if (
                    declared_size is not None
                    and (
                        not str(declared_size).isdigit()
                        or int(declared_size) != len(content)
                    )
                ):
                    raise SnapshotContractError(
                        422,
                        "CHECKSUM_MISMATCH",
                        f"Tamanho divergente: {path}",
                    )
                try:
                    ordinal = int(
                        _first(
                            raw_component.get("ordinal"),
                            raw_component.get("order"),
                            raw_component.get("sequence"),
                            0,
                        )
                    )
                except (TypeError, ValueError) as exc:
                    raise SnapshotContractError(
                        422, "INVALID_MANIFEST", "Ordem de componente inválida"
                    ) from exc
                components.append(
                    SnapshotComponent(
                        path=path,
                        kind=_component_kind(raw_component),
                        content=content,
                        ordinal=ordinal,
                    )
                )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 404:
            raise SnapshotContractError(
                404, "VERSION_NOT_FOUND", "Versão não encontrada"
            ) from exc
        if status in {401, 403}:
            raise SnapshotContractError(
                status, "UNAUTHORIZED", "Acesso negado ao snapshot"
            ) from exc
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Snapshot de versão indisponível"
        ) from exc
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Snapshot de versão indisponível"
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, BadZipFile) as exc:
        raise SnapshotContractError(
            502, "INVALID_SNAPSHOT", "Resposta de snapshot inválida"
        ) from exc

    payload_version_id = _first(
        payload.get("versionId"),
        payload.get("id"),
        version.get("id"),
        version.get("versionId"),
    )
    if payload_version_id and str(payload_version_id) != normalized_version_id:
        raise SnapshotContractError(
            422, "INVALID_MANIFEST", "Snapshot não corresponde ao versionId"
        )
    reports = [item for item in components if item.kind == "report"]
    if len(reports) != 1:
        raise SnapshotContractError(
            422, "INCOMPLETE_VERSION", "Snapshot requer exatamente um relatório"
        )
    return VersionSnapshot(
        version_id=normalized_version_id,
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
            base_url=configurations_api_url.rstrip("/"), timeout=10.0
        ) as client:
            response = await client.get("/versions", headers=headers)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in {401, 403}:
            raise SnapshotContractError(
                status, "UNAUTHORIZED", "Acesso negado à API de versões"
            ) from exc
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Não foi possível resolver a versão"
        ) from exc
    except httpx.HTTPError as exc:
        raise SnapshotContractError(
            503, "SNAPSHOT_UNAVAILABLE", "Não foi possível resolver a versão"
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise SnapshotContractError(
            502, "INVALID_SNAPSHOT", "Resposta inválida da API de versões"
        ) from exc

    if not isinstance(payload, list):
        raise SnapshotContractError(
            502, "INVALID_SNAPSHOT", "Resposta inválida da API de versões"
        )
    matches: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        stored_name = item.get("documentName")
        if (
            not isinstance(stored_name, str)
            or (
                stored_name != document_name
                and not stored_name.startswith(f"{document_name}::")
            )
            or str(item.get("versionNumber")) != version_number
        ):
            continue
        identifier = _first(item.get("versionId"), item.get("id"))
        if identifier is not None:
            matches.add(str(identifier))
    if not matches:
        raise SnapshotContractError(
            404, "VERSION_NOT_FOUND", "Versão legada não encontrada"
        )
    if len(matches) > 1:
        raise SnapshotContractError(
            409, "AMBIGUOUS_VERSION", "A combinação legada resolve mais de uma versão"
        )
    return next(iter(matches))
