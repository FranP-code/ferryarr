"""ORM models.

The schema covers the whole spec so later milestones extend it instead of rewriting it:

- ``packages`` carries the optional *arr target (M3), the post-processing state (M2: extraction) and the
  import state (M3) next to the download status.
- ``links`` are the pasted URLs; resolving one gives one or many ``files`` (folder links, M2).
- ``files`` carry the host plugin name, its opaque handle, the per-file download state, and import fields
  (M3).
- ``settings`` stores UI-editable settings as JSON.
- ``events`` is the history / event log.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite drops tz info; store naive UTC and hand back aware datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


class FileState(enum.StrEnum):
    queued = "queued"
    resolving = "resolving"
    downloading = "downloading"
    paused = "paused"
    waiting = "waiting"  # retry_after set: backoff, quota or temporary host error
    done = "done"
    failed = "failed"
    offline = "offline"


ACTIVE_FILE_STATES = frozenset({FileState.resolving, FileState.downloading})
TERMINAL_FILE_STATES = frozenset({FileState.done, FileState.failed, FileState.offline})


class PackageStatus(enum.StrEnum):
    """Aggregate download status, derived from the selected files."""

    queued = "queued"
    resolving = "resolving"
    downloading = "downloading"
    paused = "paused"
    waiting = "waiting"
    done = "done"  # every selected file downloaded
    failed = "failed"  # nothing left to do, at least one file failed/offline


class PostState(enum.StrEnum):
    """Post-processing (archive extraction, M2)."""

    none = "none"
    pending = "pending"
    extracting = "extracting"
    extracted = "extracted"
    wrong_password = "wrong_password"  # noqa: S105 - a state name
    corrupt = "corrupt"
    failed = "failed"
    skipped = "skipped"


class ImportState(enum.StrEnum):
    """*arr import (M3)."""

    none = "none"
    pending = "pending"
    needs_review = "needs_review"
    importing = "importing"
    imported = "imported"
    partial = "partial"
    failed = "failed"


class LinkState(enum.StrEnum):
    pending = "pending"
    resolving = "resolving"
    resolved = "resolved"
    offline = "offline"
    failed = "failed"


def _enum(e: type[enum.Enum], name: str) -> Enum:
    return Enum(e, name=name, native_enum=False, length=32, values_callable=lambda x: [m.value for m in x])


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON, datetime: UTCDateTime}


class Package(Base):
    __tablename__ = "packages"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(120))
    priority: Mapped[int] = mapped_column(Integer, default=0, index=True)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[PackageStatus] = mapped_column(
        _enum(PackageStatus, "package_status"), default=PackageStatus.queued
    )
    error: Mapped[str | None] = mapped_column(Text, default=None)
    # Options: language, archive passwords, auto-import, delete archives, ... (JSON so M2-M5 can add keys).
    options: Mapped[dict[str, Any]] = mapped_column(default=dict)

    # Optional *arr target (M3). target_meta holds e.g. Sonarr episode mapping or Lidarr release ids.
    target_app: Mapped[str | None] = mapped_column(String(16), default=None)
    target_id: Mapped[int | None] = mapped_column(Integer, default=None)
    target_title: Mapped[str | None] = mapped_column(String(512), default=None)
    target_meta: Mapped[dict[str, Any]] = mapped_column(default=dict)

    post_state: Mapped[PostState] = mapped_column(_enum(PostState, "post_state"), default=PostState.none)
    post_detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    import_state: Mapped[ImportState] = mapped_column(
        _enum(ImportState, "import_state"), default=ImportState.none
    )
    import_detail: Mapped[dict[str, Any]] = mapped_column(default=dict)

    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)

    links: Mapped[list[Link]] = relationship(
        back_populates="package", cascade="all, delete-orphan", order_by="Link.position"
    )
    files: Mapped[list[File]] = relationship(
        back_populates="package", cascade="all, delete-orphan", order_by="File.position"
    )

    @property
    def dir_name(self) -> str:
        return f"{self.id}-{self.slug}"


class Link(Base):
    __tablename__ = "links"

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("packages.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    plugin: Mapped[str | None] = mapped_column(String(64), default=None)
    state: Mapped[LinkState] = mapped_column(_enum(LinkState, "link_state"), default=LinkState.pending)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Files the user unticked in the link grabber: keys of RemoteFile.key, skipped when this link resolves.
    excluded: Mapped[list[Any]] = mapped_column(default=list)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)

    package: Mapped[Package] = relationship(back_populates="links")
    files: Mapped[list[File]] = relationship(back_populates="link")


class File(Base):
    __tablename__ = "files"
    __table_args__ = (Index("ix_files_state", "state"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("packages.id", ondelete="CASCADE"), index=True)
    link_id: Mapped[int | None] = mapped_column(ForeignKey("links.id", ondelete="SET NULL"), default=None)
    position: Mapped[int] = mapped_column(Integer, default=0)

    name: Mapped[str] = mapped_column(String(512))
    rel_path: Mapped[str] = mapped_column(String(1024), default="")  # subfolder inside the package dir
    url: Mapped[str] = mapped_column(Text)
    plugin: Mapped[str] = mapped_column(String(64))
    host_key: Mapped[str] = mapped_column(String(255), default="")  # per-host concurrency bucket
    handle: Mapped[dict[str, Any]] = mapped_column(default=dict)  # opaque, owned by the plugin
    supports_range: Mapped[bool] = mapped_column(Boolean, default=False)
    hash_type: Mapped[str | None] = mapped_column(String(16), default=None)
    hash_value: Mapped[str | None] = mapped_column(String(128), default=None)

    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    kind: Mapped[str] = mapped_column(String(16), default="download")  # M2 may add "archive" roles
    size: Mapped[int | None] = mapped_column(BigInteger, default=None)
    bytes_done: Mapped[int] = mapped_column(BigInteger, default=0)
    state: Mapped[FileState] = mapped_column(_enum(FileState, "file_state"), default=FileState.queued)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_after: Mapped[datetime | None] = mapped_column(default=None)
    wait_reason: Mapped[str | None] = mapped_column(String(32), default=None)  # backoff | quota | unavailable
    # When the file started waiting on a host quota (kept across quota retries; cleared once bytes flow or the
    # file ends). Notifications use it for "waiting on quota for more than an hour" (M5).
    quota_since: Mapped[datetime | None] = mapped_column(default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    range_restarts: Mapped[int] = mapped_column(Integer, default=0)

    # *arr import (M3): per-file match and result.
    import_state: Mapped[ImportState] = mapped_column(
        _enum(ImportState, "import_state"), default=ImportState.none
    )
    import_detail: Mapped[dict[str, Any]] = mapped_column(default=dict)

    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)

    package: Mapped[Package] = relationship(back_populates="files")
    link: Mapped[Link | None] = relationship(back_populates="files")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Event(Base):
    """History / event log (state changes, errors, imports). Progress ticks are not stored."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(10), default="info")
    kind: Mapped[str] = mapped_column(String(64))
    package_id: Mapped[int | None] = mapped_column(Integer, index=True, default=None)
    file_id: Mapped[int | None] = mapped_column(Integer, default=None)
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
