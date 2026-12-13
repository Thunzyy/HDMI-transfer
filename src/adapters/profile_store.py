"""Sender-PC profiles kept by the receiver.

A profile remembers the capture settings one sender PC needs, so switching
between PCs restores them. The store also keeps two receiver-wide values: the
active profile and the auto receive switch. Like the history, it is best effort:
a broken database logs a warning and never blocks a transfer.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

from hdmi_transfer.adapters.transfer_presets import top_presets
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.domain.transfer_defaults import (
    DEFAULT_BITS_PER_CHANNEL,
    DEFAULT_MODE,
    DEFAULT_PROFILE_NAME,
    SUPPORTED_BITS_PER_CHANNEL,
)

log = logging.getLogger(__name__)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        device_name TEXT,
        device_index INTEGER,
        profile TEXT NOT NULL,
        mode TEXT NOT NULL,
        bpc INTEGER NOT NULL,
        preview_quality INTEGER NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS profiles_name ON profiles (name COLLATE NOCASE)",
    "CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)",
)
# Columns added after the first release: (name, SQL type). Older files get them
# through ALTER TABLE on open.
_ADDED_COLUMNS = (
    ("codec", "TEXT NOT NULL DEFAULT 'fountain'"),
    ("align_segments", "INTEGER NOT NULL DEFAULT 0"),
    ("gpu", "INTEGER NOT NULL DEFAULT 0"),
    ("interleave", "INTEGER NOT NULL DEFAULT 1"),
    ("rs_rows", "INTEGER NOT NULL DEFAULT 0"),
    ("rgb545", "INTEGER NOT NULL DEFAULT 0"),
    ("redundancy_pct", "INTEGER NOT NULL DEFAULT 50"),
    ("fps", "INTEGER"),          # sender frame rate; NULL = the profile's rate
    ("tuned_at", "REAL"),        # when "Find best settings" last chose this setup
    ("tuned_kbps", "REAL"),      # measured goodput of the chosen setup
    ("tuning_json", "TEXT"),     # every candidate measured during that run
    ("presets_json", "TEXT"),    # five distinct validated settings across runs
)
_COLUMNS = (
    "id", "name", "device_name", "device_index", "profile", "mode", "bpc",
    "preview_quality", "created_at", "updated_at", *(name for name, _ in _ADDED_COLUMNS),
)
_EDITABLE = (
    "name", "device_name", "device_index", "profile", "mode", "bpc", "preview_quality",
    "codec", "align_segments", "gpu", "rgb545", "interleave", "rs_rows", "redundancy_pct", "fps", "tuned_at", "tuned_kbps", "tuning_json",
)
_DEFAULTS = {"interleave": 1, "rs_rows": 0, "codec": "fountain", "align_segments": False, "gpu": False, "rgb545": False,
             "device_name": None, "device_index": None, "profile": DEFAULT_PROFILE_NAME,
             "mode": DEFAULT_MODE, "bpc": DEFAULT_BITS_PER_CHANNEL, "preview_quality": 45,
             "redundancy_pct": 50, "fps": None, "tuned_at": None, "tuned_kbps": None, "tuning_json": None}
_MODES = ("fountain", "sequential", "auto")
_PREVIEW_QUALITIES = (45, 60, 75, 90)
_LOCK = threading.Lock()


class ProfileError(ValueError):
    """A profile value is missing, invalid or already used."""


def default_profiles_path() -> Path:
    state_dir = Path(os.environ.get("HDMI_TRANSFER_STATE_DIR", Path.home() / ".hdmi-transfer"))
    return state_dir / "profiles.sqlite3"


def _int(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise ProfileError(f"Invalid {field}")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ProfileError(f"Invalid {field}") from None


def _validated(data: dict) -> dict:
    name = str(data.get("name") or "").strip()
    if not name:
        raise ProfileError("A sender PC needs a name")
    if len(name) > 60:
        raise ProfileError("Name is longer than 60 characters")
    if data["profile"] not in PROFILES:
        raise ProfileError(f"Unknown profile: {data['profile']}")
    if data["mode"] not in _MODES:
        raise ProfileError(f"Unknown mode: {data['mode']}")
    if type(data["bpc"]) not in (int, str):
        raise ProfileError("Invalid encoding")
    bpc = _int(data["bpc"], "encoding")
    if bpc not in SUPPORTED_BITS_PER_CHANNEL:
        raise ProfileError(f"Encoding must be between 1 and {max(SUPPORTED_BITS_PER_CHANNEL)} bpc")
    preview = _int(data["preview_quality"], "preview quality")
    if preview not in _PREVIEW_QUALITIES:
        raise ProfileError("Unknown preview quality")
    device_name = data.get("device_name")
    device_index = data.get("device_index")
    fps = data.get("fps")
    if fps is not None:
        fps = _int(fps, "frame rate")
        if not 1 <= fps <= 360:
            raise ProfileError("Frame rate must be between 1 and 360")
    if type(data["interleave"]) is not int or data["interleave"] not in (1, 2, 4, 8):
        raise ProfileError("Interleaving must be 1, 2, 4 or 8")
    if type(data["rs_rows"]) is not int or data["rs_rows"] not in (0, 16, 32, 64):
        raise ProfileError("Parity group must be standard, 16, 32 or 64")
    if data["codec"] not in ("fountain", "rs", "zones"):
        raise ProfileError("Unknown error correction")
    if not all(isinstance(data[k], bool) for k in ("align_segments", "gpu", "rgb545")):
        raise ProfileError("Alignment, GPU and RGB545 settings must be boolean")
    redundancy = data["redundancy_pct"]
    if type(redundancy) is not int or not 0 <= redundancy <= 400:
        raise ProfileError("Redundancy must be an integer between 0 and 400 percent")
    tuned_at = _optional_float(data.get("tuned_at"), "tuning date")
    tuned_kbps = _optional_float(data.get("tuned_kbps"), "tuned speed")
    tuning_json = data.get("tuning_json")
    if tuning_json is not None:
        tuning_json = tuning_json if isinstance(tuning_json, str) else json.dumps(tuning_json)
        if len(tuning_json) > 20000:
            raise ProfileError("Tuning results are too large")
    return {
        "name": name,
        "device_name": str(device_name).strip() or None if device_name is not None else None,
        "device_index": None if device_index is None else _int(device_index, "device"),
        "profile": data["profile"], "mode": data["mode"], "bpc": bpc, "preview_quality": preview,
        "interleave": data["interleave"], "rs_rows": data["rs_rows"],
        "codec": data["codec"], "align_segments": data["align_segments"], "gpu": data["gpu"], "rgb545": data["rgb545"],
        "redundancy_pct": redundancy, "fps": fps, "tuned_at": tuned_at, "tuned_kbps": tuned_kbps, "tuning_json": tuning_json,
    }


def _optional_float(value: object, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ProfileError(f"Invalid {field}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ProfileError(f"Invalid {field}") from None
    if number != number or number < 0:  # NaN or negative
        raise ProfileError(f"Invalid {field}")
    return number


def _add_missing_columns(connection) -> None:
    present = {row[1] for row in connection.execute("PRAGMA table_info(profiles)")}
    for name, sql_type in _ADDED_COLUMNS:
        if name not in present:
            connection.execute(f"ALTER TABLE profiles ADD COLUMN {name} {sql_type}")


class ProfileStore:
    """Sender-PC profiles and receiver state in one SQLite file."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_profiles_path()

    # -- plumbing ---------------------------------------------------------

    def _run(self, operation, *, default=None, create: bool = False):
        try:
            with _LOCK:
                if not create and not self.path.exists():
                    return default
                self.path.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self.path, timeout=5)
                try:
                    for statement in _SCHEMA:
                        connection.execute(statement)
                    _add_missing_columns(connection)
                    with connection:
                        return operation(connection)
                finally:
                    connection.close()
        except (OSError, sqlite3.DatabaseError) as exc:
            if isinstance(exc, sqlite3.IntegrityError):
                raise ProfileError("A sender PC with this name already exists") from None
            log.warning("Sender profiles unavailable (%s): %s", self.path, exc)
            return default

    @staticmethod
    def _row(row) -> dict | None:
        if not row:
            return None
        profile = dict(zip(_COLUMNS, row))
        for name in ("align_segments", "gpu", "rgb545"):
            profile[name] = bool(profile[name])
        # Stored as JSON text, served as a list of measured candidates.
        try:
            profile["tuning_json"] = json.loads(profile["tuning_json"]) if profile["tuning_json"] else None
        except ValueError:
            profile["tuning_json"] = None
        saved = profile.pop("presets_json")
        try:
            profile["presets"] = json.loads(saved) if saved else top_presets([], profile["tuning_json"])
        except ValueError:
            profile["presets"] = []
        return profile

    @staticmethod
    def _select(connection, profile_id: int):
        return connection.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM profiles WHERE id = ?", (profile_id,),
        ).fetchone()

    def _get_state(self, key: str) -> str | None:
        row = self._run(lambda c: c.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone())
        return row[0] if row else None

    def _set_state(self, key: str, value: str | None) -> None:
        def operation(connection):
            if value is None:
                connection.execute("DELETE FROM state WHERE key = ?", (key,))
            else:
                connection.execute(
                    "INSERT INTO state (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value),
                )
        self._run(operation, create=True)

    # -- profiles ---------------------------------------------------------

    def list(self) -> list[dict]:
        rows = self._run(lambda c: c.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM profiles ORDER BY updated_at DESC, id DESC",
        ).fetchall(), default=[])
        return [self._row(row) for row in rows]

    def get(self, profile_id: int) -> dict | None:
        return self._row(self._run(lambda c: self._select(c, int(profile_id))))

    def create(self, data: dict) -> dict:
        values = _validated({**_DEFAULTS, **data})
        now = time.time()

        def operation(connection):
            columns = (*_EDITABLE, "created_at", "updated_at")
            cursor = connection.execute(
                f"INSERT INTO profiles ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                (*(values[k] for k in _EDITABLE), now, now),
            )
            return self._select(connection, cursor.lastrowid)

        created = self._row(self._run(operation, create=True))
        if created is None:
            raise ProfileError("Sender profiles are unavailable")
        return created

    def update(self, profile_id: int, data: dict) -> dict | None:
        current = self.get(profile_id)
        if current is None:
            return None
        merged = {k: current[k] for k in _EDITABLE}
        merged.update({k: v for k, v in data.items() if k in _EDITABLE})
        values = _validated(merged)
        presets = current["presets"]
        if "tuning_json" in data:
            presets = top_presets(presets, data["tuning_json"])

        def operation(connection):
            assignments = ", ".join(f"{k} = ?" for k in (*_EDITABLE, "updated_at"))
            connection.execute(
                f"UPDATE profiles SET {assignments}, presets_json = ? WHERE id = ?",
                (*(values[k] for k in _EDITABLE), time.time(), json.dumps(presets), int(profile_id)),
            )
            return self._select(connection, int(profile_id))

        return self._row(self._run(operation, create=True))

    def delete(self, profile_id: int) -> bool:
        def operation(connection):
            deleted = connection.execute("DELETE FROM profiles WHERE id = ?", (int(profile_id),)).rowcount
            connection.execute(
                "DELETE FROM state WHERE key = 'active_profile_id' AND value = ?", (str(int(profile_id)),),
            )
            return deleted > 0
        return bool(self._run(operation, default=False))

    def matching_profile_ids(self, profile_id: int) -> list[int]:
        """Other profiles on the same capture device and transfer profile, newest first."""
        reference = self.get(profile_id)
        if reference is None:
            return []
        return [
            p["id"] for p in self.list()
            if p["id"] != reference["id"]
            and p["device_name"] == reference["device_name"]
            and p["profile"] == reference["profile"]
        ]

    # -- receiver state ---------------------------------------------------

    def get_active_id(self) -> int | None:
        value = self._get_state("active_profile_id")
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None

    def set_active_id(self, profile_id: int | None) -> None:
        if profile_id is None:
            self._set_state("active_profile_id", None)
            return
        if self.get(profile_id) is None:
            raise ProfileError("Unknown sender PC")
        self._set_state("active_profile_id", str(int(profile_id)))

    def get_auto_receive(self) -> bool:
        return self._get_state("auto_receive") == "1"

    def set_auto_receive(self, enabled: bool) -> None:
        self._set_state("auto_receive", "1" if enabled else "0")
