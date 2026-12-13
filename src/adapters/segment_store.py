"""Persistent on-disk store for segmented (v3) transfers.

Layout under the output directory::

    .partial/<transfer_id as 16 hex chars>/
        state.json      header + set of completed segments (atomic updates)
        manifest.bin    the stream manifest, once its segments are done
        tree/           the reconstructed files and folders
        spool/          seg-<i>.bin for segments received before the manifest

A segment is marked done in ``state.json`` only after its bytes were written
and fsynced, so a crash or power cut can only lose segments that were not yet
acknowledged.  Nothing is ever written outside ``.partial/<id>/tree`` while a
transfer is in progress; manifest paths are validated before the tree is built
and every resolved target is re-checked to live inside the tree.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from hdmi_transfer.adapters.decoder_cache import DecoderCache
from hdmi_transfer.application.segmented_receive import (
    PermanentTransferError,
    repair_code,
)
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    ManifestError,
    UnsafePathError,
    decode_manifest,
    file_spans,
    stream_size,
    validate_manifest_path,
)
from hdmi_transfer.core.protocols.segmented import TransferHeader, segment_count

log = logging.getLogger(__name__)
_tmp_counter = itertools.count()

PARTIAL_DIRNAME = ".partial"
_STATE_VERSION = 1
_HASH_CHUNK = 1024 * 1024
_PREFIX_THRESHOLD = 64 << 20
_PARTIAL_NAME = re.compile(r"[0-9a-f]{16}")
# Pauses between retries of a Windows sharing violation (antivirus, indexer or
# another thread holding the file for a moment). The last failure is raised.
_RETRY_DELAYS_S = (0.05, 0.1, 0.1, 0.2, 0.2)


class TransferMismatchError(PermanentTransferError):
    """A partial with the same transfer id exists but its header differs."""


class CorruptPartialError(Exception):
    """A partial's state.json exists but cannot be parsed."""


class InvalidTransferHeaderError(PermanentTransferError, ValueError):
    """The header frame's fields do not describe a consistent transfer."""


class InsufficientSpaceError(PermanentTransferError):
    def __init__(self, needed: int, available: int) -> None:
        super().__init__(f"need {needed} bytes, only {available} available")
        self.needed = needed
        self.available = available


@dataclass
class PartialSummary:
    transfer_id: str
    name: str
    total_size: int
    segment_count: int
    segments_done: int
    next_missing_segment: int | None
    updated_at: float
    repair_code: str | None = None


@dataclass
class FinalizedTransfer:
    save_path: str
    name: str
    size: int
    # A single file: its content's SHA-256. A folder: the whole stream's.
    sha256: str
    is_folder: bool
    file_count: int


def _default_free_space(path: Path) -> int:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free


def _hex_id(transfer_id: int) -> str:
    return f"{transfer_id:016x}"


def _retry_sharing(operation: Callable[[], object]):
    """Run ``operation``, retrying a few times when another handle blocks the file.

    On Windows a file briefly held by an antivirus, the indexer or another thread
    raises PermissionError; that is transient, so it must not fail a transfer.
    """
    for delay in _RETRY_DELAYS_S:
        try:
            return operation()
        except PermissionError:
            time.sleep(delay)
    return operation()


def _fsync_write(path: Path, data: bytes | memoryview) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _unique_destination(directory: Path, name: str, is_file: bool) -> Path:
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = (Path(name).stem, Path(name).suffix) if is_file else (name, "")
    n = 1
    while True:
        candidate = directory / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def _header_to_json(h: TransferHeader) -> dict:
    return {
        "transfer_id": h.transfer_id, "total_size": h.total_size,
        "manifest_size": h.manifest_size, "segment_size": h.segment_size,
        "segment_count": h.segment_count, "name": h.name,
    }


def _hash_large_file(stream, digest, size: int) -> None:
    """Overlap the next disk read with SHA-256, keeping updates in file order."""
    buffers = [bytearray(_HASH_CHUNK), bytearray(_HASH_CHUNK)]
    remaining = size
    pending = None
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="file-sha256") as pool:
        while remaining:
            block = memoryview(buffers[0])[:remaining]
            count = stream.readinto(block)
            if not count:
                raise OSError("File truncated during verification")
            if pending is not None:
                pending.result()
            pending = pool.submit(digest.update, block[:count])
            buffers.reverse()
            remaining -= count
        if pending is not None:
            pending.result()
    if stream.read(1):
        raise OSError("File grew during verification")


