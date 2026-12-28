from typing import Literal

from pydantic import BaseModel, Field


class RenderRequest(BaseModel):
    markdown: str = Field(min_length=1, max_length=10_000_000)
    lang: Literal["pt-BR", "en-US", "es-ES", "it-IT"] | None = None
    report_id: str | None = Field(default=None, max_length=128)
    revision: str | None = Field(default=None, max_length=64)


class RenderResult(BaseModel):
    content: bytes
    filename: str
