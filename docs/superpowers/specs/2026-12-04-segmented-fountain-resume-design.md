# Segmented Fountain transfers with resume

Date: 2026-12-04
Status: draft, awaiting Lucas's approval
Related: issue #27, PR #28 (stop-gap: the sender now refuses files over 4 GB with a visible reason)

## Intent

Lucas wants to send files of any size over HDMI (9 GB and more), with no size cap.
At the default rate (1.39 MB/s), 9 GB takes at least 1 h 50, so an interruption is likely:
the screen goes to sleep, the battery dies, a PC reboots, the browser closes, or the
transfer is stopped for the night and resumed the next day. The cause does not matter.
In every case, already-received data must survive, and the transfer must resume where
it stopped instead of starting over.

The model is AirQR: the file is cut into independent chunks (here "segments"), each
encoded on its own. The receiver keeps finished segments, and the sender can restart
from a given segment. HDMI Transfer goes one step further than AirQR: when the sender
is linked to the receiver (opened from the receiver web UI), the sender asks the
receiver what is missing and skips finished segments automatically.

## Goals

- No file size limit in the protocol (64-bit sizes) or in the sender (streaming reads).
- Each segment is Fountain-encoded independently and verified with its own SHA-256.
- The receiver writes each verified segment to disk at once. Progress survives a Stop,
  a crash, a reboot or a power cut on either side.
- A resume works cold: days later, after both machines restarted, the user selects the
  same file in the sender and the transfer continues.
- Linked mode: the sender skips segments the receiver already has, with no user input.
- Offline mode: the receiver shows "Resume at segment N / total". The user types N in
  the sender, which starts from there.
- At most one segment of work is lost on an interruption.
- Folders and multi-file selections get the same: no size limit and cold resume. The receiver
  rebuilds the folder tree directly (no zip).

## Non-goals

- Resuming inside a segment (the partial Fountain state of the current segment is not saved).
- Several independent transfers in parallel.
- Compression.
- Changes to calibration, preflight, profiles or the bpc negotiation.
- The legacy Sequential mode keeps its current format and its 4 GB limit (see decisions).
- The Python CLI sender (`hdmi-send`) gaining resume options.

## Anti-goals (failure even if it "works")

- A corrupted or incomplete file is presented as received. A file is complete only when
  every segment has passed its SHA-256 check.
- A Stop, crash or new transfer silently deletes data already received.
- The receiver confuses two different files and mixes their segments.
- Small files become slower or harder to send than today.
- The receiver fills the disk without warning.
- A crafted folder listing writes outside the output folder (path traversal).

## Constraints (from the current code)

- The receiver keeps all data in RAM and writes only at the end
  (`src/adapters/receive_worker.py` `_finish_file`, `src/core/file_handling/writer.py`).
  `POST /api/receive/stop` drops the session.
- Frames carry no transfer identity. A new Fountain transfer is detected only by a change of K
  (`src/application/receive_session.py`).
- Size fields are 32-bit (`src/core/file_handling/metadata.py`). Fountain K is 16-bit, and the
  receiver rejects K > 60000.
- The sender reads the whole file into memory (`FileReader.readAsArrayBuffer`) and hashes it
  in one call (`src/interfaces/browser_sender/app.js`). `crypto.subtle.digest` cannot hash
  incrementally.
- The protocol version is the frame magic. `src/core/constants.json` holds the magics, and
  `tools/build_sender_html.py` generates `protocol.generated.js` and `sender.html` from it.
  The receiver tries each known decoder on every frame.
- The linked sender already polls `GET /api/receive/status` and arms the receiver with
  `POST /api/receive/start`. Offline, the user presses Enter after calibration.
- Default frame at 1080p, block 8, 2 bpc: 24,300 bytes per frame, payload 24,284 bytes.

## Approaches considered

**A. Segmented Fountain (chosen by Lucas).** The file is cut into segments of about 32 MiB.
Each segment is Fountain-encoded on its own and verified by its SHA-256. The receiver writes
finished segments to disk and keeps a state file. Fountain tolerates lost frames: the sender
does not need to resend a precise frame, only enough droplets. This keeps resume robust.
Cost: a new protocol version on both sides. The receiver still reads the old formats.

**B. Sequential with per-frame resume.** The receiver records received frame indices; the
sender restarts from a frame. Rejected: a 9 GB file is ~370,000 frames, losses are scattered,
and offline resume would mean typing many ranges or redoing full passes.

