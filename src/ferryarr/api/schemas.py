from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TargetRef(BaseModel):
    app: Literal["radarr", "sonarr", "lidarr"]
    id: int = Field(ge=1)


class PackageCreate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    text: str | None = Field(default=None, description="Free text; every URL in it becomes a link")
    links: list[str] = Field(default_factory=list)
    excluded: dict[str, list[str]] = Field(
        default_factory=dict, description="Per link URL, keys of resolved files the user unticked"
    )
    start: bool = True
    options: dict[str, Any] = Field(default_factory=dict)
    target: TargetRef | None = Field(
        default=None, description="Radarr movie, Sonarr series or Lidarr album to import into"
    )


class ResolveRequest(BaseModel):
    text: str = Field(max_length=1_000_000)


class ReorderRequest(BaseModel):
    ids: list[int]


class FileSelect(BaseModel):
    selected: bool


class ExtractRequest(BaseModel):
    passwords: list[str] = Field(default_factory=list, description="Extra passwords for this package")


class HostPatch(BaseModel):
    enabled: bool | None = None
    concurrency: int | None = Field(default=None, ge=1, le=50)
    credentials: dict[str, str | None] | None = Field(
        default=None, description="Account fields to store (write-only); null clears them"
    )


class TargetAssign(BaseModel):
    """``{"app", "id"}`` sets or changes the target; ``{"app": null}`` clears it."""

    app: Literal["radarr", "sonarr", "lidarr"] | None = None
    id: int | None = Field(default=None, ge=1)


class TargetAdd(BaseModel):
    tmdb_id: int | None = Field(default=None, ge=1, description="Radarr: the movie's TMDB id")
    tvdb_id: int | None = Field(default=None, ge=1, description="Sonarr: the series' TVDB id")
    mb_album_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F-]{36}$",
        description="Lidarr: the album's MusicBrainz release-group id (its artist is added too when new)",
    )
    root_folder: str | None = Field(default=None, description="Default: the setting, or the only root folder")
    quality_profile: str | int | None = Field(default=None, description="Profile id or name")
    metadata_profile: str | int | None = Field(
        default=None, description="Lidarr, new artist only: metadata profile id or name (default: the first)"
    )


class ReviewFilePatch(BaseModel):
    path: str
    excluded: bool | None = None
    episode_ids: list[int] | None = Field(default=None, description="Sonarr episode ids for this file")
    track_ids: list[int] | None = Field(default=None, description="Lidarr track ids for this file")
    language: str | None = Field(default=None, description="Language name, e.g. Spanish (Latino)")
    quality: str | None = Field(default=None, description="Quality name, e.g. WEBDL-1080p")


class ReviewPatch(BaseModel):
    files: list[ReviewFilePatch] = Field(default_factory=list)
    replace_existing: bool | None = Field(
        default=None, description="Radarr/Lidarr: confirm replacing the movie's or tracks' existing files"
    )


class ImportRequest(BaseModel):
    replace_existing: bool | None = None


class ArrTestRequest(BaseModel):
    """URL and key to try; an omitted or empty field falls back to the stored one."""

    url: str | None = None
    api_key: str | None = None
