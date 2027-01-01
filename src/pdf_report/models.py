from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class RenderRequest(BaseModel):
    markdown: str = Field(min_length=1, max_length=10_000_000)
    lang: Literal["pt-BR", "en-US", "es-ES", "it-IT"] | None = None
    report_id: str | None = Field(default=None, max_length=128)
    revision: str | None = Field(default=None, max_length=64)
    include_appendix: bool = True
    logo_path: Path | None = None
    logo_bytes: bytes | None = Field(default=None, max_length=2_000_000)
    logo_base64: str | None = Field(default=None, max_length=2_666_667)

    @model_validator(mode="after")
    def validate_logo_source(self) -> "RenderRequest":
        supplied = sum(
            value is not None
            for value in (self.logo_path, self.logo_bytes, self.logo_base64)
        )
        if supplied > 1:
            raise ValueError(
                "Specify only one of logo_path, logo_bytes and logo_base64"
            )
        return self


class RenderResult(BaseModel):
    content: bytes
    filename: str
