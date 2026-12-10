"""Effective settings: env (locked) > DB (UI) > default."""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from pydantic import SecretStr, TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ferryarr.config import (
    ARR_APPS,
    ARR_KEY_SETTINGS,
    ARR_URL_SETTINGS,
    SECRET_UI_SETTINGS,
    UI_SETTINGS,
    Settings,
)
from ferryarr.db.models import Setting

# Internal runtime state, also kept in the settings table.
QUEUE_PAUSED_KEY = "_queue_paused"
# Per-host config: {plugin: {"enabled": bool, "concurrency": int | None, "credentials": {field: value}}}.
HOSTS_KEY = "_hosts"
# The API key (when FERRYARR_API_KEY is unset) and the secret that signs session cookies.
API_KEY_KEY = "_api_key"
SESSION_SECRET_KEY = "_session_secret"  # noqa: S105 - a settings row name


class SettingsStore:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]) -> None:
        self.settings = settings
        self.sessions = sessions
        self.locked: frozenset[str] = frozenset(k for k in UI_SETTINGS if k in settings.model_fields_set)
        self._values: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        # *arr API keys are kept as plain strings here (SecretStr isn't JSON-serializable); the API never
        # returns them (see ``as_dict``).
        values = {k: _unwrap(getattr(self.settings, k)) for k in UI_SETTINGS}
        with self.sessions() as s:
            for row in s.scalars(select(Setting).where(Setting.key.in_(UI_SETTINGS))):
                if row.key not in self.locked:
                    values[row.key] = row.value
        self._values = values
        self._hosts: dict[str, Any] = dict(self.get_state(HOSTS_KEY, {}) or {})
        self._effective = self.settings.model_copy(
            update={
                **{k: str(values[k] or "") for k in ARR_URL_SETTINGS},
                **{k: SecretStr(values[k]) if values[k] else None for k in ARR_KEY_SETTINGS},
            }
        )

    def get(self, key: str) -> Any:
        return self._values[key]

    def effective_settings(self) -> Settings:
        """The env settings with the *arr URLs and API keys as currently effective (env > DB > default)."""
        return self._effective

    def as_dict(self, *, redact: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in UI_SETTINGS:
            v = self._values[k]
            if k in ARR_KEY_SETTINGS:
                v = {"set": bool(v)}  # write-only, even with redact=False
            elif redact and k in SECRET_UI_SETTINGS:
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
            if k in ARR_KEY_SETTINGS or k in ARR_URL_SETTINGS:
                if v is not None and not isinstance(v, str):
                    raise ValueError(f"{k} must be a string or null")
                v = (v or "").strip()
                clean[k] = (v or None) if k in ARR_KEY_SETTINGS else v
                continue
            f = fields[k]
            # Annotated[type, FieldInfo] keeps the field's constraints (ge/le/gt).
            adapter: TypeAdapter[Any] = TypeAdapter(Annotated[f.annotation, f])  # pyright: ignore[reportArgumentType,reportInvalidTypeForm]
            clean[k] = adapter.validate_python(v)
            if k in ("default_root_folders", "default_quality_profiles"):
                bad = set(clean[k]) - set(ARR_APPS)
                if bad:
                    raise ValueError(
                        f"{k}: unknown apps {', '.join(sorted(bad))} (expected {', '.join(ARR_APPS)})"
                    )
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

    # --- per-host config ----------------------------------------------------------------------------
    def host_config(self, plugin: str) -> dict[str, Any]:
        """``{"enabled", "concurrency", "credentials"}`` for ``plugin``. Credentials are secrets: never return
        them from the API (see ``host_public``)."""
        cfg = dict(self._hosts.get(plugin) or {})
        cfg.setdefault("enabled", True)
        cfg.setdefault("concurrency", None)
        cfg.setdefault("credentials", {})
        return cfg

    def host_credentials(self, plugin: str) -> dict[str, str]:
        return dict(self.host_config(plugin)["credentials"])

    def host_public(self, plugin: str) -> dict[str, Any]:
        cfg = self.host_config(plugin)
        creds: dict[str, str] = cfg["credentials"]
        return {
            "enabled": bool(cfg["enabled"]),
            "concurrency": cfg["concurrency"],
            "has_credentials": any(bool(v) for v in creds.values()),
            "credential_fields_set": sorted(k for k, v in creds.items() if v),
        }

    def update_host(self, plugin: str, patch: dict[str, Any], credential_fields: tuple[str, ...]) -> None:
        """Apply ``{"enabled"?, "concurrency"?, "credentials"?}``.

        ``credentials: null`` clears them; a field set to "" or null clears that field.
        """
        cfg = self.host_config(plugin)
        unknown = set(patch) - {"enabled", "concurrency", "credentials"}
        if unknown:
            raise ValueError(f"unknown host settings: {', '.join(sorted(unknown))}")
        if "enabled" in patch:
            if not isinstance(patch["enabled"], bool):
                raise ValueError("enabled must be a boolean")
            cfg["enabled"] = patch["enabled"]
        if "concurrency" in patch:
            c = patch["concurrency"]
            if c is not None and (not isinstance(c, int) or isinstance(c, bool) or not 1 <= c <= 50):
                raise ValueError("concurrency must be null or an integer from 1 to 50")
            cfg["concurrency"] = c
        if "credentials" in patch:
            creds = patch["credentials"]
            if creds is None:
                cfg["credentials"] = {}
            else:
                if not isinstance(creds, dict):
                    raise ValueError("credentials must be an object")
                bad = set(creds) - set(credential_fields)
                if bad:
                    allowed = ", ".join(credential_fields) or "none"
                    raise ValueError(
                        f"unknown credential fields: {', '.join(sorted(bad))} (allowed: {allowed})"
                    )
                merged = dict(cfg["credentials"])
                for k, v in creds.items():
                    if v in (None, ""):
                        merged.pop(k, None)
                    elif not isinstance(v, str):
                        raise ValueError(f"credential {k} must be a string")
                    else:
                        merged[k] = v
                cfg["credentials"] = merged
        hosts = dict(self._hosts)
        hosts[plugin] = cfg
        self.set_state(HOSTS_KEY, hosts)
        self._hosts = hosts

    # --- API key and session secret -----------------------------------------------------------------
    @property
    def api_key_locked(self) -> bool:
        return self.settings.api_key is not None and bool(self.settings.api_key.get_secret_value())

    def api_key(self) -> str:
        """The effective API key: FERRYARR_API_KEY, else the stored one (generated on first use)."""
        if self.api_key_locked:
            assert self.settings.api_key is not None
            return self.settings.api_key.get_secret_value()
        key = getattr(self, "_api_key_cache", None) or self.get_state(API_KEY_KEY)
        if not key:
            key = secrets.token_hex(16)
            self.set_state(API_KEY_KEY, key)
        self._api_key_cache = str(key)
        return self._api_key_cache

    def regenerate_api_key(self) -> str:
        if self.api_key_locked:
            raise PermissionError("set by environment (locked): api_key")
        key = secrets.token_hex(16)
        self.set_state(API_KEY_KEY, key)
        self._api_key_cache = key
        return key

    def session_secret(self) -> str:
        secret = self.get_state(SESSION_SECRET_KEY)
        if not secret:
            secret = secrets.token_hex(32)
            self.set_state(SESSION_SECRET_KEY, secret)
        return str(secret)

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


def _unwrap(v: Any) -> Any:
    return (v.get_secret_value() or None) if isinstance(v, SecretStr) else v
