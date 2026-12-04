# Segmented Fountain Transfers with Resume — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Send files and folders of any size over HDMI as independently Fountain-encoded segments that the receiver persists to disk, so a transfer resumes after any interruption, automatically when linked and from a typed segment number when offline.

**Architecture:** A new protocol v3 (`segmented`) carries a byte stream `[manifest][file bytes...]` cut into 32 MiB segments. Each segment is wrapped with its length and SHA-256 and Fountain-encoded with the existing PRNG and Robust Soliton code. In Python, pure codecs live in `core/`, a `SegmentedReceive` state machine lives in `application/` behind a `SegmentStorePort`, and the disk store lives in `adapters/`. The browser sender gets a pure `segments.js` asset for the stream and frame builders, and `app.js` drives it.

**Tech Stack:** Python 3.11 (numpy, Flask, sqlite3, pytest, hypothesis), browser JavaScript (no build step; assets inlined by `tools/build_sender_html.py`), Node for JS↔Python contract tests, Selenium headless Chrome for browser tests.

**Spec:** `docs/superpowers/specs/2026-12-04-segmented-fountain-resume-design.md` — read it first. This plan does not repeat its rationale.

## Global Constraints

- Big-endian for every multi-byte field.
- `segmented_magic` = `0x5E67`, added to `src/core/constants.json` as `"segmented_magic": 24167`.
- Frame kinds: `1` = data, `2` = header.
- Data frame pre-CRC header: `>HBQIIIIH` = magic, kind, transfer_id (u64), segment_index, segment_count, segment_size, seed, K → 29 bytes, then CRC32 (4 bytes) → header 33 bytes, then payload.
- Header frame: `>HBQQIIIH` = magic, kind, transfer_id, total_size (u64), manifest_size (u32), segment_size, segment_count, name_len, then name UTF-8 (≤ 1024 bytes), then CRC32 over everything before it.
- CRC32 (zlib) covers the pre-CRC header plus the payload (data) or the name (header), like v1/v2.
- Segment wrap: `[content_length u32][SHA-256(content) 32 bytes][content]` (36-byte prefix); `K = ceil(len(wrapped) / payload_size)`, chunks zero-padded.
- Default segment size `32 * 1024 * 1024`, lowered so `K ≤ 60000`: `segment_size = min(32 MiB, 60000 * payload_size - 36)`.
- `transfer_id = int.from_bytes(sha256(manifest_bytes + sha256(segment_0_content)).digest()[:8], "big")`. `segment_0_content` = stream bytes `[0, min(segment_size, total_size))`. In APIs and UI it is shown as 16 lowercase hex chars.
- Manifest: `[version u8 = 1][entry_count u32]` + per entry `[type u8: 1 file, 2 empty folder][path_len u16][path UTF-8, "/" separated][size u64][last_modified u64 ms]`, sorted by UTF-8 path bytes. Folder entries have size 0.
- Sender: one header frame as the first frame of each segment and then once every 60 frames.
- Receiver output layout: `<output>/.partial/<transfer_id hex>/{state.json, manifest.bin, tree/, spool/}`.
- API indices are 0-based. The UI shows segment numbers 1-based.
- Old formats keep decoding (Sequential, Fountain v1/v2). "Find best settings" trials and preflight stay on v2/Sequential.
- No AI attribution in commits, PRs or files.
- Regenerate `sender.html` with `python tools/build_sender_html.py` after any sender asset change; `tests/test_sender_html_magic.py::test_sender_html_matches_generated_output` must pass.
- Base: this branch starts from `main` before PR #28. Rebase onto `main` once #28 is merged (Task 11 removes its 4 GB refusal for Fountain).

## Review Focus

1. A completed transfer keeps arriving (offline sender looping, auto-receive re-armed): the receiver ignores it and shows "Already received: <name>". No second copy, no new partial. → Task 6 and Task 7 tests.
2. Receiver killed between writing a segment and updating `state.json`: after restart the segment is re-received and the final output is byte-identical. → Task 4 test.
3. Manifest path that is absolute, has `..`, a drive letter, a reserved Windows name (`CON`, `nul.txt`) or `<>:"|?*`: the whole transfer is rejected and nothing is created outside `tree/`. → Task 2 and Task 4 tests.
4. Offline resume starting at segment N > 0 with no partial on the receiver: segments decoded before the manifest is complete are spooled, then placed. The output is correct. → Task 4 and Task 5 tests.
5. Edge layouts: a 1-byte file, zero-byte files, empty folders, a file ending exactly on a segment boundary, a short last segment. The receiver rebuilds them exactly. → Task 2 (ranges) and Task 7 (end-to-end) tests.

---

### Task 1: Protocol constants for v3

**Files:**
- Modify: `src/core/constants.json`, `src/domain/models.py`, `src/domain/protocol_manifest.py`, `src/interfaces/browser_sender/__init__.py` (`render_protocol_javascript`)
- Regenerate: `src/interfaces/browser_sender/protocol.generated.js`, `sender.html`
- Test: `tests/test_protocol_manifest.py`, `tests/test_sender_html_magic.py`

