from base64 import b64encode
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from PIL import Image, UnidentifiedImageError
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class ReportModel(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


class Author(ReportModel):
    name: str = Field(min_length=1)
    role: str = Field(
        default="",
        validation_alias=AliasChoices("role", "position"),
    )
    email: str = ""
    organization: str = ""


class Customer(ReportModel):
    name: str = Field(
        default="",
        validation_alias=AliasChoices(
            "name",
            "displayName",
            "responsible",
            "responsibleName",
            "contact_name",
            "contactName",
        ),
    )
    company: str = Field(
        default="",
        validation_alias=AliasChoices("company", "organization"),
    )
    contact_email: str = Field(
        default="",
        validation_alias=AliasChoices("contact_email", "contactEmail", "email"),
    )
    contract_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "contract_id",
            "contractId",
            "customer_id",
            "customerId",
            "client_id",
            "clientId",
            "project_id",
            "projectId",
            "id",
        ),
    )


class CustomerStakeholder(ReportModel):
    name: str = Field(min_length=1)
    department: str = ""
    role: str = Field(
        default="",
        validation_alias=AliasChoices("role", "position"),
    )
    email: str = ""
    organization: str = Field(
        default="",
        validation_alias=AliasChoices("organization", "department"),
    )


class Revision(ReportModel):
    version: str = Field(
        min_length=1,
        validation_alias=AliasChoices("version", "versionNumber"),
    )
    date: str = Field(
        default="",
        validation_alias=AliasChoices("date", "createdAt", "created_at"),
    )
    author: str = ""
    description: str = ""


class ReportSection(ReportModel):
    id: str = ""
    title: str
    level: int = Field(default=1, ge=1, le=6)
    content_html: str = Field(
        default="",
        validation_alias=AliasChoices("content_html", "content", "html"),
    )
    is_appendix: bool = False
    is_landscape: bool = False


def _logo_media_type(content: bytes) -> str:
    if not content:
        raise ValueError("O conteúdo da logomarca está vazio")

    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        media_type = "image/png"
    elif content.startswith(b"\xff\xd8\xff"):
        media_type = "image/jpeg"
    elif b"<svg" in content[:4096].lower():
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise ValueError("A logomarca SVG é inválida") from exc
        if root.tag.rsplit("}", 1)[-1].lower() != "svg":
            raise ValueError("A logomarca SVG é inválida")
        return "image/svg+xml"
    else:
        raise ValueError("Formato de logomarca inválido; use PNG, JPG ou SVG")

    try:
        with Image.open(BytesIO(content)) as image:
            if image.format not in {"PNG", "JPEG"}:
                raise ValueError("Formato de logomarca inválido; use PNG, JPG ou SVG")
            image.verify()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"A logomarca {media_type} é inválida") from exc
    return media_type


class ReportMetadata(ReportModel):
    title: str = Field(min_length=1)
    subtitle: str = Field(min_length=1)
    logo_path: Path | None = None
    logo_bytes: bytes | None = None
    authors: list[Author] = Field(default_factory=list)
    customer: Customer = Field(default_factory=Customer)
    customer_list: list[CustomerStakeholder] = Field(
        default_factory=list,
        validation_alias=AliasChoices("customer_list", "customers"),
    )
    version_history: list[Revision] = Field(
        default_factory=list,
        validation_alias=AliasChoices("version_history", "versions"),
    )
    sections: list[ReportSection] = Field(default_factory=list)
    locale: str = Field(
        default="en-US",
        validation_alias=AliasChoices("locale", "language", "babel_lang"),
    )
    status: str = ""
    confidentiality: str = ""
    document_date: str = ""
    project: str = ""
    project_manager: str = ""
    report_id: str = Field(default="", validation_alias=AliasChoices("report_id", "reportId"))
    revision: str = ""

    @field_validator("locale")
    @classmethod
    def validate_locale(cls, value: str) -> str:
        if value not in {"pt-BR", "en-US", "es-ES", "it-IT"}:
            raise ValueError(f"Locale não suportado: {value}")
        return value

    @field_validator("logo_bytes", mode="before")
    @classmethod
    def normalize_logo_bytes(cls, value: Any) -> Any:
        if value is None or isinstance(value, bytes):
            return value
        if isinstance(value, (bytearray, memoryview)):
            return bytes(value)
        raise ValueError("logo_bytes deve conter dados binários")

    @field_validator("logo_path")
    @classmethod
    def validate_logo_path(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        path = value.expanduser()
        if not path.is_file():
            raise ValueError(f"Logomarca não encontrada: {path}")
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".svg"}:
            raise ValueError("Formato de logomarca inválido; use PNG, JPG ou SVG")
        _logo_media_type(path.read_bytes())
        return path.resolve()

    @field_validator("logo_bytes")
    @classmethod
    def validate_logo_bytes(cls, value: bytes | None) -> bytes | None:
        if value is not None:
            _logo_media_type(value)
        return value

    @model_validator(mode="after")
    def validate_single_logo_source(self) -> "ReportMetadata":
        if self.logo_path is not None and self.logo_bytes is not None:
            raise ValueError("Informe apenas logo_path ou logo_bytes")
        return self

    def logo_data_uri(self) -> str | None:
        if self.logo_path is not None:
            content = self.logo_path.read_bytes()
        elif self.logo_bytes is not None:
            content = self.logo_bytes
        else:
            return None
        media_type = _logo_media_type(content)
        return f"data:{media_type};base64,{b64encode(content).decode('ascii')}"