For folders, Lucas chose to include them in this project. Two ways were considered:
a streaming, byte-for-byte reproducible ZIP64 archive built on the fly, or no zip at all, with
the folder listing sent first and the files' bytes sent back to back. The second is chosen
(see section 1b): offsets are computable from sizes alone, no CRC pre-pass over 9 GB is needed,
and the receiver gets a real folder instead of an archive to unpack.

**C. One Fountain over the whole file.** Rejected: K would far exceed 65,535, the decoder
would need the whole file in memory, and no resume is possible.

## Design

### 1. Protocol v3: segmented Fountain frames

A new magic, `segmented_magic`, is added to `constants.json` and the protocol manifest. Two frame
kinds share it, told apart by a kind byte. All integers are big-endian. Every frame ends its
header with a CRC32 over the pre-CRC header and the payload, like today.

**Data frame** (one Fountain droplet of one segment):

| Field | Type | Notes |
|---|---|---|
| magic | u16 | `segmented_magic` |
| kind | u8 | 1 = data |
| transfer_id | u64 | see section 3 |
| segment_index | u32 | 0-based |
| segment_count | u32 | |
| segment_size | u32 | nominal bytes per segment, the same for all segments |
| seed | u32 | droplet seed, as today |
| K | u16 | chunks in this segment |
| crc32 | u32 | |
| payload | | droplet, `payloadSize` bytes |

Each data frame carries enough data to place the segment on disk (`segment_index × segment_size`)
without having seen a header frame.

**Header frame** (file description), interleaved by the sender once every 60 frames, and sent
as the first frame of every segment:

| Field | Type | Notes |
|---|---|---|
| magic | u16 | |
| kind | u8 | 2 = header |
| transfer_id | u64 | |
| total_size | u64 | bytes in the stream (manifest + all file data) |
| manifest_size | u32 | bytes of manifest at the start of the stream |
| segment_size | u32 |
| segment_count | u32 |
| name_len | u16 |
| name | UTF-8, max 1024 bytes: the file name, or the root folder name |
| crc32 | u32 |

**Segment content** before Fountain encoding:
`[content_length u32][SHA-256 of the segment content, 32 bytes][content]`,
cut into `K = ceil(len / payloadSize)` chunks padded with zeros, then encoded with the existing
PRNG and Robust Soliton code (same seeds, same degree distribution). The last segment is
shorter; `content_length` gives its real size.

