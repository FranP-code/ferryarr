"""Effective settings: env (locked) > DB (UI) > default."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ferryarr.config import SECRET_UI_SETTINGS, UI_SETTINGS, Settings
from ferryarr.db.models import Setting

# Internal runtime state, also kept in the settings table.
QUEUE_PAUSED_KEY = "_queue_paused"


class SettingsStore:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self.settings = settings
        self.sessions = sessions
        self.locked: frozenset[str] = frozenset(k for k in UI_SETTINGS if k in settings.model_fields_set)
        self._values: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        values = {k: getattr(self.settings, k) for k in UI_SETTINGS}
        with self.sessions() as s:
            for row in s.scalars(select(Setting).where(Setting.key.in_(UI_SETTINGS))):
                if row.key not in self.locked:
                    values[row.key] = row.value
        self._values = values

    def get(self, key: str) -> Any:
        return self._values[key]

    def as_dict(self, *, redact: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in UI_SETTINGS:
            v = self._values[k]
            if redact and k in SECRET_UI_SETTINGS:
                v = {"count": len(v)}
            out[k] = {"value": v, "locked": k in self.locked}
        return out

    def validate(self, patch: dict[str, Any]) -> dict[str, Any]:
        unknown = set(patch) - set(UI_SETTINGS)
        if unknown:
            raise ValueError(f"unknown settings: {', '.join(sorted(unknown))}")
        locked = set(patch) & self.locked
        if locked:
            raise PermissionError(f"set by environment (locked): {', '.join(sorted(locked))}")
        fields = Settings.model_fields
        clean: dict[str, Any] = {}
        for k, v in patch.items():
            f = fields[k]
            # Annotated[type, FieldInfo] keeps the field's constraints (ge/le/gt).
            adapter: TypeAdapter[Any] = TypeAdapter(Annotated[f.annotation, f])  # pyright: ignore[reportArgumentType,reportInvalidTypeForm]
            clean[k] = adapter.validate_python(v)
        return clean

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        clean = self.validate(patch)
        with self.sessions.begin() as s:
            for k, v in clean.items():
                row = s.get(Setting, k)
                if row is None:
                    s.add(Setting(key=k, value=v))
                else:
                    row.value = v
        self.reload()
        return clean

    # --- internal state -----------------------------------------------------------------------------
    def get_state(self, key: str, default: Any = None) -> Any:
        with self.sessions() as s:
            row = s.get(Setting, key)
            return row.value if row else default

    def set_state(self, key: str, value: Any) -> None:
        with self.sessions.begin() as s:
            row = s.get(Setting, key)
            if row is None:
                s.add(Setting(key=key, value=value))
            else:
                row.value = value
