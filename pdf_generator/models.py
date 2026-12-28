from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


DEFAULT_LOGO_PATH = Path("/app/assets/default-logo.svg")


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
    date: date
    author: str | None = None
    changes: str = Field(min_length=1)


class ReportMetadata(BaseModel):
    model_config = ConfigDict(validate_default=True)

    title: str | None = None
    subtitle: str | None = None
    document_id: str | None = None
    classification: str | None = None
    logo_path: Path = DEFAULT_LOGO_PATH
    authors: list[Author] = Field(default_factory=list)
    customers: list[Customer] = Field(default_factory=list)
    version_history: list[VersionHistory] = Field(default_factory=list)

    @field_validator("logo_path", mode="before")
    @classmethod
    def resolve_logo_path(cls, value: object) -> Path:
        if value is None:
            return DEFAULT_LOGO_PATH
        path = Path(str(value))
        return path if path.is_file() else DEFAULT_LOGO_PATH