**Segment size:** 32 MiB by default. It is lowered if needed so that K ≤ 60,000 (the
receiver's existing limit). At the default frame this gives K ≈ 1,382 per segment and about
35 s per segment with 1.5 redundancy. 9 GB is 288 segments.

There is no size limit: `total_size` is u64 and `segment_count` is u32.

### 1b. The stream: manifest, then file data

Every transfer, a single file included, is one byte stream:

`[manifest][file 1 bytes][file 2 bytes]...[file n bytes]`

Segments are slices of this stream (`segment_index × segment_size`), and can span several
files or the boundary between the manifest and the data.

**Manifest:** `[version u8 = 1][entry_count u32]`, then for each entry:
`[type u8: 1 file, 2 empty folder][path_len u16][path UTF-8, "/" separators][size u64][last_modified u64 ms]`.
- Entries are sorted by path (byte order of the UTF-8 path), so the same folder always gives the
  same manifest and the same offsets.
- A single file is a manifest with one entry, its path being the file name.
- A folder: paths start with the folder name (`photos/2024/a.jpg`). Several selected files
  without a folder: paths are bare names, and the root name shown is `files`.
- File data follows in manifest order. A file's offset in the stream is
  `manifest_size + sum of the sizes before it`.

**Manifest first.** On every start, including resumes, the sender sends the segments that hold
the manifest first, then the requested segments. In linked mode they are skipped if the receiver
already has them.

### 2. Sender (browser)

**Reading.** The sender no longer reads whole files or builds a zip. It keeps the `File`
objects (from the file input, the folder input or a drop) and builds the manifest from their
paths, sizes and `lastModified`. To produce segment N it reads the matching byte ranges with
`file.slice(start, end).arrayBuffer()` across the files that segment covers, and prefetches the
next segment while the current one is sent. Memory stays at about two segments. The in-memory
zip builder (`archive.js`) is no longer used for sending.

**Hashing.** Each segment's SHA-256 is computed with `crypto.subtle.digest` on its 32 MiB
buffer (or the existing portable fallback). No whole-file hash is computed by the sender:
it would mean reading 9 GB before the first frame, and segments that the receiver already
has would have to be read anyway.

**Order of sending.** For each segment to send: one header frame, then droplets.
- Linked mode: after `ceil(K × redundancy)` droplets, the sender checks the receiver status.
  If the segment is not confirmed, it keeps sending droplets of this segment, as the current
  `wait_complete` logic does for a whole file. Then it moves to the next missing segment.
- Offline mode: `ceil(K × redundancy)` droplets per segment, then the next segment. After the
  last segment, the sender loops over all segments again (starting from the start segment) until
  the user stops it. The receiver ignores segments it already has.

**Starting point.**
- Linked mode: before the first segment, the sender calls the receiver (section 5) with the
  `transfer_id` and gets the list of missing segments. It sends only those. If the receiver does
  not know the transfer, everything is missing.
- Offline mode: a "Start at segment" field (1-based for the user) next to the Start button,
  default 1. The sender remembers in `localStorage`, per `transfer_id`, the last segment it
  finished sending, and shows it as a hint ("Last sent: segment 41"). The number shown by the
  receiver is the one to trust.

**UI.** The file card shows the file or folder name, the number of files for a folder, size
in GB, segment count, and during sending "Segment 37 / 288"
with an ETA. The 4 GB refusal from PR #28 is removed for this mode.

### 3. Transfer identity

`transfer_id` must be the same when the same file or folder is selected again days later,
without reading all the data. The sender computes:

`transfer_id = first 8 bytes of SHA-256(manifest bytes ‖ SHA-256 of segment 0)`

The manifest already holds every path, size and `lastModified`. Adding a file, changing one, or
changing the first bytes gives a new id. The receiver also checks `total_size`, `manifest_size`,
`segment_size` and `segment_count` against its saved state; any mismatch is treated as a
different transfer (anti-goal: never mix two transfers).

Known limit: a file edited in place without changing its size or `lastModified` (beyond segment 0)
keeps the same id. The per-segment SHA-256 still catches it for the segments sent after the edit,
but segments received before it would come from the old version. This is accepted.

### 4. Receiver

**Decoding.** A new decoder for v3 frames, beside the existing Sequential and Fountain decoders,
selected by magic as today. It keeps one Fountain decoder per segment in progress (normally one;
at most two, to absorb the switch between segments). Frames for a segment already on disk are
counted and dropped.

**Disk layout.** Under the output folder (`received_files/` by default):

```
received_files/
  .partial/
    <transfer_id hex>/
      state.json      # transfer_id, name, total_size, manifest_size, segment_size,
                      # segment_count, done segment indices, per-segment SHA-256,
                      # created_at, updated_at
      manifest.bin    # once received
      tree/           # the files and folders, written in place at their offsets
      spool/          # segments decoded before the manifest was known (rare)
```

When a segment decodes and its SHA-256 matches:
- if the manifest is known, the receiver splits the segment over the files it covers and writes
  each part at its offset in `tree/`, flushes and fsyncs;
- otherwise it writes the segment to `spool/seg-<index>.bin` and places it once the manifest
  arrives.
Then it records the segment as done in `state.json` (write to a temp file, then atomic rename).
A crash between the two steps only costs that segment.

**Path safety.** Before creating anything, every manifest path is checked: relative, no `..`
component, no drive letter or leading `/` or `\`, no reserved Windows names or characters, and
the resolved path stays inside `tree/`. Any bad path rejects the whole transfer with an error.

**Free space.** When a transfer is first seen (first header frame), the receiver checks that the
disk has `total_size` bytes free. If not, it shows an error and does not create the transfer.

**Completion.** When all segments are done: the receiver computes the SHA-256 of the whole
stream (streaming, for the history), moves the content of `tree/` (the file, or the root folder)
to `received_files/` with the existing name and duplicate rules (a folder `photos` that already
exists becomes `photos (1)`), restores `last_modified` on files, records the result in history (with `sha256_ok` meaning
"all segments verified"), sends the existing notifications, and deletes the `.partial/<id>` folder.

**Stop, reset, crash.** Stop and reset no longer drop progress: finished segments are already
on disk. The segment in progress is lost. On restart, the receiver loads `.partial/` and resumes
any transfer as soon as it sees one of its frames.

**Auto-receive.** After a v3 transfer completes, auto-receive re-arms as today.

**Already-received transfers.** In offline mode the sender keeps looping after the receiver has
finished. The receiver must not start the same file again. Each history entry for a v3 transfer
stores its `transfer_id`. Frames whose `transfer_id` matches a completed entry are ignored, and
the receiver shows "Already received: <name>". A "Receive again" action on that history entry
lifts the block for a deliberate re-send.

**Where it lives.** The v3 decoder and the segment store (`.partial/` read/write) sit in layers
shared by the web worker and the CLI receiver (`hdmi-recv`), so both decode and resume v3. The
CLI uses its `--output` folder for `.partial/`.

### 5. Receiver API

- `GET /api/receive/status`: adds, for the active v3 transfer, `transfer_id`, `segment_count`,
  `segments_done`, `next_missing_segment`, and the current segment progress.
- `GET /api/receive/transfers`: lists partial transfers (id, name, size, segments done/total,
  next missing segment, updated_at).
- `GET /api/receive/transfers/<id>`: the same for one transfer, plus `missing_segments` as ranges.
  404 if unknown.
- `DELETE /api/receive/transfers/<id>`: deletes a partial transfer and its data.

### 6. Receiver UI

- During a v3 transfer: "Segment 37 / 288", a segment grid (done / in progress / missing), using
  the existing grid component at segment level, and "If the transfer stops: resume at segment 37"
  in large text, for offline mode.
- A "Partial transfers" list: name, size, progress, next missing segment, date, and a Delete
  button (with confirmation). Partial transfers are kept until completed or deleted.

### 7. Compatibility

- The receiver keeps decoding v1/v2 Fountain and Sequential frames. Old senders still work.
- In the sender, the "Fountain" protocol choice now uses v3 for every file and folder, small ones
  included (a small file is one segment). Folders and multi-file selections arrive as a folder,
  no longer as a `.zip`. The existing folder browser tests are updated accordingly.
- The legacy Sequential choice is unchanged (it still zips folders in memory) and keeps the
  4 GB refusal from PR #28, with a hint to use Fountain.
- The Python encoder in `src/core/protocols/` gets a v3 encoder, used by the tests and the
  contract tests. The CLI sender keeps the old format.

## Decisions

Taken by Lucas:
- No size limit.
- Approach A: segments, each Fountain-encoded.
- Resume must survive any interruption on either side (sleep, battery, reboot, closed browser,
  stop for the night).
- Folders and multi-file selections are included in this project.
- Resume from a chosen segment in the sender, like AirQR; automatic when linked.

My calls (to check while reading):
1. Segment size 32 MiB, lowered so K ≤ 60,000.
2. `transfer_id` from name, size, lastModified and the hash of segment 0, with no whole-file
   hash on the sender side.
3. Integrity = per-segment SHA-256. The receiver computes the whole-file SHA-256 at the end for
   the history only.
4. Header frame every 60 frames plus at each segment start.
5. Offline: after the last segment, the sender loops from the start segment until stopped.
6. The partial segment in progress is not saved (lose at most one segment, about 35 s).
7. Partial transfers are kept until completed or deleted; no automatic expiry.
8. Sequential mode is left as it is, with its 4 GB limit.
9. The CLI sender stays on the old format.
10. A completed `transfer_id` is remembered in history and its frames are ignored, with a
    "Receive again" action to allow a re-send.
11. The CLI receiver decodes and resumes v3 too (shared decoder and segment store).
12. Folders are sent without zip: manifest first, then file bytes back to back; the receiver
    rebuilds the tree. Empty folders are kept; file dates are restored; permissions are not.
13. Several selected files without a folder arrive in a folder named `files`.

## Left to the builder

- Exact magic value and kind numbering, and how the manifest exposes them.
- Decoder internals (reuse of `FountainDecoder` per segment, Gaussian elimination thresholds).
- Prefetch and timing details in the sender render loop.
- UI layout details within the existing receiver and sender styles.
- Test plan: Python round-trip v3 encode/decode with frame loss; resume after a simulated
  crash (kill between segment write and state update); browser tests for the start-segment
  field and segmented reading with a fake large `File`; contract tests between the JS and
  Python encoders (same frames for the same input).
