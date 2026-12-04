"""Stream manifest for segmented transfers: encoding, path safety, file spans.

The transfer stream is ``manifest bytes`` followed by the content of every file
entry (in manifest order).  Manifest layout (big-endian)::

    [version u8 = 1][entry_count u32]
    per entry: [type u8: 1 file, 2 empty folder][path_len u16]
               [path UTF-8, "/" separated][size u64][last_modified u64 ms]

Entries are sorted by the raw UTF-8 bytes of the path.  Folder entries have
size 0.  Pure stdlib, no I/O.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterable, Literal, Sequence

MANIFEST_VERSION = 1
MAX_PATH_BYTES = 1024
_TYPE_FILE = 1
_TYPE_DIR = 2
_FORBIDDEN_CHARS = set('<>:"|?*')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}


class ManifestError(ValueError):
    """The manifest bytes are malformed."""


class UnsafePathError(ManifestError):
    """A manifest path could escape the output tree or is invalid on Windows."""


@dataclass(frozen=True)
class ManifestEntry:
    path: str
    kind: Literal["file", "dir"]
    size: int
    last_modified_ms: int


@dataclass(frozen=True)
class FileSpan:
    entry_index: int
    file_offset: int
    stream_offset: int
    length: int


def validate_manifest_path(path: str) -> str:
    """Return *path* normalized to "/" separators, or raise UnsafePathError."""
    if not path:
        raise UnsafePathError("empty path")
    if path[0] in "/\\":
        raise UnsafePathError(f"absolute path: {path!r}")
    if ":" in path:
        raise UnsafePathError(f"drive or stream marker in path: {path!r}")
    try:
        encoded = path.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise UnsafePathError(f"path is not valid UTF-8: {path!r}") from exc
    if len(encoded) > MAX_PATH_BYTES:
        raise UnsafePathError("path longer than 1024 bytes")
    parts = path.replace("\\", "/").split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise UnsafePathError(f"bad path component {part!r} in {path!r}")
        if any(c in _FORBIDDEN_CHARS or ord(c) < 32 or ord(c) == 127 for c in part):
            raise UnsafePathError(f"forbidden character in {path!r}")
        if part[-1] in ". ":
            raise UnsafePathError(f"trailing dot or space in {path!r}")
        if part.split(".", 1)[0].upper() in _RESERVED_NAMES:
            raise UnsafePathError(f"reserved device name in {path!r}")
    return "/".join(parts)


def encode_manifest(entries: Iterable[ManifestEntry]) -> bytes:
    prepared = []
    for e in entries:
        path = validate_manifest_path(e.path)
        if e.kind not in ("file", "dir"):
            raise ManifestError(f"unknown entry kind {e.kind!r}")
        size = 0 if e.kind == "dir" else e.size
        prepared.append((path.encode("utf-8"), e.kind, size, e.last_modified_ms))
    prepared.sort(key=lambda p: p[0])
    out = bytearray(struct.pack(">BI", MANIFEST_VERSION, len(prepared)))
    for raw, kind, size, mtime in prepared:
        out += struct.pack(">BH", _TYPE_FILE if kind == "file" else _TYPE_DIR, len(raw))
        out += raw
        out += struct.pack(">QQ", size, mtime)
    return bytes(out)


def decode_manifest(data: bytes) -> list[ManifestEntry]:
    if len(data) < 5:
        raise ManifestError("manifest truncated")
    version, count = struct.unpack_from(">BI", data, 0)
    if version != MANIFEST_VERSION:
        raise ManifestError(f"unsupported manifest version {version}")
    pos = 5
    entries: list[ManifestEntry] = []
    for _ in range(count):
        if pos + 3 > len(data):
            raise ManifestError("manifest truncated")
        type_byte, path_len = struct.unpack_from(">BH", data, pos)
        pos += 3
        if type_byte not in (_TYPE_FILE, _TYPE_DIR):
            raise ManifestError(f"unknown entry type {type_byte}")
        if pos + path_len + 16 > len(data):
            raise ManifestError("manifest truncated")
        try:
            path = data[pos:pos + path_len].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ManifestError("path is not valid UTF-8") from exc
        pos += path_len
        size, mtime = struct.unpack_from(">QQ", data, pos)
        pos += 16
        kind = "file" if type_byte == _TYPE_FILE else "dir"
        if kind == "dir" and size != 0:
            raise ManifestError("folder entry with non-zero size")
        if "\\" in path:
            raise ManifestError(f"backslash in wire path: {path!r}")
        entries.append(ManifestEntry(validate_manifest_path(path), kind, size, mtime))
    if pos != len(data):
        raise ManifestError("trailing bytes after manifest")
    _check_canonical(entries)
    return entries


def _check_canonical(entries: Sequence[ManifestEntry]) -> None:
    """Reject manifests no honest sender could produce."""
    previous: bytes | None = None
    folded: set[str] = set()
    files: set[str] = set()
    for e in entries:
        raw = e.path.encode("utf-8")
        if previous is not None and raw <= previous:
            raise ManifestError(f"entries not strictly sorted at {e.path!r}")
        previous = raw
        key = e.path.casefold()
        if key in folded:
            raise ManifestError(f"case-insensitive duplicate path {e.path!r}")
        folded.add(key)
        if e.kind == "file":
            files.add(e.path.casefold())
    for e in entries:
        parts = e.path.casefold().split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) in files:
                raise ManifestError(f"{e.path!r} lies inside a file entry")


def stream_size(entries: Sequence[ManifestEntry], manifest_size: int) -> int:
    return manifest_size + sum(e.size for e in entries if e.kind == "file")


def file_spans(entries: Sequence[ManifestEntry], manifest_size: int,
               start: int, end: int) -> list[FileSpan]:
    """Parts of files covered by stream range ``[start, end)``."""
    spans: list[FileSpan] = []
    pos = manifest_size
    for index, e in enumerate(entries):
        if e.kind != "file" or e.size == 0:
            continue
        file_start, file_end = pos, pos + e.size
        pos = file_end
        lo, hi = max(start, file_start), min(end, file_end)
        if lo < hi:
            spans.append(FileSpan(index, lo - file_start, lo, hi - lo))
        if file_start >= end:
            break
    return spans