**Interfaces:**
- Produces: `SegmentedSpec(magic: int, data_header_pre_crc: int = 29, data_header_size: int = 33, header_frame_pre_crc: int = 33, kind_data: int = 1, kind_header: int = 2, default_segment_size: int = 33554432, max_chunks: int = 60000, header_interval_frames: int = 60)` on `ProtocolManifest.segmented`. JS constants `SEGMENTED_MAGIC`, `SEG_DATA_HEADER_PRE_CRC`, `SEG_DATA_HEADER_LEN`, `SEG_HEADER_FRAME_PRE_CRC`, `SEG_KIND_DATA`, `SEG_KIND_HEADER`, `SEG_DEFAULT_SEGMENT_SIZE`, `SEG_MAX_CHUNKS`, `SEG_HEADER_INTERVAL_FRAMES`, `SEG_WRAP_PREFIX_LEN = 36`.

- [ ] **Step 1: Write failing tests**

```python
def test_manifest_exposes_segmented_spec():
    seg = get_protocol_manifest().segmented
    assert seg.magic == 0x5E67
    assert (seg.data_header_pre_crc, seg.data_header_size) == (29, 33)
    assert seg.header_frame_pre_crc == struct.calcsize(">HBQQIIIH")
    assert seg.default_segment_size == 32 * 1024 * 1024
    assert seg.max_chunks == 60000

def test_sender_html_exposes_segmented_constants():
    text = (ROOT / "sender.html").read_text(encoding="utf-8")
    assert "const SEGMENTED_MAGIC = 0x5E67;" in text
    assert "const SEG_DATA_HEADER_LEN = 33;" in text
```

- [ ] **Step 2:** Run `python -m pytest tests/test_protocol_manifest.py tests/test_sender_html_magic.py -q`. Expected: FAIL (`segmented` attribute missing).
- [ ] **Step 3:** Add `segmented_magic` to `constants.json`, the `SegmentedSpec` frozen dataclass in `models.py`, populate it in `get_protocol_manifest()`, and emit the JS constants in `render_protocol_javascript()` after the Fountain block.
- [ ] **Step 4:** Run `python tools/build_sender_html.py`, then the Step 2 command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(protocol): add segmented v3 constants`.

---

### Task 2: Stream manifest and path safety

**Files:**
- Create: `src/core/file_handling/stream_manifest.py`
- Test: `tests/test_stream_manifest.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ManifestEntry: path: str; kind: Literal["file", "dir"]; size: int; last_modified_ms: int`
  - `encode_manifest(entries: Iterable[ManifestEntry]) -> bytes`: sorts by UTF-8 path bytes.
  - `decode_manifest(data: bytes) -> list[ManifestEntry]`: raises `ManifestError` on bad version, truncation or trailing bytes, and validates every path.
  - `class UnsafePathError(ManifestError)`
  - `validate_manifest_path(path: str) -> str`: returns the path normalized to "/" or raises `UnsafePathError`.
  - `@dataclass(frozen=True) class FileSpan: entry_index: int; file_offset: int; stream_offset: int; length: int`
  - `file_spans(entries: Sequence[ManifestEntry], manifest_size: int, start: int, end: int) -> list[FileSpan]`: the parts of files covered by stream range `[start, end)`; the manifest region and dir entries produce no spans.
  - `stream_size(entries, manifest_size) -> int`

- [ ] **Step 1: Write failing tests**

```python
def test_roundtrip_sorted_by_utf8_bytes():
    entries = [ManifestEntry("b/é.txt", "file", 3, 1), ManifestEntry("b/a.txt", "file", 0, 2),
               ManifestEntry("b/empty", "dir", 0, 0)]
    assert [e.path for e in decode_manifest(encode_manifest(entries))] == ["b/a.txt", "b/empty", "b/é.txt"]

@pytest.mark.parametrize("bad", ["/etc/x", "a/../b", "..", "C:/x", "c:x", "\\\\srv\\x", "a\\..\\b",
                                 "CON", "dir/nul.txt", "a/b?", "a/<b>", "", "a//b", "a/./b"])
def test_unsafe_paths_rejected(bad):
    with pytest.raises(UnsafePathError):
        validate_manifest_path(bad)

def test_decode_rejects_unsafe_entry():
    data = encode_manifest([ManifestEntry("ok.txt", "file", 1, 0)]).replace(b"ok.txt", b"../xx")
    with pytest.raises(UnsafePathError):
        decode_manifest(data)

def test_spans_cross_file_and_segment_boundaries():
    entries = [ManifestEntry("d/a", "file", 5, 0), ManifestEntry("d/b", "file", 0, 0),
               ManifestEntry("d/c", "file", 4, 0)]
    m = 10
    assert file_spans(entries, m, 0, 12) == [FileSpan(0, 0, 10, 2)]
    assert file_spans(entries, m, 12, 17) == [FileSpan(0, 2, 12, 3), FileSpan(2, 0, 15, 2)]
    assert file_spans(entries, m, 17, 19) == [FileSpan(2, 2, 17, 2)]
    assert stream_size(entries, m) == 19
