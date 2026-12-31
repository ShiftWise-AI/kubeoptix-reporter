from datetime import date
from pathlib import Path

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


DEFAULT_LOGO_PATH = Path("/app/assets/default-logo.png")


class Author(BaseModel):
    name: str = Field(min_length=1)
    role: str | None = None
    organization: str | None = None
    email: str | None = None


class Customer(BaseModel):
    company: str = Field(min_length=1)
    contact_name: str | None = None
    role: str | None = None
    environment: str | None = None
    email: str | None = None


class VersionHistory(BaseModel):
    version: str = Field(min_length=1)
    date: date | str
    author: str | None = None
    changes: str = Field(min_length=1)


class ReportMetadata(BaseModel):
    model_config = ConfigDict(validate_default=True)

    title: str | None = None
    subtitle: str | None = None
    lang: str | None = None
    report_id: str | None = Field(
        default=None, validation_alias=AliasChoices("report_id", "reportId")
    )
    revision: str | None = None
    namespace: str | None = None
    generated_at: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "generated_at", "generatedAt", "generation_date", "generationDate"
        ),
    )
    engine: str | None = None
    producer: str | None = None
    engine_version: str | None = Field(
        default=None, validation_alias=AliasChoices("engine_version", "engineVersion")
    )
    snapshot_hash: str | None = Field(
        default=None, validation_alias=AliasChoices("snapshot_hash", "snapshotHash")
    )
    document_id: str | None = Field(
        default=None, validation_alias=AliasChoices("document_id", "documentId")
    )
    classification: str | None = None
    project_manager: str | None = None
    description: str | None = None
    openshift_version: str | None = None
    customer_name: str | None = None
    # Disables inferred placeholders when documents.json is authoritative.
    from_configuration: bool = False
    logo_path: Path = Field(
        default=DEFAULT_LOGO_PATH,
        validation_alias=AliasChoices("logo_path", "logoPath"),
    )
    authors: list[Author] = Field(default_factory=list)
    customers: list[Customer] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "customers", "customer_list", "customerList", "customer list"
        ),
    )
    version_history: list[VersionHistory] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "version_history", "versionHistory", "version history", "history"
        ),
    )

    @field_validator("logo_path", mode="before")
    @classmethod
    def resolve_logo_path(cls, value: object) -> Path:
        if value is None:
            return DEFAULT_LOGO_PATH
        path = Path(str(value))
        return path if path.is_file() else DEFAULT_LOGO_PATH

