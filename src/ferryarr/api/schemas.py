from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PackageCreate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    text: str | None = Field(default=None, description="Free text; every URL in it becomes a link")
    links: list[str] = Field(default_factory=list)
    excluded: dict[str, list[str]] = Field(
        default_factory=dict, description="Per link URL, keys of resolved files the user unticked"
    )
    start: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class ResolveRequest(BaseModel):
    text: str = Field(max_length=1_000_000)


class ReorderRequest(BaseModel):
    ids: list[int]


class FileSelect(BaseModel):
    selected: bool