```

Add a hypothesis test: for random entry sizes and random cut points, the spans of consecutive ranges tile every file exactly once.

- [ ] **Step 2:** Run `python -m pytest tests/test_stream_manifest.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the module. Path rules: non-empty; no leading `/` or `\`; no `:` anywhere; components split on `/` and `\` must not be empty, `.` or `..`; no `<>:"|?*` or control chars; component stem (before the first `.`, case-insensitive) is not in `CON PRN AUX NUL COM1-9 LPT1-9`; no trailing dot or space in a component; UTF-8 path ≤ 1024 bytes.
- [ ] **Step 4:** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(core): stream manifest with path validation`.

---

### Task 3: v3 frame codec, segment wrap and Python encoder

**Files:**
- Create: `src/core/protocols/segmented.py`
- Modify: `src/core/protocols/base.py` (add field `segmented: "SegmentedFrame | None" = None` to `FrameResult`), `src/core/protocols/__init__.py` (register `"segmented"` in `get_protocol`)
- Test: `tests/test_segmented_protocol.py`

**Interfaces:**
- Consumes: Task 1 constants, `core.prng.choose_indices`, `core.protocols.encoding.bytes_to_pixels / pixels_to_bytes`.
- Produces:
  - `@dataclass(frozen=True) class TransferHeader: transfer_id: int; total_size: int; manifest_size: int; segment_size: int; segment_count: int; name: str`
  - `@dataclass(frozen=True) class DataFrameHeader: transfer_id: int; segment_index: int; segment_count: int; segment_size: int; seed: int; k: int`
  - `@dataclass(frozen=True) class SegmentedFrame: kind: Literal["data", "header"]; data: DataFrameHeader | None; header: TransferHeader | None; payload: bytes`
  - `encode_data_frame_bytes(h: DataFrameHeader, payload: bytes, frame_size: int) -> bytes`
  - `encode_header_frame_bytes(h: TransferHeader, frame_size: int) -> bytes`
  - `parse_frame_bytes(raw: bytes, payload_size: int) -> SegmentedFrame | None`: None on wrong magic, wrong kind, bad CRC or bad lengths; `payload` = exactly `payload_size` bytes for data frames.
  - `wrap_segment(content: bytes) -> bytes`, `unwrap_segment(wrapped: bytes) -> bytes | None` (None if the SHA-256 or the length is wrong)
  - `plan_segment_size(payload_size: int) -> int`, `segment_count(total_size: int, segment_size: int) -> int` (≥ 1)
  - `compute_transfer_id(manifest: bytes, segment0_content: bytes) -> int`
  - `segment_k(content_length: int, payload_size: int) -> int`
  - `build_droplet(chunks: Sequence[bytes], seed: int) -> bytes` (XOR of `choose_indices(seed, len(chunks))`)
  - `class SegmentedProtocol(EncodingProtocol)`: `name == "segmented"`, `payload_size` property = `bytes_per_frame - 33`, `encode_frame(data, frame_index, total_frames, *, frame: bytes)` renders already-built frame bytes to pixels like `FountainProtocol.encode_frame`, and `decode_frame(grid) -> FrameResult` with `is_valid=True` and `segmented` set when `parse_frame_bytes` succeeds.
  - `class SegmentedStreamEncoder` (tests and the Task 7 loopback): `__init__(self, stream: bytes, name: str, payload_size: int, segment_size: int | None = None)`, properties `header: TransferHeader`, `segment_count`, `k(index) -> int`, and `iter_segment_frames(index: int, count: int, frame_size: int, first_seed: int = 1) -> Iterator[bytes]`, which yields a header frame first and then one every 60 frames.

- [ ] **Step 1: Write failing tests**

```python
def test_data_frame_roundtrip_and_crc():
    h = DataFrameHeader(transfer_id=0x0123456789ABCDEF, segment_index=7, segment_count=288,
                        segment_size=33554432, seed=42, k=1382)
    raw = encode_data_frame_bytes(h, b"\x05" * 100, frame_size=133)
    frame = parse_frame_bytes(raw, payload_size=100)
    assert frame.kind == "data" and frame.data == h and frame.payload == b"\x05" * 100
    corrupted = raw[:40] + bytes([raw[40] ^ 1]) + raw[41:]
    assert parse_frame_bytes(corrupted, payload_size=100) is None

def test_header_frame_roundtrip_utf8_name_and_u64_size():
    h = TransferHeader(1, 9 * 1024**3, 120, 33554432, 288, "Vidéos")
    assert parse_frame_bytes(encode_header_frame_bytes(h, 24300), 24267).header == h

def test_wrap_detects_corruption():
    w = wrap_segment(b"abc")
    assert unwrap_segment(w + b"\0" * 10) == b"abc"
    assert unwrap_segment(w[:-1] + b"x") is None