def _file_stamp(stat: os.stat_result) -> tuple[int, ...]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class _FilePrefix:
    """Read back contiguous committed bytes on the reconstruction thread.

    The capture thread can keep decoding. Nothing is persisted: a reopened
    partial starts with an empty digest. Never hash a sparse hole or assume
    that a segment buffer still matches the file after a failed write.
    """

    def __init__(self) -> None:
        self.digest = hashlib.sha256()
        self.offset = 0
        self.segment = 0
        self.stamp = None

    def advance(self, path: Path, header: TransferHeader, done: AbstractSet[int]) -> None:
        # Limit catch-up work after a large hole or resume to two segments.
        end = self.segment
        while end in done and end - self.segment < 2:
            end += 1
        limit = min(header.total_size, end * header.segment_size) - header.manifest_size
        with path.open("rb") as stream:
            # Use handle metadata consistently: Windows path stat and
            # fstat disagree on creation time vs change time.
            self.stamp = _file_stamp(os.fstat(stream.fileno()))
            if end == self.segment:
                return
            stream.seek(self.offset)
            while self.offset < limit:
                chunk = stream.read(min(_HASH_CHUNK, limit - self.offset))
                if not chunk:
                    raise OSError("Truncated segment")
                self.digest.update(chunk)
                self.offset += len(chunk)
            if self.stamp != _file_stamp(os.fstat(stream.fileno())):
                raise OSError("Changed during readback")
        self.segment = end


