import hashlib
import os
from pathlib import Path

import pytest

from hdmi_transfer.adapters.segment_store import (
    InsufficientSpaceError,
    SegmentStore,
    TransferMismatchError,
)
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    UnsafePathError,
    encode_manifest,
)
from hdmi_transfer.core.protocols.segmented import (
    TransferHeader,
    compute_transfer_id,
    segment_count,
)

MTIME_MS = 1_700_000_000_000


def build(files: dict[str, bytes], dirs=(), seg=16, name="photos", raw_manifest=None):
    """Return (header, stream bytes, segment contents)."""
    entries = [ManifestEntry(p, "file", len(d), MTIME_MS) for p, d in files.items()]
    entries += [ManifestEntry(d, "dir", 0, MTIME_MS) for d in dirs]
    manifest = raw_manifest if raw_manifest is not None else encode_manifest(entries)
    by_path = dict(files)
    ordered = sorted(files, key=lambda p: p.encode())
    stream = manifest + b"".join(by_path[p] for p in ordered)
    segs = [stream[i:i + seg] for i in range(0, len(stream), seg)] or [b""]
    tid = compute_transfer_id(manifest, segs[0])
    header = TransferHeader(tid, len(stream), len(manifest), seg,
                            segment_count(len(stream), seg), name)
    return header, stream, segs


def sample():
    files = {
        "photos/one.bin": b"x",
        "photos/zero.bin": b"",
        "photos/sub/data.bin": bytes(range(200)) * 2,
        "photos/z.txt": b"end" * 7,
    }
    return build(files, dirs=["photos/empty"])


def test_resume_after_reopen(tmp_path):
    header, _, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    p.write_segment(0, segs[0])
    p.write_segment(2, segs[2])
    again = SegmentStore(tmp_path).open(header)
    assert again.done == {0, 2}
    assert SegmentStore(tmp_path).find(header.transfer_id).done == {0, 2}


def test_pending_flush_does_not_block_or_publish_resume_progress(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    header, _, segs = sample()
    part = SegmentStore(tmp_path).open(header)
    part.write_segment(0, segs[0])
    entered, release = Event(), Event()
    save = part._save_state

    def stalled(done, tree_ready):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test flush stalled")
        save(done, tree_ready)

    monkeypatch.setattr(part, "_save_state", stalled)
    with ThreadPoolExecutor(2) as pool:
        write = pool.submit(part.write_segment, 1, segs[1])
        try:
            assert entered.wait(2)
            before = pool.submit(lambda: part.done).result(timeout=1)
            assert before == {0}
            assert SegmentStore(tmp_path).find(header.transfer_id).done == before
        finally:
            release.set()
        write.result(timeout=3)
    assert before == {0} and part.done == {0, 1}
    assert SegmentStore(tmp_path).find(header.transfer_id).done == part.done


def test_crash_between_write_and_state(tmp_path, monkeypatch):
    header, stream, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    p.write_segment(0, segs[0])
    real = os.replace

    def boom(src, dst):
        raise OSError("power cut")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        p.write_segment(1, segs[1])
    monkeypatch.setattr(os, "replace", real)
    reopened = SegmentStore(tmp_path).open(header)
    assert 1 not in reopened.done and 0 in reopened.done
    for i, s in enumerate(segs):
        reopened.write_segment(i, s)
    result = reopened.finalize()
    assert result.sha256 == hashlib.sha256(stream).hexdigest()


def test_crash_after_tree_data_before_state(tmp_path, monkeypatch):
    header, stream, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    for i in range(len(segs) - 1):
        p.write_segment(i, segs[i])
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("cut")))
    with pytest.raises(OSError):
        p.write_segment(len(segs) - 1, segs[-1])
    monkeypatch.undo()
    reopened = SegmentStore(tmp_path).open(header)
    assert not reopened.is_complete()
    reopened.write_segment(len(segs) - 1, segs[-1])
    assert reopened.finalize().sha256 == hashlib.sha256(stream).hexdigest()