def test_plan_segment_size():
    assert plan_segment_size(24267) == 32 * 1024 * 1024
    assert plan_segment_size(100) == 60000 * 100 - 36

def test_fountain_frames_decode_back_to_segment():
    stream = os.urandom(3 * 4096 + 17)
    enc = SegmentedStreamEncoder(stream, "x.bin", payload_size=512, segment_size=4096)
    assert enc.segment_count == 4
    # every segment decodes with FountainDecoder from 2*K frames and unwraps to the right slice
```

Also add: `decode_frame` on a grid built by `encode_frame` returns `FrameResult.segmented` for bpc 1, 2 and 3, and v2 `FountainProtocol.decode_frame` returns `is_valid=False` on a v3 grid (and the reverse).

- [ ] **Step 2:** Run `python -m pytest tests/test_segmented_protocol.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `segmented.py` and the `FrameResult` field.
- [ ] **Step 4:** Run the Step 2 command, then `python -m pytest tests/test_fountain.py tests/test_protocol_manifest.py tests/contracts -q`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(protocol): segmented v3 frame codec and encoder`.

---

### Task 4: Disk segment store

**Files:**
- Create: `src/adapters/segment_store.py`
- Test: `tests/test_segment_store.py`

**Interfaces:**
- Consumes: Task 2 (`decode_manifest`, `file_spans`, `UnsafePathError`), Task 3 (`TransferHeader`).
- Produces (implements `SegmentStorePort` from Task 5; same method names):
  - `class SegmentStore: __init__(self, output_dir: str | Path, *, free_space: Callable[[Path], int] = default)`
    - `open(self, header: TransferHeader) -> PartialTransfer`: returns the existing partial if ids and all header fields match. Raises `TransferMismatchError` if the id matches but a field differs. Raises `InsufficientSpaceError(needed, available)` when creating a new one and `free_space < total_size`.
    - `find(self, transfer_id: int) -> PartialTransfer | None`, `list(self) -> list[PartialSummary]`, `delete(self, transfer_id: int) -> bool`
  - `class PartialTransfer`: `header`, `done: frozenset[int]`, `write_segment(index: int, content: bytes) -> None`, `is_complete() -> bool`, `next_missing() -> int | None`, `missing_ranges() -> list[tuple[int, int]]` (inclusive), `finalize() -> FinalizedTransfer`
  - `@dataclass class PartialSummary: transfer_id: str; name: str; total_size: int; segment_count: int; segments_done: int; next_missing_segment: int | None; updated_at: float`
  - `@dataclass class FinalizedTransfer: save_path: str; name: str; size: int; sha256: str; is_folder: bool; file_count: int`
- Behavior:
  - `write_segment` while the manifest is incomplete writes `spool/seg-<index>.bin`. Once every segment covering `[0, manifest_size)` is done, it reads the manifest (`decode_manifest`), saves `manifest.bin`, creates empty files and folders in `tree/`, and places all spooled segments.
  - Writes use `file_spans`, an fsync, then `state.json` updated through a temp file and `os.replace`.
  - An `UnsafePathError` deletes the partial and re-raises.
  - `finalize()` streams a SHA-256 over the whole stream (the manifest bytes + files in order), restores `last_modified` with `os.utime`, and moves the single file or root folder into `output_dir` with ` (1)`, ` (2)`… suffixes when the name exists. Then it removes `.partial/<id>`.
  - The single-file case: the manifest has one file entry and no folder entries; the result is that file.

- [ ] **Step 1: Write failing tests** (all use `tmp_path` and a `SegmentedStreamEncoder`-free helper that builds the stream bytes and the header):

```python
def test_resume_after_reopen(tmp_path): ...            # write segs 0,2; new SegmentStore; open() -> done == {0, 2}
def test_crash_between_write_and_state(tmp_path): ...  # monkeypatch os.replace to raise on seg 1; reopen; seg 1 missing; rewrite; finalize bytes == source
def test_segments_before_manifest_are_spooled(tmp_path): ...  # write seg 3 first, then 0..2; folder tree matches source
def test_folder_tree_exact(tmp_path): ...              # 1-byte file, zero-byte file, empty dir, file ending on a segment boundary
def test_unsafe_manifest_rejects_and_cleans(tmp_path): ...    # path "../evil": UnsafePathError, no file outside tmp_path/out, partial removed
def test_insufficient_space(tmp_path): ...             # free_space=lambda p: 10 -> InsufficientSpaceError, nothing created
def test_mismatch_same_id(tmp_path): ...               # same id, different total_size -> TransferMismatchError
def test_finalize_duplicate_name(tmp_path): ...        # existing out/photos -> result out/photos (1); sha256 matches hashlib over the stream
def test_missing_ranges(tmp_path): ...                 # done {0,1,4} of 7 -> [(2,3),(5,6)], next_missing == 2
```

- [ ] **Step 2:** Run `python -m pytest tests/test_segment_store.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `segment_store.py`.
- [ ] **Step 4:** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(receiver): persistent segment store`.

---

### Task 5: Segmented receive state machine in `ReceiveSession`

**Files:**
- Create: `src/application/segmented_receive.py`
- Modify: `src/application/receive_session.py`
- Test: `tests/test_segmented_receive.py`, `tests/test_receive_session.py` (regression)

**Interfaces:**
- Consumes: Task 3 (`SegmentedFrame`, `unwrap_segment`, `SegmentedProtocol`), `FountainDecoder`.
- Produces:
  - `class SegmentStorePort(Protocol)`: `open`, `find` and the `PartialTransfer` methods used here (`done`, `write_segment`, `is_complete`, `next_missing`, `finalize`).
  - `class SegmentedReceive: __init__(self, store: SegmentStorePort, *, is_completed: Callable[[int], bool] = lambda _id: False, progress_due: Callable[[bool], bool])` and `feed(self, frame: SegmentedFrame) -> list[ReceiveEvent]`.
  - `ReceiveSession.__init__(..., segment_store: SegmentStorePort | None = None, is_transfer_completed: Callable[[int], bool] | None = None)`. In modes `"fountain"` and `"auto"`, `feed_sampled_grid` tries `SegmentedProtocol.decode_frame` first. `feed_frame_result("segmented", result)` is accepted when `mode in {"fountain", "auto"}`, and `detected_protocol` becomes `"segmented"`. With `segment_store=None`, segmented frames are ignored.
- Event data (keys the worker, UI and API rely on):
  - status `receiving`: `protocol="segmented"`, `transfer_id` (hex), `name`, `total_size`, `segment_count`, `segments_done`, `next_missing_segment`.
  - status `already_received`: `transfer_id`, `name`, `message="Already received: <name>"`.
  - status `error`: `message` (insufficient space, unsafe path, mismatch), `transfer_id`.
  - progress: the receiving keys plus `decoded_indices` (sorted done segment indices), `total_chunks` (= `segment_count`), `current_segment`, `current_segment_percent` (0–100 from the decoder's resolved chunks), `percent` (segments_done / segment_count × 100).
  - complete: `segmented=True`, `protocol="segmented"`, `filename` (= name), `size`, `sha256`, `sha256_ok=True`, `save_path`, `is_folder`, `file_count`, `transfer_id`, `duration_s`, `speed_mbps`. No `file_content`.
- Behavior:
  - At most 2 live `FountainDecoder`s, keyed by segment index; a third evicts the oldest.
  - Frames for done segments are counted and dropped.
  - Data frames seen before any header frame for that id are decoded in memory and written once the header arrives (at most 2 segments held).
  - A segment whose `unwrap_segment` returns None resets that segment's decoder.
  - The first header of an id where `is_completed(id)` is true emits `already_received` once and ignores that id afterwards.

- [ ] **Step 1: Write failing tests** with an in-memory fake store implementing `SegmentStorePort`, fed frames from `SegmentedStreamEncoder` via `parse_frame_bytes`:

```python
def test_full_transfer_emits_complete_with_store_result(): ...
def test_done_segments_are_skipped_on_resume(): ...        # fake store pre-populated with {0, 1}; decoders never created for them
def test_data_before_header_is_held_then_written(): ...
def test_completed_id_is_ignored(): ...                    # is_completed=lambda i: True -> one already_received, no store.open
def test_corrupt_segment_resets_decoder(): ...             # flip a payload byte in all frames of seg 1 -> no write for seg 1
def test_session_detects_segmented_in_fountain_and_auto_modes(): ...
def test_session_without_store_ignores_segmented(): ...
```

- [ ] **Step 2:** Run `python -m pytest tests/test_segmented_receive.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `segmented_receive.py` and wire it into `ReceiveSession`.
- [ ] **Step 4:** Run `python -m pytest tests/test_segmented_receive.py tests/test_receive_session.py tests/test_receive_session_stats.py tests/contracts -q`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(receiver): segmented receive state machine`.

---

### Task 6: History knows completed transfers

**Files:**
- Modify: `src/adapters/history_store.py`, `src/interfaces/web/routes_history.py`
- Test: `tests/test_history_store.py`, `tests/test_web_history_api.py`

**Interfaces:**
- Produces:
  - A `transfer_id TEXT` column, added to `_SCHEMA` and migrated on connect (`ALTER TABLE transfers ADD COLUMN transfer_id TEXT` when `PRAGMA table_info` lacks it).
  - `record_received` stores `data.get("transfer_id")`. `list()` returns `transfer_id`.
  - `HistoryStore.is_completed_transfer(transfer_id: int) -> bool` (a row with that hex id and `success = 1`).
  - `HistoryStore.forget_transfer(entry_id: int) -> bool` sets `transfer_id = NULL`.
  - `POST /api/history/<int:entry_id>/receive-again` → `{"ok": true}` or 404.

- [ ] **Step 1: Write failing tests**

```python
def test_completed_transfer_lookup_and_forget(tmp_path):
    store = HistoryStore(tmp_path / "h.db")
    row = store.record_received({"filename": "a", "sha256_ok": True, "transfer_id": "00000000000000ff"})
    assert store.is_completed_transfer(0xFF)
    assert store.forget_transfer(row)
    assert not store.is_completed_transfer(0xFF)