class PartialTransfer:
    """One in-progress transfer on disk.  Methods are thread-safe."""

    def __init__(self, directory: Path, header: TransferHeader,
                 done: set[int], tree_ready: bool) -> None:
        self._dir = directory
        self.header = header
        self._done = frozenset(done)
        self._tree_ready = tree_ready
        self._prefix: _FilePrefix | None = None
        self._entries: list[ManifestEntry] | None = None
        self._lock = threading.RLock()
        self._manifest_segments = -(-header.manifest_size // header.segment_size)

    # -- paths ---------------------------------------------------------
    @property
    def _state_path(self) -> Path:
        return self._dir / "state.json"

    @property
    def _manifest_path(self) -> Path:
        return self._dir / "manifest.bin"

    @property
    def _tree(self) -> Path:
        return self._dir / "tree"

    @property
    def _spool(self) -> Path:
        return self._dir / "spool"

    def _spool_file(self, index: int) -> Path:
        return self._spool / f"seg-{index}.bin"

    # -- public state --------------------------------------------------
    @property
    def done(self) -> frozenset[int]:
        # Writers replace this immutable snapshot after committing state.
        # Reading it must not wait behind file writes, fsync or readback.
        return self._done

    def is_complete(self) -> bool:
        with self._lock:
            return len(self._done) == self.header.segment_count

    def next_missing(self) -> int | None:
        with self._lock:
            for i in range(self.header.segment_count):
                if i not in self._done:
                    return i
            return None

    def missing_ranges(self) -> list[tuple[int, int]]:
        with self._lock:
            ranges: list[tuple[int, int]] = []
            start: int | None = None
            for i in range(self.header.segment_count):
                if i in self._done:
                    if start is not None:
                        ranges.append((start, i - 1))
                        start = None
                elif start is None:
                    start = i
            if start is not None:
                ranges.append((start, self.header.segment_count - 1))
            return ranges

    def updated_at(self) -> float:
        try:
            return self._state_path.stat().st_mtime
        except OSError:
            return 0.0

    # -- persistence ---------------------------------------------------
    def _save_state(self, done: AbstractSet[int], tree_ready: bool) -> None:
        payload = {
            "version": _STATE_VERSION,
            "header": _header_to_json(self.header),
            "done": sorted(done),
            "tree_ready": tree_ready,
            "updated_at": time.time(),
        }
        tmp = self._dir / f"state.json.{os.getpid()}.{next(_tmp_counter)}.tmp"
        _fsync_write(tmp, json.dumps(payload).encode("utf-8"))
        try:
            _retry_sharing(lambda: os.replace(tmp, self._state_path))
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def _destroy(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    # -- writing -------------------------------------------------------
    def _expected_length(self, index: int) -> int:
        h = self.header
        return min(h.segment_size, h.total_size - index * h.segment_size)

    def write_segment(self, index: int, content: bytes | memoryview) -> None:
        h = self.header
        if not 0 <= index < h.segment_count:
            raise ValueError(f"segment index {index} out of range")
        if len(content) != self._expected_length(index):
            raise ValueError(
                f"segment {index} has {len(content)} bytes, "
                f"expected {self._expected_length(index)}"
            )
        with self._lock:
            self.resume()  # no-op unless a loaded partial still needs its tree
            if index in self._done:
                return
            try:
                if self._tree_ready:
                    self._place(index, content)
                    self._mark_done(index)
                elif index == 0 and self._manifest_segments == 1 and not self._done:
                    # No earlier data to spool. Commit the first segment only
                    # after its final files have been flushed successfully.
                    self._build_tree(initial=content)
                else:
                    self._spool.mkdir(parents=True, exist_ok=True)
                    _fsync_write(self._spool_file(index), content)
                    self._mark_done(index)
                    if all(i in self._done for i in range(self._manifest_segments)):
                        self._build_tree()
            except ManifestError:
                self._destroy()
                raise
            if (self._tree_ready and h.total_size >= _PREFIX_THRESHOLD and self._manifest_segments == 1
                    and self._entries and len(self._entries) == 1 and self._entries[0].kind == "file"
                    and "/" not in self._entries[0].path):
                try:
                    if self._prefix is None:
                        self._prefix = _FilePrefix()
                    self._prefix.advance(self._target(self._entries[0]), h, self._done)
                except OSError:
                    # Optional optimisation. Finalize still verifies from disk.
                    self._prefix = None

    def _mark_done(self, index: int) -> None:
        new_done = self._done | {index}
        self._save_state(new_done, self._tree_ready)
        self._done = new_done

    # -- manifest and tree ---------------------------------------------
    def _read_spooled_manifest(self) -> bytes:
        parts = [self._spool_file(i).read_bytes() for i in range(self._manifest_segments)]
        return b"".join(parts)[: self.header.manifest_size]

    def _target(self, entry: ManifestEntry) -> Path:
        tree = self._tree.resolve()
        target = (tree / validate_manifest_path(entry.path)).resolve()
        try:
            target.relative_to(tree)
        except ValueError:
            raise UnsafePathError(f"path escapes the transfer tree: {entry.path!r}")
        if target == tree:
            raise UnsafePathError(f"path resolves to the tree itself: {entry.path!r}")
        return target

    def _build_tree(self, *, initial: bytes | memoryview | None = None) -> None:
        """Decode the manifest, create the tree and place spooled segments.

        Idempotent: safe to re-run after a crash at any point.
        """
        h = self.header
        manifest = (bytes(initial[:h.manifest_size]) if initial is not None
                    else self._read_spooled_manifest())
        entries = decode_manifest(manifest)  # before anything is created
        if stream_size(entries, h.manifest_size) != h.total_size:
            raise ManifestError("manifest sizes do not match the transfer total size")
        targets = [self._target(e) for e in entries]  # containment check first
        _fsync_write(self._manifest_path, manifest)
        self._tree.mkdir(exist_ok=True)
        for entry, target in zip(entries, targets):
            if entry.kind == "dir":
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    target.touch()
        self._entries = entries
        for index in sorted(self._done):
            spool_file = self._spool_file(index)
            if not spool_file.exists():  # lost spool: ask for it again
                self._done = self._done - {index}
                continue
            self._place(index, spool_file.read_bytes())
        done = self._done
        if initial is not None:
            self._place(0, initial)
            done = done | {0}
        self._save_state(done, True)
        self._done = done
        self._tree_ready = True
        shutil.rmtree(self._spool, ignore_errors=True)

    def _load_entries(self) -> list[ManifestEntry]:
        if self._entries is None:
            self._entries = decode_manifest(self._manifest_path.read_bytes())
        return self._entries

    def _place(self, index: int, content: bytes | memoryview) -> None:
        h = self.header
        entries = self._entries if self._entries is not None else self._load_entries()
        seg_start = index * h.segment_size
        for span in file_spans(entries, h.manifest_size, seg_start, seg_start + len(content)):
            target = self._target(entries[span.entry_index])
            offset = span.stream_offset - seg_start
            with _retry_sharing(lambda: open(target, "r+b")) as f:
                if self._prefix and self._prefix.stamp != _file_stamp(os.fstat(f.fileno())):
                    self._prefix = None
                f.seek(span.file_offset)
                f.write(memoryview(content)[offset:offset + span.length])
                f.flush()
                os.fsync(f.fileno())

    def resume(self) -> None:
        """Finish a tree build interrupted by a crash (called when opening)."""
        with self._lock:
            if self._tree_ready or not all(
                i in self._done for i in range(self._manifest_segments)
            ):
                return
            try:
                self._build_tree()
            except ManifestError:
                self._destroy()
                raise

    # -- finalize ------------------------------------------------------
    def finalize(self) -> FinalizedTransfer:
        with self._lock:
            if not self.is_complete():
                raise RuntimeError("transfer is not complete")
            self.resume()  # a partial from find() may still need its tree
            entries = self._load_entries()
            files = [e for e in entries if e.kind == "file"]
            single_file = len(entries) == 1 and entries[0].kind == "file" \
                and "/" not in entries[0].path
            # A folder reports the SHA-256 of the whole stream (manifest + files);
            # a single file reports its own content's SHA-256, the value a user
            # gets from Get-FileHash. Hash each byte on disk exactly once.
            digest = hashlib.sha256()
            if not single_file:
                digest.update(self._manifest_path.read_bytes())
            for e in files:
                target = self._target(e)
                if target.stat().st_size != e.size:
                    raise RuntimeError(f"{e.path} has the wrong size on disk")
                with open(target, "rb") as f:
                    remaining = e.size
                    if single_file and self._prefix and self._prefix.stamp == _file_stamp(os.fstat(f.fileno())):
                        digest = self._prefix.digest.copy()
                        f.seek(self._prefix.offset)
                        remaining -= self._prefix.offset
                    if remaining >= 16 * _HASH_CHUNK:
                        _hash_large_file(f, digest, remaining)
                    else:
                        while chunk := f.read(_HASH_CHUNK):
                            digest.update(chunk)
            self._restore_mtimes(entries)

            output_dir = self._dir.parent.parent
            top = sorted(p for p in self._tree.iterdir())
            if single_file:
                source, is_folder = top[0], False
            elif len(top) == 1 and top[0].is_dir():
                source, is_folder = top[0], True
            else:
                source, is_folder = self._tree, True
            name = source.name if source != self._tree else self._folder_name()
            dest = _unique_destination(output_dir, name, is_file=not is_folder)
            shutil.move(str(source), str(dest))
            self._destroy()
            return FinalizedTransfer(
                save_path=str(dest), name=dest.name,
                size=sum(e.size for e in files), sha256=digest.hexdigest(),
                is_folder=is_folder, file_count=len(files),
            )

    def _folder_name(self) -> str:
        try:
            name = validate_manifest_path(self.header.name)
            if "/" not in name:
                return name
        except UnsafePathError:
            pass
        return f"transfer-{_hex_id(self.header.transfer_id)}"

    def _restore_mtimes(self, entries: list[ManifestEntry]) -> None:
        # Files first, then folders deepest-first so creating children never
        # disturbs a parent's timestamp afterwards.
        ordered = [e for e in entries if e.kind == "file"] + sorted(
            (e for e in entries if e.kind == "dir"),
            key=lambda e: e.path.count("/"), reverse=True,
        )
        for e in ordered:
            seconds = e.last_modified_ms / 1000
            try:
                os.utime(self._target(e), (seconds, seconds))
            except OSError:
                pass  # timestamps are best effort


class SegmentStore:
    def __init__(self, output_dir: str | Path, *,
                 free_space: Callable[[Path], int] = _default_free_space) -> None:
        self._output_dir = Path(output_dir)
        self._free_space = free_space

    @property
    def _partial_root(self) -> Path:
        return self._output_dir / PARTIAL_DIRNAME

    def new_decoder_cache(self) -> DecoderCache:
        return DecoderCache(self._partial_root, self._free_space)

    def _dir_for(self, transfer_id: int) -> Path | None:
        if not 0 <= transfer_id < 2 ** 64:
            return None
        return self._partial_root / _hex_id(transfer_id)

    # find()/list() are read-only: they never build the tree or touch files,
    # so another instance/thread may call them while a worker is writing.
    # Tree building happens on the write path and in open().
    def _load(self, directory: Path) -> PartialTransfer | None:
        """The partial in ``directory``; None when it has no state.json at all.

        An unreadable state.json raises OSError (transient: the caller retries
        later) and an unparseable one raises CorruptPartialError.  Neither case
        may delete anything: the folder can hold hours of received segments.
        """
        state_path = directory / "state.json"
        try:
            text = _retry_sharing(lambda: state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        try:
            raw = json.loads(text)
            h = raw["header"]
            header = TransferHeader(
                int(h["transfer_id"]), int(h["total_size"]), int(h["manifest_size"]),
                int(h["segment_size"]), int(h["segment_count"]), str(h["name"]),
            )
            done = {int(i) for i in raw["done"]}
            tree_ready = bool(raw["tree_ready"])
        except (ValueError, KeyError, TypeError) as exc:
            raise CorruptPartialError(f"{state_path}: {exc}") from exc
        if any(not 0 <= i < header.segment_count for i in done):
            raise CorruptPartialError(f"{state_path}: segment index out of range")
        return PartialTransfer(directory, header, done, tree_ready)

    def find(self, transfer_id: int) -> PartialTransfer | None:
        """The partial for ``transfer_id``, or None.  Raises OSError if unreadable."""
        directory = self._dir_for(transfer_id)
        if directory is None or not directory.is_dir():
            return None
        try:
            return self._load(directory)
        except CorruptPartialError:
            log.warning("ignoring corrupt partial %s", directory, exc_info=True)
            return None

    @staticmethod
    def _set_aside(directory: Path) -> None:
        """Keep a corrupt partial as ``<id>.corrupt-<time>`` instead of deleting it."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = directory.with_name(f"{directory.name}.corrupt-{stamp}")
        n = 1
        while target.exists():
            target = directory.with_name(f"{directory.name}.corrupt-{stamp}-{n}")
            n += 1
        directory.rename(target)
        log.warning("corrupt partial %s kept as %s", directory, target)

    def open(self, header: TransferHeader) -> PartialTransfer:
        if (header.segment_size <= 0 or header.manifest_size > header.total_size
                or header.segment_count != segment_count(header.total_size, header.segment_size)):
            raise InvalidTransferHeaderError("inconsistent transfer header")
        directory = self._dir_for(header.transfer_id)
        if directory is None:
            raise ValueError("transfer id out of range")
        existing: PartialTransfer | None = None
        if directory.is_dir():
            try:
                existing = self._load(directory)  # OSError propagates: nothing is removed
            except CorruptPartialError:
                self._set_aside(directory)
        if existing is not None:
            try:
                existing.resume()
            except ManifestError:
                existing = None  # resume() removed the unusable partial
        if existing is not None:
            if existing.header != header:
                raise TransferMismatchError(
                    f"transfer {_hex_id(header.transfer_id)} exists with a different header"
                )
            return existing
        available = self._free_space(self._output_dir)
        if available < header.total_size:
            raise InsufficientSpaceError(header.total_size, available)
        if directory.exists():  # a folder without state.json holds no acknowledged segment
            shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
        partial = PartialTransfer(directory, header, set(), False)
        try:
            partial._save_state(set(), False)
        except OSError:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return partial

    def _partials(self) -> list[PartialTransfer]:
        """Every readable partial; unreadable or corrupt ones are skipped."""
        partials: list[PartialTransfer] = []
        if not self._partial_root.is_dir():
            return partials
        for directory in sorted(self._partial_root.iterdir()):
            if not directory.is_dir() or not _PARTIAL_NAME.fullmatch(directory.name):
                continue  # e.g. a corrupt partial set aside
            try:
                partial = self._load(directory)
            except (OSError, CorruptPartialError):
                log.warning("skipping unreadable partial %s", directory, exc_info=True)
                continue
            if partial is not None:
                partials.append(partial)
        return partials

    def list_complete(self) -> list[PartialTransfer]:
        return [p for p in self._partials() if p.is_complete()]

    def list(self) -> list[PartialSummary]:
        summaries: list[PartialSummary] = []
        for partial in self._partials():
            h = partial.header
            first = partial.next_missing()
            summaries.append(PartialSummary(
                transfer_id=_hex_id(h.transfer_id), name=h.name,
                total_size=h.total_size, segment_count=h.segment_count,
                segments_done=len(partial.done),
                next_missing_segment=first,
                repair_code=repair_code(h.transfer_id, h.segment_count, partial.done, first),
                updated_at=partial.updated_at(),
            ))
        return summaries

    def delete(self, transfer_id: int) -> bool:
        directory = self._dir_for(transfer_id)
        if directory is None or not directory.is_dir():
            return False
        shutil.rmtree(directory)
        return True