def test_segments_before_manifest_are_spooled(tmp_path):
    header, _, segs = sample()
    manifest_segs = -(-header.manifest_size // header.segment_size)
    last = len(segs) - 1
    assert last >= manifest_segs
    p = SegmentStore(tmp_path).open(header)
    p.write_segment(last, segs[last])
    partial_dir = tmp_path / ".partial" / f"{header.transfer_id:016x}"
    assert (partial_dir / "spool" / f"seg-{last}.bin").exists()
    assert not (partial_dir / "tree").exists()
    for i in range(manifest_segs):
        p.write_segment(i, segs[i])
    assert (partial_dir / "tree").exists() and not (partial_dir / "spool").exists()
    tree = tmp_path / ".partial" / f"{header.transfer_id:016x}" / "tree"
    assert (tree / "photos" / "empty").is_dir()
    for i in range(manifest_segs, last):
        p.write_segment(i, segs[i])
    assert p.is_complete()
    assert (tree / "photos" / "z.txt").read_bytes() == b"end" * 7
    assert (tree / "photos" / "sub" / "data.bin").read_bytes() == bytes(range(200)) * 2


def test_folder_tree_exact(tmp_path):
    files = {
        "t/one.bin": b"1",
        "t/zero.bin": b"",
        "t/boundary.bin": b"b" * 16,
        "t/sub/more.bin": b"m" * 40,
    }
    header, stream, segs = build(files, dirs=["t/emptydir"], seg=16, name="t")
    p = SegmentStore(tmp_path).open(header)
    for i in reversed(range(len(segs))):
        p.write_segment(i, segs[i])
    assert p.is_complete() and p.next_missing() is None
    result = p.finalize()
    root = Path(result.save_path)
    assert result.is_folder and root.name == "t" and result.file_count == 4
    for path, data in files.items():
        assert (tmp_path / path).read_bytes() == data
    assert (root / "emptydir").is_dir()
    assert result.sha256 == hashlib.sha256(stream).hexdigest()
    assert int(os.stat(root / "one.bin").st_mtime * 1000) == MTIME_MS
    assert not (tmp_path / ".partial" / f"{header.transfer_id:016x}").exists()


def test_finalize_hashes_each_byte_once(tmp_path, monkeypatch):
    data = os.urandom(1100)
    header, _, segs = build({"note.txt": data}, seg=512, name="note.txt")
    partial = SegmentStore(tmp_path).open(header)
    for i, segment in enumerate(segs):
        partial.write_segment(i, segment)
    hashed = []
    sha256 = hashlib.sha256

    class CountingHash:
        def __init__(self):
            self.digest = sha256()

        def update(self, block):
            hashed.append(len(block))
            self.digest.update(block)

        def hexdigest(self):
            return self.digest.hexdigest()

    monkeypatch.setattr(hashlib, "sha256", CountingHash)
    assert partial.finalize().sha256 == sha256(data).hexdigest()
    assert sum(hashed) == len(data)


@pytest.mark.parametrize("order", ["forward", "holes", "restart", "modified"])
def test_incremental_file_hash_only_uses_committed_prefix(tmp_path, monkeypatch, order):
    from hdmi_transfer.adapters import segment_store

    monkeypatch.setattr(segment_store, "_PREFIX_THRESHOLD", 1)
    data = os.urandom(6000)
    header, _, segs = build({"f": data}, seg=1024, name="f")
    store = SegmentStore(tmp_path)
    partial = store.open(header)
    partial.write_segment(0, segs[0])
    assert partial._prefix.offset == 1024 - header.manifest_size
    if order == "restart":
        partial = store.open(header)
    if order == "holes":
        partial.write_segment(2, segs[2])
        assert partial._prefix.offset == 1024 - header.manifest_size
    for i in range(1, len(segs)):
        partial.write_segment(i, segs[i])
    assert partial._prefix.offset == len(data)
    if order == "modified":
        data = bytes([data[0] ^ 1]) + data[1:]
        path = partial._tree / "f"
        path.write_bytes(data)
        os.utime(path, (100, 100))
    assert partial.finalize().sha256 == hashlib.sha256(data).hexdigest()


def test_single_file(tmp_path):
    data = os.urandom(100)
    header, stream, segs = build({"note.txt": data}, name="note.txt")
    p = SegmentStore(tmp_path).open(header)
    for i, s in enumerate(segs):
        p.write_segment(i, s)
    result = p.finalize()
    assert not result.is_folder and result.file_count == 1 and result.size == 100
    assert Path(result.save_path) == tmp_path / "note.txt"
    assert (tmp_path / "note.txt").read_bytes() == data
    # A single file reports its own SHA-256 (what Get-FileHash shows), not the stream's.
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert result.sha256 != hashlib.sha256(stream).hexdigest()


def test_unsafe_manifest_rejects_and_cleans(tmp_path):
    out = tmp_path / "out"
    good = encode_manifest([ManifestEntry("okaaaa.txt", "file", 4, 0)])
    bad = good.replace(b"okaaaa.txt", b"../evil.tx")
    seg = 16
    stream = bad + b"data"
    header = TransferHeader(0xABCDEF, len(stream), len(bad), seg,
                            segment_count(len(stream), seg), "x")
    segs = [stream[i:i + seg] for i in range(0, len(stream), seg)]
    p = SegmentStore(out).open(header)
    with pytest.raises(UnsafePathError):
        for i, s in enumerate(segs):
            p.write_segment(i, s)
    assert not (tmp_path / "evil.tx").exists()
    assert not (out / ".partial" / f"{header.transfer_id:016x}").exists()
    assert SegmentStore(out).find(header.transfer_id) is None
    assert sorted(x.name for x in tmp_path.iterdir()) == ["out"]


def test_non_canonical_manifest_rejects_and_cleans(tmp_path):
    from tests.test_stream_manifest import _raw_manifest
    raw = _raw_manifest([("file", "b"), ("file", "a")])
    stream = raw + b"zz"
    header = TransferHeader(77, len(stream), len(raw), 64, segment_count(len(stream), 64), "x")
    p = SegmentStore(tmp_path).open(header)
    with pytest.raises(Exception) as info:
        for i in range(0, header.segment_count):
            p.write_segment(i, stream[i * 64:(i + 1) * 64])
    assert "sorted" in str(info.value)
    assert not (tmp_path / ".partial" / f"{77:016x}").exists()


def test_insufficient_space(tmp_path):
    header, _, _ = sample()
    store = SegmentStore(tmp_path / "out", free_space=lambda p: 10)
    with pytest.raises(InsufficientSpaceError) as info:
        store.open(header)
    assert info.value.needed == header.total_size and info.value.available == 10
    assert not (tmp_path / "out").exists()


def test_mismatch_same_id(tmp_path):
    header, _, _ = sample()
    store = SegmentStore(tmp_path)
    store.open(header)
    other = TransferHeader(header.transfer_id, header.total_size + 1, header.manifest_size,
                           header.segment_size, segment_count(header.total_size + 1, header.segment_size),
                           header.name)
    with pytest.raises(TransferMismatchError):
        store.open(other)


def test_finalize_duplicate_name(tmp_path):
    (tmp_path / "photos").mkdir()
    header, stream, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    for i, s in enumerate(segs):
        p.write_segment(i, s)
    result = p.finalize()
    assert Path(result.save_path) == tmp_path / "photos (1)"
    assert result.sha256 == hashlib.sha256(stream).hexdigest()
    assert (tmp_path / "photos (1)" / "z.txt").read_bytes() == b"end" * 7


def test_missing_ranges(tmp_path):
    seg = 16
    # manifest spans 4 segments, so writing {0, 1, 4} never completes it
    header = TransferHeader(5, 7 * seg, 50, seg, 7, "x")
    p = SegmentStore(tmp_path).open(header)
    for i in (0, 1, 4):
        p.write_segment(i, bytes(seg))
    assert p.done == {0, 1, 4}
    assert p.missing_ranges() == [(2, 3), (5, 6)]
    assert p.next_missing() == 2


def test_list_and_find_are_read_only(tmp_path):
    header, _, segs = sample()
    manifest_segs = -(-header.manifest_size // header.segment_size)
    p = SegmentStore(tmp_path).open(header)
    # Simulate a crash after the manifest segments were spooled but before the tree was built.
    for i in range(manifest_segs - 1):
        p.write_segment(i, segs[i])
    partial_dir = tmp_path / ".partial" / f"{header.transfer_id:016x}"
    spool = partial_dir / "spool"
    spool.mkdir(exist_ok=True)
    (spool / f"seg-{manifest_segs - 1}.bin").write_bytes(segs[manifest_segs - 1])
    state = (partial_dir / "state.json").read_text()
    import json
    data = json.loads(state)
    data["done"].append(manifest_segs - 1)
    (partial_dir / "state.json").write_text(json.dumps(data))

    def snapshot():
        return sorted((str(q.relative_to(tmp_path)), q.stat().st_mtime_ns)
                      for q in tmp_path.rglob("*"))

    before = snapshot()
    other = SegmentStore(tmp_path)
    assert other.list()[0].segments_done == manifest_segs
    assert other.find(header.transfer_id).done == set(range(manifest_segs))
    assert snapshot() == before and not (partial_dir / "tree").exists()
    # the write path (or open) builds it
    reopened = other.open(header)
    assert (partial_dir / "tree").exists()
    for i in range(manifest_segs, len(segs)):
        reopened.write_segment(i, segs[i])
    assert reopened.is_complete()


def test_list_skips_partial_that_raises_oserror(tmp_path, monkeypatch):
    header, _, _ = sample()
    store = SegmentStore(tmp_path)
    store.open(header)
    store.open(build({"b.txt": b"b"}, name="b.txt")[0])
    import hdmi_transfer.adapters.segment_store as mod
    real = mod.SegmentStore._load
    calls = []

    def flaky(self, directory):
        calls.append(directory)
        if len(calls) == 1:
            raise PermissionError("locked")
        return real(self, directory)

    monkeypatch.setattr(mod.SegmentStore, "_load", flaky)
    assert len(store.list()) == 1


def test_list_and_delete(tmp_path):
    header, _, segs = sample()
    store = SegmentStore(tmp_path)
    p = store.open(header)
    p.write_segment(3, segs[3])
    [summary] = store.list()
    assert summary.transfer_id == f"{header.transfer_id:016x}"
    assert summary.segments_done == 1 and summary.next_missing_segment == 0
    assert summary.segment_count == header.segment_count and summary.name == "photos"
    assert store.delete(header.transfer_id) is True
    assert store.delete(header.transfer_id) is False
    assert store.list() == []


def test_wrong_length_or_index_rejected(tmp_path):
    header, _, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    with pytest.raises(ValueError):
        p.write_segment(0, segs[0][:-1])
    with pytest.raises(ValueError):
        p.write_segment(header.segment_count, b"")


def test_finalize_partial_from_find_without_tree(tmp_path):
    header, stream, segs = sample()
    manifest_segs = -(-header.manifest_size // header.segment_size)
    p = SegmentStore(tmp_path).open(header)
    # Everything arrives out of order but the last manifest segment, so all of it is spooled.
    order = [i for i in range(len(segs)) if i != manifest_segs - 1] + [manifest_segs - 1]
    for i in order[:-1]:
        p.write_segment(i, segs[i])
    # Crash between "last segment durable" and "tree built": mark it done by hand.
    partial_dir = tmp_path / ".partial" / f"{header.transfer_id:016x}"
    (partial_dir / "spool").mkdir(exist_ok=True)
    (partial_dir / "spool" / f"seg-{manifest_segs - 1}.bin").write_bytes(segs[manifest_segs - 1])
    import json
    data = json.loads((partial_dir / "state.json").read_text())
    data["done"].append(manifest_segs - 1)
    (partial_dir / "state.json").write_text(json.dumps(data))
    found = SegmentStore(tmp_path).find(header.transfer_id)
    assert found.is_complete() and not (partial_dir / "tree").exists()
    assert found.finalize().sha256 == hashlib.sha256(stream).hexdigest()


# -- unreadable or corrupt partials are never deleted ---------------------------

def _partial_dir(root, header):
    return root / ".partial" / f"{header.transfer_id:016x}"


@pytest.fixture
def no_retry_delay(monkeypatch):
    import hdmi_transfer.adapters.segment_store as mod
    monkeypatch.setattr(mod, "_RETRY_DELAYS_S", (0.0, 0.0, 0.0, 0.0, 0.0))


def test_open_reraises_os_error_and_keeps_the_partial(tmp_path, monkeypatch, no_retry_delay):
    header, _, segs = sample()
    SegmentStore(tmp_path).open(header).write_segment(0, segs[0])
    real = Path.read_text

    def locked(self, *args, **kwargs):
        if self.name == "state.json":
            raise PermissionError(32, "The process cannot access the file")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    with pytest.raises(PermissionError):
        SegmentStore(tmp_path).open(header)
    with pytest.raises(PermissionError):
        SegmentStore(tmp_path).find(header.transfer_id)
    monkeypatch.undo()
    assert SegmentStore(tmp_path).open(header).done == {0}


def test_state_read_is_retried_on_sharing_violation(tmp_path, monkeypatch, no_retry_delay):
    header, _, segs = sample()
    SegmentStore(tmp_path).open(header).write_segment(0, segs[0])
    real = Path.read_text
    failures = [2]

    def flaky(self, *args, **kwargs):
        if self.name == "state.json" and failures[0]:
            failures[0] -= 1
            raise PermissionError(32, "sharing violation")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert SegmentStore(tmp_path).open(header).done == {0}


def test_corrupt_state_is_renamed_not_deleted(tmp_path):
    header, _, segs = sample()
    SegmentStore(tmp_path).open(header).write_segment(0, segs[0])
    partial_dir = _partial_dir(tmp_path, header)
    (partial_dir / "state.json").write_text("{not json")

    store = SegmentStore(tmp_path)
    assert store.find(header.transfer_id) is None  # read-only: nothing moved
    assert (partial_dir / "state.json").read_text() == "{not json"

    fresh = store.open(header)
    assert fresh.done == set()
    kept = [p for p in (tmp_path / ".partial").iterdir() if ".corrupt-" in p.name]
    assert len(kept) == 1 and kept[0].name.startswith(f"{header.transfer_id:016x}.corrupt-")
    assert (kept[0] / "state.json").read_text() == "{not json"
    assert (kept[0] / "spool" / "seg-0.bin").read_bytes() == segs[0]
    # The kept copy is not listed as a resumable transfer.
    assert [s.transfer_id for s in store.list()] == [f"{header.transfer_id:016x}"]


def test_out_of_range_done_index_is_renamed_not_deleted(tmp_path):
    import json
    header, _, segs = sample()
    SegmentStore(tmp_path).open(header).write_segment(0, segs[0])
    state_path = _partial_dir(tmp_path, header) / "state.json"
    data = json.loads(state_path.read_text())
    data["done"].append(header.segment_count + 5)
    state_path.write_text(json.dumps(data))

    store = SegmentStore(tmp_path)
    assert store.list() == []
    assert store.open(header).done == set()
    assert any(".corrupt-" in p.name for p in (tmp_path / ".partial").iterdir())


def test_directory_without_state_is_replaced(tmp_path):
    header, _, _ = sample()
    partial_dir = _partial_dir(tmp_path, header)
    (partial_dir / "spool").mkdir(parents=True)
    assert SegmentStore(tmp_path).open(header).done == set()
    assert (partial_dir / "state.json").exists() and not (partial_dir / "spool").exists()
    assert [p.name for p in (tmp_path / ".partial").iterdir()] == [partial_dir.name]


def test_state_replace_is_retried_on_sharing_violation(tmp_path, monkeypatch, no_retry_delay):
    header, _, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    real = os.replace
    failures = [3]

    def flaky(src, dst):
        if failures[0]:
            failures[0] -= 1
            raise PermissionError(5, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    p.write_segment(0, segs[0])
    assert failures[0] == 0 and SegmentStore(tmp_path).find(header.transfer_id).done == {0}


def test_state_replace_gives_up_after_retries(tmp_path, monkeypatch, no_retry_delay):
    header, _, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    calls = []

    def locked(src, dst):
        calls.append(src)
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(PermissionError):
        p.write_segment(0, segs[0])
    assert len(calls) == 6  # first try + 5 retries
    monkeypatch.undo()
    assert 0 not in p.done
    p.write_segment(0, segs[0])
    assert p.done == {0}


def test_place_open_is_retried_on_sharing_violation(tmp_path, monkeypatch, no_retry_delay):
    import builtins
    header, _, segs = sample()
    p = SegmentStore(tmp_path).open(header)
    manifest_segs = -(-header.manifest_size // header.segment_size)
    for i in range(manifest_segs):
        p.write_segment(i, segs[i])
    real = builtins.open
    failures = [2]

    def flaky(file, mode="r", *args, **kwargs):
        if mode == "r+b" and failures[0]:
            failures[0] -= 1
            raise PermissionError(32, "sharing violation")
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky)
    p.write_segment(len(segs) - 1, segs[-1])
    assert failures[0] == 0 and len(segs) - 1 in p.done


# -- stream offsets above 2**32 (no GBs are written) --------------------------------

BIG_A = 5 * 1024 ** 3 + 123  # a.bin: 5 GiB, so b.bin starts past 2**32
BIG_B = 10_000


def _big_layout(seg=4096):
    entries = [ManifestEntry("big/a.bin", "file", BIG_A, MTIME_MS),
               ManifestEntry("big/b.bin", "file", BIG_B, MTIME_MS)]
    manifest = encode_manifest(entries)
    total = len(manifest) + BIG_A + BIG_B
    header = TransferHeader(0xB16, total, len(manifest), seg, segment_count(total, seg), "big")
    return entries, manifest, header


def test_file_spans_beyond_4_gib():
    from hdmi_transfer.core.file_handling.stream_manifest import file_spans

    entries, manifest, header = _big_layout()
    m, seg = len(manifest), header.segment_size
    index = (m + BIG_A) // seg  # the segment where a.bin ends and b.bin starts
    start = index * seg
    assert start > 2 ** 32
    spans = file_spans(entries, m, start, start + seg)
    assert [(s.entry_index, s.file_offset, s.stream_offset, s.length) for s in spans] == [
        (0, start - m, start, m + BIG_A - start),
        (1, 0, m + BIG_A, start + seg - (m + BIG_A)),
    ]
    assert spans[0].file_offset > 2 ** 32
    last = header.segment_count - 1
    [tail] = file_spans(entries, m, last * seg, header.total_size)
    assert (tail.entry_index, tail.file_offset + tail.length) == (1, BIG_B)
    assert tail.stream_offset > 2 ** 32 and tail.file_offset > 0


def test_place_writes_at_offsets_beyond_4_gib(tmp_path, monkeypatch):
    import hdmi_transfer.adapters.segment_store as mod

    entries, manifest, header = _big_layout()
    m, seg = len(manifest), header.segment_size
    store = SegmentStore(tmp_path, free_space=lambda _p: 2 ** 50)
    p = store.open(header)
    p.write_segment(0, (manifest + bytes(seg))[:seg])  # the manifest: the tree is built
    tree = tmp_path / ".partial" / f"{header.transfer_id:016x}" / "tree" / "big"

    writes = []

    class Recorder:
        def __init__(self, path):
            self.path, self.pos = Path(path), 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def seek(self, pos):
            self.pos = pos

        def write(self, data):
            writes.append((self.path.name, self.pos, bytes(data)))

        def flush(self):
            pass

        def fileno(self):
            return -1

    monkeypatch.setattr(mod, "open", lambda path, mode="r", *a, **k: Recorder(path)
                        if mode == "r+b" else open(path, mode, *a, **k), raising=False)
    monkeypatch.setattr(mod.os, "fsync", lambda _fd: None)
    index = (m + BIG_A) // seg
    start = index * seg
    content = bytes((i * 7) & 0xFF for i in range(seg))
    p.write_segment(index, content)
    split = m + BIG_A - start
    assert writes == [("a.bin", start - m, content[:split]), ("b.bin", 0, content[split:])]
    assert writes[0][1] > 2 ** 32
    assert index in p.done
    assert (tree / "a.bin").stat().st_size < seg  # nothing near 5 GiB was written


def test_single_segment_manifest_goes_straight_to_tree_and_recovers_after_interruption(tmp_path, monkeypatch):
    header, _, segs = build({"data.bin": b"x" * 2048}, seg=1024)
    partial = SegmentStore(tmp_path).open(header)
    assert header.manifest_size < header.segment_size
    with monkeypatch.context() as patch:
        def fail_commit(*args):
            raise OSError("interrupted state write")

        patch.setattr(partial, "_save_state", fail_commit)
        with pytest.raises(OSError, match="interrupted"):
            partial.write_segment(0, segs[0])
    assert not partial.done
    assert not partial._spool.exists()
    assert (partial._tree / "data.bin").exists()
    reopened = SegmentStore(tmp_path).open(header)
    assert not reopened.done
    for i, segment in enumerate(segs):
        reopened.write_segment(i, segment)
    assert reopened.finalize().sha256 == hashlib.sha256(b"x" * 2048).hexdigest()


def test_large_file_hash_reads_final_disk_contents_and_keeps_folder_order(tmp_path, monkeypatch):
    import hdmi_transfer.adapters.segment_store as store

    monkeypatch.setattr(store, "_HASH_CHUNK", 128)
    files = {"dir/a": os.urandom(4099), "dir/b": os.urandom(5127), "dir/c": b"end"}
    header, stream, segs = build(files, seg=1000)
    partial = SegmentStore(tmp_path).open(header)
    for i in reversed(range(len(segs))):
        partial.write_segment(i, segs[i])
    altered = b"abc" + files["dir/a"][3:]
    (partial._tree / "dir/a").write_bytes(altered)
    result = partial.finalize()
    assert result.sha256 == hashlib.sha256(stream.replace(files["dir/a"], altered)).hexdigest()


def test_hash_read_ahead_checks_truncation_growth_and_worker_errors():
    import io

    from hdmi_transfer.adapters.segment_store import _hash_large_file

    for size in (1, 3):
        with pytest.raises(OSError):
            _hash_large_file(io.BytesIO(b"ab"), hashlib.sha256(), size)

    class FailedDigest:
        def update(self, block):
            raise ValueError("hash failed")

    with pytest.raises(ValueError, match="hash failed"):
        _hash_large_file(io.BytesIO(b"abc"), FailedDigest(), 3)