def test_old_database_is_migrated(tmp_path): ...   # create a table with the old schema, then record with transfer_id
def test_receive_again_endpoint(client): ...       # 200 then is_completed_transfer False; unknown id -> 404
```

- [ ] **Step 2:** Run `python -m pytest tests/test_history_store.py tests/test_web_history_api.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(history): remember completed transfer ids`.

---

### Task 7: Worker and CLI integration, end-to-end resume

**Files:**
- Modify: `src/adapters/receive_worker.py` (`__init__`, `_finish_file`, `_run_fountain`, `_run_auto`, `get_runtime_state` / `_mirror_runtime_state`), `src/interfaces/web/routes_receive.py` (`_start_worker`: pass the store and the history predicate), `src/interfaces/cli/receive.py` (`_receive_with_session`, `_run_receiver_worker`)
- Test: `tests/test_receiver_worker_segmented.py`, `tests/test_loopback.py`

**Interfaces:**
- Consumes: Tasks 4–6.
- Produces:
  - `ReceiverWorker.__init__(..., segment_store: SegmentStore | None = None, is_transfer_completed: Callable[[int], bool] | None = None)`. When `None`, the worker builds `SegmentStore(output_dir)` itself.
  - `_finish_file` with `data.get("segmented")` skips `write_output` and the in-memory SHA. It sets `completed_identity = (filename, size, sha256)`. For files it keeps `download_url`; for folders it omits it. It still records history and notifies.
  - The runtime state mirrored from segmented events adds `transfer_id`, `segment_count`, `segments_done`, `next_missing_segment`, `current_segment`, `current_segment_percent`, so `GET /api/receive/status` exposes them.
  - `trial=True` workers pass no segment store.
  - The CLI receiver passes `SegmentStore(args.output)` and `HistoryStore().is_completed_transfer`.

- [ ] **Step 1: Write failing tests**

```python
def test_loopback_segmented_folder_with_interruption(tmp_path):
    # Build a folder stream (1-byte file, empty dir, two files), encode with SegmentedStreamEncoder,
    # render with SegmentedProtocol.encode_frame, feed grids to a ReceiveSession(segment_store=SegmentStore(out)).
    # Stop after segment 1, drop the session, start a new one, feed segments 1.. -> output tree equals the source.

def test_worker_finish_segmented_skips_write_output(tmp_path, monkeypatch): ...
def test_worker_publishes_already_received(tmp_path): ...   # is_transfer_completed=lambda i: True
def test_status_exposes_segment_fields(app_client): ...
```

- [ ] **Step 2:** Run `python -m pytest tests/test_receiver_worker_segmented.py tests/test_loopback.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `python -m pytest -m "not hardware" -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `feat(receiver): persist and resume segmented transfers`.

---

### Task 8: Receiver API for partial transfers

**Files:**
- Create: `src/interfaces/web/routes_transfers.py` (registered in `app_factory.py` next to the other routes)
- Test: `tests/test_web_transfers_api.py`

**Interfaces:**
- Consumes: `SegmentStore(app.config["OUTPUT_DIR"])`.
- Produces:
  - `GET /api/receive/transfers` → `[PartialSummary as dict]`, newest `updated_at` first.
  - `GET /api/receive/transfers/<id>` (16 hex chars) → summary plus `missing_segments: [[start, end], ...]`. 404 `{"error": "unknown transfer"}` when unknown. 400 when the id is not 16 hex chars.
  - `DELETE /api/receive/transfers/<id>` → `{"ok": true}` or 404. 409 if that transfer is the active worker's current one.
  - Same CORS headers as the existing `/api/receive/*` routes the sender calls.

- [ ] **Step 1: Write failing tests:** a list with two partials; detail with ranges; 404; 400 on `"xyz"`; delete then 404; 409 while active.
- [ ] **Step 2:** Run `python -m pytest tests/test_web_transfers_api.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(api): partial transfer endpoints`.

---

### Task 9: Receiver UI

**Files:**
- Modify: `src/web/static/receiver.html`, the history page template/script served at `/history` (find it from `app_factory.py`)
- Test: `tests/browser/test_receiver_segments.py` (Selenium, `--browser`), `tests/test_web_static_defaults.py` (presence checks)

**Interfaces:**
- Consumes: the Task 5 event keys, the Task 8 endpoints, and the Task 6 receive-again endpoint.
- Copy (exact):
  - Progress line: `Segment {current+1} / {segment_count} · {segments_done} done`
  - Resume hint, large: `If the transfer stops: resume at segment {next_missing_segment+1}`
  - Already received: `Already received: {name}`
  - List title: `Partial transfers`. Row: name, size, `{segments_done}/{segment_count} segments`, `Resume at segment {n}`, date, `Delete` (with a `confirm()` naming the transfer).
  - History row action for entries with a `transfer_id`: `Receive again`.
- The existing segment grid reuses `updateGrid(decoded_indices, total_chunks)`.

- [ ] **Step 1: Write failing browser tests:** with a stubbed `/api/receive/events` stream (the same technique existing receiver tests use, or a served fixture), the resume hint shows `resume at segment 3`; the partial list renders a row from a stubbed `/api/receive/transfers` and Delete calls `DELETE`.
- [ ] **Step 2:** Run `python -m pytest tests/browser/test_receiver_segments.py --browser -q`. Expected: FAIL.
- [ ] **Step 3:** Implement within the existing receiver styles.
- [ ] **Step 4:** Run the Step 2 command. Expected: PASS. Take a screenshot of the receiving state for the PR.
- [ ] **Step 5:** Commit: `feat(ui): segment progress, resume hint and partial transfers`.

---

### Task 10: Sender stream and frame builders (`segments.js`)

**Files:**
- Create: `src/interfaces/browser_sender/segments.js`
- Modify: `src/interfaces/browser_sender/__init__.py` (`render_sender_script_body`: insert `segments.js` after `archive.js`), `pyproject.toml` package data if needed
- Test: `tests/test_segments_js_contract.py` (Node; skip when `node` is missing, like `tests/test_preflight.py`)

**Interfaces:**
- Consumes: the Task 1 JS constants, and `crc32`, `computeSHA256`, `createPRNG`, `robustSolitonCdf`, `sampleDegree` from `app.js`. The contract test concatenates `protocol.generated.js`, the needed `app.js` functions (extracted like `test_preflight.py` does) and `segments.js`.
- Produces (top-level functions, no DOM access):
  - `buildStreamManifest(items)`, where `items = [{ path, file?: File|Blob, isDir?: bool, lastModified?: number }]` → `{ bytes: Uint8Array, entries: [{ path, kind, size, lastModified, file, offset }], manifestSize, totalSize, rootName }`. `rootName`: the single file's name, the common first path component of a folder, or `"files"`.
  - `planSegmentSize(payloadSize) -> number`, `segmentCount(totalSize, segmentSize) -> number`
  - `async readStreamRange(stream, start, end) -> Uint8Array`, reading only the covered `file.slice()` ranges.
  - `wrapSegment(content: Uint8Array, sha256: Uint8Array) -> Uint8Array`, `segmentChunks(wrapped, payloadSize) -> { K, chunks }`
  - `async computeTransferId(manifestBytes, segment0Sha) -> { id: bigint, hex: string }`
  - `buildSegmentedDroplet(chunks, seed) -> Uint8Array` (uses its own cdf for `chunks.length`)
  - `buildSegmentedDataFrame(frameSize, { transferId, segmentIndex, segmentCount, segmentSize, seed, K }, payload) -> Uint8Array`
  - `buildSegmentedHeaderFrame(frameSize, { transferId, totalSize, manifestSize, segmentSize, segmentCount, name }) -> Uint8Array`

- [ ] **Step 1: Write the failing contract test.** For a fixed folder layout (paths with `é`, a zero-byte file, an empty dir) and fixed bytes and dates, Node and Python must produce identical:
  - manifest bytes (`buildStreamManifest` vs `encode_manifest`);
  - transfer id hex (vs `compute_transfer_id`);
  - the first 5 data frames of segment 0 and of the last segment, plus the header frame, at `payload_size = 512`, `segment_size = 4096` (`buildSegmentedDataFrame(buildSegmentedDroplet(...))` vs `SegmentedStreamEncoder.iter_segment_frames`). Compare SHA-256 of each frame.
- [ ] **Step 2:** Run `python -m pytest tests/test_segments_js_contract.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `segments.js` (64-bit fields with `DataView.setBigUint64`; UTF-8 byte-order sort with `TextEncoder` bytes compared lexicographically).
- [ ] **Step 4:** Run `python tools/build_sender_html.py`, then the Step 2 command and `tests/test_sender_html_magic.py`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(sender): segmented stream and frame builders`.

---

### Task 11: Sender integration: streaming, resume start point, UI

**Files:**
- Modify: `src/interfaces/browser_sender/app.js`, `src/interfaces/browser_sender/template.html`
- Regenerate: `sender.html`
- Test: `tests/browser/test_sender_segmented.py` (new), `tests/browser/test_sender_folder.py` (update: in Fountain mode a folder is no longer zipped; keep the zip assertions under Sequential mode)

**Interfaces:**
- Consumes: Task 10 functions; receiver `GET /api/receive/transfers/<id>` (Task 8); status fields (Task 7).
- Produces (state and behavior in `app.js`):
  - New `state.stream` (from `buildStreamManifest`), `state.transfer` (`{ id, hex, segmentSize, segmentCount, header }`), `state.segQueue` (the segment indices to send, in order), `state.seg` (`{ index, K, chunks, cdf, sent, target }`) and `state.nextSegPromise` (prefetch).
  - File selection in Fountain mode (`handleFile`, `handleFileList`, `handleDrop`) builds `state.stream` from `File` objects without reading them. Folder items come from `zipArchive.fromFileList` / `zipArchive.collectDropped` entry lists, which already carry `path`, `file` and `lastModified`. Then it reads segment 0 only, to compute its SHA and `transfer_id`. In Sequential mode the current zip/`applyLoadedBytes` path is unchanged.
  - The 4 GB refusal (PR #28) applies only to Sequential. The Fountain chunk-limit check is removed for v3.
  - `startSending` with a v3 stream:
    - Linked: `GET /api/receive/transfers/<hex>`. On 200 the queue is the missing segments, with any segment covering the manifest put first if missing. On 404 it is all segments.
    - Offline: the queue is the manifest segments, then `startSegment-1 .. segmentCount-1`, then `0 .. startSegment-2`, looping until stopped.
  - `renderFrame` in the v3 phase emits a header frame at each segment start and every `SEG_HEADER_INTERVAL_FRAMES`, otherwise droplets. After `ceil(K × config.fountainRedundancy)` droplets:
    - linked: poll status. If `segments_done` includes the segment (from `decoded_indices`), advance; otherwise keep sending, with the existing receiver-wait timeout logic.
    - offline: advance.
    - When the receiver reports `state === "complete"` for this `transfer_id`, stop with "Completed".
  - The segment read happens in `state.nextSegPromise` while the previous segment is sent. A slow read shows `Reading segment N…` in the HUD and holds the last frame.
  - Template: a `Start at segment` number input (`id="startSegment"`, min 1, default 1), visible when a v3 stream is loaded and the sender is not linked, with the hint `Last sent: segment {n}` (from `localStorage["hdmi_transfer_last_segment_" + hex]`, written each time a segment's target is reached).
  - File card: name, `{fileCount} files` for folders, size via `fmtSize` (GB), `{segmentCount} segments`; HUD during sending: `Segment {i+1} / {count}` and an ETA from the throughput estimate.

- [ ] **Step 1: Write failing browser tests**
  - `test_large_fake_file_loads_without_reading_everything`: a fake 9 GB `File` (size overridden; `slice` returns small blobs) loads. The card shows `9.00 GB` and `289 segments` (288 full segments plus the manifest bytes spilling into one more), and Start is enabled.
  - `test_folder_in_fountain_mode_is_not_zipped`: the card shows the folder name and `N files`, not `.zip`.
  - `test_start_segment_field_offline`: `startSegment = 37` sets `window.__senderDebug().segQueue[k]` (exposed under `?debugTitle=1`) to start with the manifest segments, then `36`.
  - `test_linked_mode_skips_done_segments`: with the receiver API stubbed (`fetch` override) returning `missing_segments [[2, 3]]`, the queue is `[2, 3]` when segment 0 holds the whole manifest.
  - `test_last_sent_hint_is_shown`: preset `localStorage`; the hint shows `Last sent: segment 41`.
- [ ] **Step 2:** Run `python -m pytest tests/browser --browser -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement in `app.js` and `template.html`, then `python tools/build_sender_html.py`.
- [ ] **Step 4:** Run `python -m pytest tests/browser --browser -q` and `python -m pytest -m "not hardware" -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `feat(sender): send segmented transfers with resume`.

---

### Task 12: End-to-end check, docs and handoff

**Files:**
- Modify: `docs/architecture.md` (protocol v3, `.partial/` state, resume flow), `docs/getting-started.md` (how to resume, online and offline), `README.md` (feature line), `llms.txt` if it lists protocols
- Test: `tests/test_loopback.py` (extend), the manual smoke below

- [ ] **Step 1:** Add a loopback test in which a JS-built frame sequence (Node, from `segments.js` with a 3-segment random stream) is rendered to pixels by Python `SegmentedProtocol.encode_frame(frame=...)` and decoded by `ReceiveSession` into a `SegmentStore`. The output equals the source. Run `python -m pytest tests/test_loopback.py -q`. Expected: PASS.
- [ ] **Step 2:** Manual smoke without hardware, so it may need the Docker or web e2e harness: `tools/web_ui_live_benchmark.py` or `tools/run_live_case.py` with a ~100 MB folder in linked mode. Stop the receiver halfway, restart it, restart sending, and check that only missing segments are sent and the output folder matches (`Get-FileHash` on every file). Record commands and results.
- [ ] **Step 3:** Update the docs.
- [ ] **Step 4:** Run `./tools/run_quality_gate.ps1` (install the dev deps into `.venv` first: `.venv\Scripts\python -m pip install -e ".[dev]"`) and `python -m pytest tests/browser --browser -q`. Expected: all pass.
- [ ] **Step 5:** Commit `docs: segmented transfers and resume`, push, open the PR (`Closes` a new issue for this feature), and hand off with `agile-handoff -Issue <n> -Summary "..." -Evidence "..." -Status "In review" -Push`. Update the Obsidian project memory per the vault protocol.
