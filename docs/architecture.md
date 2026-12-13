# Architecture

## Goal

The project is organized around a shared transfer engine, a single protocol manifest and thin interfaces. Protocol behavior belongs in shared modules rather than separate UI, CLI or web implementations.

## Layers

```text
src/
  domain/          Canonical protocol data
  application/     Send/receive sessions and events
  adapters/        Capture, storage and technical integrations
  interfaces/      CLI, Flask web interface and browser sender
  core/            Protocols, encoding, sampling and file handling
  sender/          Display detection and frame renderers
  receiver/        Capture source and video backends
  web/             Web entry point and static assets
```

## Responsibilities

| Layer | Responsibility | Keep out of this layer |
| --- | --- | --- |
| `domain` | Protocol manifest, immutable models, shared constants | I/O, capture, Flask, pygame, OpenCV |
| `application` | Session orchestration, events, progress, send/receive transitions | Direct hardware access, UI rendering |
| `adapters` | Persistent capture, device registry, storage and integrations | Protocol rules |
| `interfaces` | CLI commands, web routes, preview, sender HTML generation | Protocol state machines and decoding heuristics |

## Overview

```mermaid
flowchart TD
    Sender["Browser sender\nsender.html / app.js"] -->|"HDMI frames"| Capture["USB capture card"]
    CLISend["hdmi-send\nSendSession + renderer"] -->|"HDMI frames"| Capture
    Capture --> CM["CaptureManager\npersistent handle"]
    CM --> Worker["ReceiverWorker\ncalibration + sampling"]
    Worker --> Calib[("calibration.json\nCalibrationStore")]
    Worker --> RS["ReceiveSession\nprotocol detection + reconstruction"]
    RS --> Files[("received_files/")]
    Worker --> History[("history.sqlite3\nHistoryStore")]
    Web["Flask app\nroutes + preview stream"] --> CM
    Web --> RS
    Web --> Profiles[("profiles.sqlite3\nProfileStore")]
    Auto["AutoReceiveSupervisor\nbackground thread"] -->|"arms one worker per file"| Worker
    Profiles --> Auto
    Sender -->|"HTTP: sender PCs, arm, status"| Web
    CLIRecv["hdmi-recv"] --> Worker
    Settings[("settings.json\nCLI consoles")] --> CLISend
    Settings --> CLIRecv
```

## Sources of truth

- `hdmi_transfer.domain.protocol_manifest` defines profiles, magic values, header sizes and parameters exposed to the browser sender.
- `tools/build_sender_html.py` generates `sender.html` and `protocol.generated.js` from the manifest and browser sources. Do not edit the standalone HTML directly.
- `hdmi_transfer.application.send_session.SendSession` and `hdmi_transfer.application.receive_session.ReceiveSession` provide shared state machines. CLI and web interfaces use these services instead of duplicating behavior.
- `hdmi_transfer.domain.transfer_defaults` defines recommended interface defaults. Legacy wire-format defaults remain separate.

## Sending flow

1. The interface collects user options.
2. `SendSession` reads the payload, builds metadata and produces packets/frame events.
3. The selected renderer displays the frames.
4. The browser sender follows the same wire protocol through generated assets.

With the Fountain protocol, the browser sender uses segmented protocol v3 for
every file, folder or multi-file selection (see
[Segmented transfers and resume](#segmented-transfers-and-resume)). Nothing is
zipped and there is no size limit. With the legacy Sequential protocol, a folder
or several files are still packed offline by
`interfaces/browser_sender/archive.js` (deflate through `CompressionStream` when
it helps, stored otherwise, 65 535 entries max) into a single `<folder>.zip` or
`files.zip`. Sequential keeps the old format, whose 32-bit size field limits a
file to 4 GB.

## Receiving flow

1. `CaptureManager` opens or reuses a persistent capture handle.
2. `hdmi_transfer.adapters.receive_worker.ReceiverWorker` reads live capture for both CLI and web. It validates three distinct calibration patterns, first trying the hint in `CalibrationStore`, then searching only when necessary. The optional video-file CLI path uses the same geometry helpers and session.
3. `ReceiveSession` detects the protocol, tracks progress and reconstructs the file.
4. Web routes or CLI commands expose events and resulting files.

Calibration state is persisted atomically by capture configuration and revalidated
on each reception. Fountain seeds are deduplicated before reconstruction; expensive
progress snapshots are rate-limited, and JPEG previews are produced only while a
viewer is connected. See [calibration](calibration.md) for offline confirmation,
stored state and forced recalibration.

Each completed reception is recorded in `HistoryStore` by the worker, except
trials and a file identical to the previous one (same name, size and SHA-256),
which is published as `duplicate` and not written again.

## Segmented transfers and resume

Protocol v3 (magic `0x5E67`, defined in `core/constants.json` and
`core/protocols/segmented.py`, mirrored by `browser_sender/segments.js`) carries
any size of file or folder as a stream cut into segments. All multi-byte fields
are big-endian.

**Stream.** The stream is a manifest followed by the file bytes. The manifest is
`[version u8 = 1][entry_count u32]` then, per entry, `[type u8: 1 file, 2 empty
folder][path_len u16][path UTF-8, "/" separated][size u64][last_modified u64
ms]`, sorted by UTF-8 path bytes. File data follows in the same order. A single
file is a one-entry manifest.

**Segments.** The standard planner uses at most 32 MiB or 60,000 chunks
per segment, whichever is smaller. Each segment has its own envelope
`[content_length u32][SHA-256 of content][content]` and its own code
with `K = ceil(len(wrapped) / payload_size)`. The receiver accepts the
segment only when its SHA-256 matches.

Offline Reed-Solomon at up to 1080p can instead group 16, 32 or 64
data frames. A full segment then holds `K * payload_size - 36` bytes.
The 256 MiB ceiling and the existing 64-row limit still apply. The last
segment can be shorter. The setting changes the segment boundaries,
so the sender replans the selection and resets the resume field.
The debug feedback link and smaller `segmentSize` overrides always
use the standard planner. The profile field `rs_rows` defaults to 0.

**Frames.** The receiver accepts five segmented frame kinds.

- Kind 1 carries the magic, kind, `transfer_id` u64, segment index, segment count,
  segment size, seed, K, CRC32 and one droplet (33-byte header).
- Kind 2 carries the magic, kind, `transfer_id`, total size, manifest size,
  segment size, segment count, name length, UTF-8 name and CRC32.
- Kind 3 combines the fixed fields of kind 2 through the name length with the
  segment index u32, seed u32, K u16, UTF-8 name, CRC32 and one droplet.
  Its prefix takes 47 bytes plus the name. The CRC covers the entire frame
  except the CRC field. Every droplet can start a reception.
- Kind 4 keeps that inline layout and supplies systematic Cauchy
  Reed-Solomon rows. Kind 5 adds 16 CRC32 values for separate strips
  of the payload. The header CRC protects the strip table. Each
  strip needs K distinct valid rows, which can differ between strips.

At 4 or 5 bpc or on the 1 and 2 px grids, matched browser and receiver builds
use inline frames. Other grids retain a kind 2 header at each segment boundary
and every 60 frames. Manual resume keeps its twelve header frames. The
sender fills unused header space with a reproducible full-range pattern
to avoid black flashes and preserve the receiver’s range calibration.

At 1080p and 4 bpc a full segment has 11 chunks on the 1 px grid and
44 on the 2 px grid. A reversible permutation of LT seeds sends each
source chunk once, followed by parity equations. The first 16 or 55
frames respectively recover any three erasures. With 11 chunks, the
first 20 frames recover any four losses and the first 21 recover any
five. Short repair passes continue at the next position in the same
permutation. A decoder still needs the actual seed carried by each frame.

At 1080p and 5 bpc, each pixel carries 15 bits. The sender expands
15 bytes into eight pixels on the 1 px grid. The receiver packs strided
RGB samples directly, with quantization boundaries two intensity levels
below the nominal midpoints to compensate for the measured capture bias.
The frame CRC and segment SHA-256 checks still apply. A full segment
takes nine chunks on this grid. Shortening the 11-chunk code to nine
sources gives protection against any three losses in the first 14 frames,
four in the first 18 and five in the first 19.

For offline transfers of multiple segments on a 1 or 2 px grid, a browser
worker reads the next segment from a Blob slice, hashes it and builds
the frames. It transfers their buffers to the display thread in one batch.
At 1 px above 30 fps, a second worker can prepare the following segment
when at least three segments remain in the selected queue and the device
has enough logical cores and memory. The display always consumes batches
in queue order. Standard batches are capped at 64 MiB of encoded frames.
Explicit parity groups allow 448 MiB per batch, at most 512 MiB of
source frames per interleaved group and one group of lookahead. These
are separate limits. Encoded frames, source buffers and the next group
can coexist. Each worker reads the prefix, file slices and padding in
a single Blob and hashes only the content. Larger batches, single-segment
loops and browsers without workers use the synchronous encoder.
For standard two-way interleaving with two workers, at
least six logical cores and 8 GiB of reported device memory, the sender
can prepare two pairs ahead in order. Other interleaving depths prepare
at most one group ahead. After drawing a Reed-Solomon frame, the
display thread can transfer its buffer back to a worker. Spare buffers
are capped at 64 MiB. Stopping drops the buffers and terminates the workers.

The frame clock carries the remainder between refreshes when the manual
rate does not divide the display rate. It skips missed slots after a stall.
`__senderDebug().pacing` reports held refreshes, late callbacks, the
longest gap in milliseconds, buffer reuse, delayed manifest rows and
the number of frames drawn by the RGB555 WebAssembly routine.

In CPU mode the 5 bpc, 1 px RGB555 path uses a separate instance of the
Rust WebAssembly module. Its fixed 48 MiB arena holds the colour table,
packed input and RGBA output. The canvas reads the output directly through
a reusable `ImageData` view. Drawing and Reed-Solomon parity generation
never share this memory. Unsupported sizes, unavailable WebAssembly or
a failed canvas view fall back to the JavaScript converter. RGB545 and
the optional GPU renderer keep their existing paths.

For Reed-Solomon segments with eight source rows, the SIMD WebAssembly
encoder combines 16 bytes from each row in a register before storing
the parity bytes. For a row length that is not divisible by 16, the last
vector overlaps the previous one and ends at the row boundary. The
calculation reads only the immutable source rows, so the repeated bytes
are identical. Other row counts and rows shorter than 16 bytes use the
general encoder. Both paths use the same coefficients and wire format.

When the input rows and one output row exceed the 48 MiB arena, the
worker processes 128 KiB per row at a time. It copies each stripe into
the arena once and computes every requested parity row before advancing.
Systematic rows are copied directly. Repair seeds still wrap at 255.
The same header and CRC code finishes both tiled and untiled frames.

For multi-segment offline Reed-Solomon transfers, the sender keeps up
to 16,384 SHA-256 digests (32 bytes each) from the current full pass.
A short repair rereads the same immutable file slices, consumes the
corresponding digests and sends three new rows per selected segment.
Missing digests are computed on demand. The next full pass hashes the
data again. Stopping clears the cache. Neither the file contents nor
the digests are persisted by this cache. Receiver verification is unchanged.

FFmpeg reads each raw frame directly into its own NumPy buffer. Direct
cameras use a four-frame ring during offline tuning. For 1 px Fountain
reception at 4 or 5 bpc, the ring holds 12 frames when the profile is
at most 1080 pixels tall and the reconstruction queue holds at least
64 frames. Other dense captures use four. Auto mode keeps its detection
frame outside this ring. FFmpeg uses its own queue.

During reception, `capture_stats` in the worker's runtime state records
decoder timings, invalid frames, incomplete zones, repeated rows, queue
occupancy and time waiting for queue space. `ring_dropped` counts sequence
gaps in the software capture ring only. Frames missed before the camera
returns them are invisible to this counter.

The receiver checks CRCs on packed 4 and 5 bpc buffers before copying
valid payloads into the bounded reconstruction queue. Valid frames
bypass the grayscale signal check. Immutable systematic droplets
stay in their original buffers until reconstruction. The receiver verifies
the SHA-256 of an assembled segment and writes the same buffer to disk.

When calibration repeatedly recognizes the START metadata but fails
the full pattern check, the receiver suggests clearing overlays. Three
consecutive damaged captures trigger the warning. Only three distinct
valid frames with stable geometry can complete calibration.

**Identity.** `transfer_id` is the first 8 bytes of
`SHA-256(manifest bytes + SHA-256 of segment 0)`, shown as 16 lowercase hex
characters. Selecting the same file or folder again gives the same id, without
reading all the data. The receiver compares total size, manifest size, segment
size and segment count to its saved state; any difference is a different
transfer.

**Disk writes during capture.** The web receiver uses a separate writer for
1 px, 4 and 5 bpc segmented transfers outside trial mode. The decoder owns
a FIFO of at most 32 verified segments and submits only the head. It charges
the entire backing buffer, including padding. A full FIFO makes the decoder
wait for one write while the capture thread can still queue frames.
Repeated rows for pending segments are skipped. The receiver checks for
finished writes on incoming frames and when the frame queue goes idle.
It waits for the remaining writes on stop and before final verification.

Readers can inspect an immutable snapshot of committed indices while a
write is in flight. A transient failure pauses the FIFO until a matching
header reopens the partial. Permanent errors discard the pending bytes.
The worker reports `write_budget_bytes`, `peak_write_bytes`,
`pending_segments` and `write_wait_ms` in `capture_stats`. The last
counter measures time waiting for FIFO capacity, excluding the final drain.
The separate frame queue may also fill while the last disk hash runs.

**Segment store.** `adapters.segment_store.SegmentStore` keeps partial transfers
under the output folder:

```
<output>/.partial/<transfer_id hex>/
  state.json      # header values, done segments, per-segment SHA-256, timestamps
  manifest.bin    # once received
  tree/           # files and folders, written in place at their offsets
  spool/          # segments decoded before the manifest was known
```

When segment zero arrives first and contains the full manifest, the
receiver validates the manifest and writes directly into `tree/`.
Out-of-order segments and larger manifests still use `spool/`.

A decoded segment is verified, written at its offsets in `tree/`, fsynced, then
recorded in `state.json` (temp file and atomic rename). Resume reads this
committed set. After a crash the sender must replay anything still in memory.
Manifest paths are validated before anything is created
(relative, no `..`, no drive letter, no reserved Windows names), and the free
disk space is checked when a transfer is first seen. When every segment is done,
the receiver moves `tree/` to the output folder with the usual duplicate naming,
restores modification times, records history and deletes `.partial/<id>`. The
complete event's SHA-256 is the file's own hash for a single file (what
`Get-FileHash` shows) and the whole stream's hash for a folder. Finalization
rereads the files on disk and computes only the required digest. For files of
at least 16 MiB, two 1 MiB buffers let the next disk read overlap SHA-256
processing of the previous block. One worker hashes in order and finishes
before the receiver publishes the file. A partial that has every segment but was not finalized (the
receiver stopped while finishing) is finalized by any frame of its id, and by a
Fountain or Auto worker when it starts, before it opens the capture device.
Frames whose `transfer_id` matches a completed history entry are ignored; the
history is asked again at most every 5 s, so the entry's **Receive again**
takes effect without restarting the receiver.

Nothing in `.partial/` is deleted because it could not be read: an `OSError`
reading `state.json` is raised (the next header frame retries), and an
unparseable `state.json` moves the folder aside as `<id>.corrupt-<time>`. Only a
folder with no `state.json` at all is replaced. Writes of `state.json` and opens
of tree files retry a Windows sharing violation (antivirus, indexer) five times.
Store errors reach the receiver as an `error` status with `retrying`: the
permanent ones (`PermanentTransferError` subclasses: no space, header mismatch,
invalid header; and a bad manifest) ignore the transfer id for the session,
any other error only drops it from the session cache until the next header
frame reopens it.

Paths under `.partial/<id>/tree/` are about 30 characters longer than their
final location: on Windows, deep folders need `LongPathsEnabled`.

**Resume.** Stopping or resetting the receiver keeps finished segments, and
`.partial/` is reloaded on restart.
- Linked mode: before sending, the sender asks
  `GET /api/receive/transfers/<id>` for the missing segments and sends only
  those, the segments holding the manifest first when they are missing. An
  unknown transfer (404) means everything is missing. A known transfer with
  nothing missing gets header frames until the receiver reports `complete`
  (or 5 minutes pass). The sender stops on an `error` status for its
  `transfer_id` unless `retrying` is true, and on `already_received`.
- In offline mode, a full pass sends `ceil(K × (1 + percentage / 100))`
  droplets per segment. Multi-segment kind 3 transfers alternate full
  passes and short repair passes over the selected suffix. A repair pass
  sends `max(4, ceil(K / 10))` fresh droplets per segment, capped at its
  full budget. For multi-segment Reed-Solomon (kinds 4 and 5), the
  first pass adds three parity rows to each segment containing manifest
  bytes. With precomputed frames the last two extra rows of segment 1
  are spread over subsequent frames, or sent earlier during a stall or
  before the first repair. Short passes send three new rows per segment.
  Seeds advance past the bonus and all preceding passes. A single
  selected segment keeps its full budget on every pass.
  No receiver feedback is required. The next full pass lets
  late receivers and evicted decoders start again with new equations.
  The receiver keeps up to eight unfinished decoders in memory. It can
  temporarily store up to 128 Reed-Solomon or 64 Fountain decoders under
  `.partial`. They share a 2 GiB budget and reserve the remaining transfer
  size plus 64 MiB of free space. Fountain entries count twice because
  they can carry thousands of residual equation indices. At saturation,
  a new Reed-Solomon entry only displaces entries of the same transfer
  and codec if it has a larger fraction of the required rows in its weakest
  zone. This preserves useful rows through sequential repair sweeps.
  Fountain entries retain first-in, first-out eviction.
  Solved chunks and residual equations have a CRC. Their indices and seen
  seeds remain in memory. Incompatible, truncated or corrupt entries are
  discarded and the next pass supplies fresh equations. Stopping capture
  closes the temporary files. Only verified segments survive a restart.
  The sender's **Start at segment or repair code** accepts the receiver's
  first missing segment or a transfer-specific list of gaps. See the
  [offline resume guide](getting-started.md#resume-an-interrupted-transfer).
  The receiver ignores segments it already has.
- A folder chosen with the folder picker and the same folder dropped can give
  different transfer ids (empty folders are only seen on a drop), so a resume
  must use the same method.

**Receiver API.**
- `GET /api/receive/status` reports `transfer_id`, `segment_count`,
  `segments_done`, `next_missing_segment` and the current segment progress for
  an active v3 transfer.
- `GET /api/receive/transfers` lists partial transfers.
- `GET /api/receive/transfers/<id>` returns one, with `missing_segments` as
  ranges (404 if unknown). Indices are 0-based; the UI shows 1-based numbers.
- `DELETE /api/receive/transfers/<id>` deletes a partial transfer (409 while it
  is being received).
- `GET /api/receive/files` lists the top-level files and folders of the output
  folder (`is_dir`, total size), never `.partial`. `DELETE
  /api/receive/file/<name>` removes a file, or a folder recursively.
- `POST /api/history/<id>/receive-again` clears the completed-transfer record
  of that history entry, so frames with its `transfer_id` are accepted again.
  Returns `{"ok": true}`, or 404 for an unknown entry.

The receiver still decodes Sequential and Fountain v1/v2. Preflight uses
Sequential. The quick test file uses v2. **Find best settings** runs v3
trials with an in-memory sink scoped to the requested transfer ID.

## Sender PCs and auto receive

Design: [2026-11-26 receiver profiles and auto receive](superpowers/specs/2026-11-26-receiver-profiles-auto-design.md)
(plan in `docs/superpowers/plans/`). The web receiver only; `hdmi-recv` keeps
working without profiles.

- **Sender PC profile** (`adapters/profile_store.ProfileStore`): one row per
  sending computer with capture device (name, index as fallback), transfer
  profile, mode, bpc, preview quality and optional fps. The store also keeps two
  receiver-wide values: the active profile and the auto receive switch.
- **Calibration per sender PC**: `calibration_key(..., sender_profile=id)` adds
  the profile to the key; without a profile the key is unchanged. At preflight
  the worker tries the active profile's hint, then the other profiles on the
  same capture device (`matching_profile_ids`), then a full calibration. A hint
  is still only a first candidate validated on fresh frames. If another
  profile's hint matches, the worker reports `matched_profile_id` and the
  supervisor makes it the active profile. Deleting a profile removes its
  calibration entries.
- **Offline tuning** starts with `offline_tune: true` on the receiver's
  local `/api/receive/start`. The browser sender needs no connection to it.
  After preflight, binary v3 control headers (tag `0x4843`) announce a run,
  pass index, encoding, fps and file hash. Data uses tag `0x4854`. Both tags
  are CRC-covered and ignored by ordinary file reception. The final control
  header carries elapsed times. `adapters/offline_tuning.py` ranks verified
  passes, and the receiver displays a code to enter on the sender.
- **Connected tuning** (browser sender, `tuneBtn` in `app.js`): sends several
  `trial` payloads that the receiver decodes and checks but neither saves nor
  records in history, then writes the best setup into the profile (`bpc`,
  `fps`, `redundancy_pct`, `tuned_at`, `tuned_kbps`, `tuning_json`). The sender
  posts `trial_transfer_id` with `trial: true` to `/api/receive/start`. Each
  verified segment records the last seed and unique droplet count. The
  receiver also projects recovery on a 32 MiB segment. A scoped
  `POST /api/receive/trial/end` releases only the matching trial worker.
- **Auto receive** (`application/auto_receive.AutoReceiveSupervisor`): a daemon
  thread started by `create_app` (not when `runtime=False`). Every 0.5 s, if the
  switch is on, a profile is active and no worker runs, it arms a worker with
  the profile's saved settings through `start_worker_for_profile` (same code as
  `/api/receive/start`; a manual Start or Recalibrate wins). After `complete` it
  re-arms 1 s later; any other end counts as a failure and 3 in a row pause auto
  receive. A manual Stop pauses it; the pause lives in memory only. The switch
  survives a restart, so the web server then holds the capture card.

```mermaid
sequenceDiagram
    participant UI as Receiver UI / browser sender
    participant API as Flask routes
    participant Sup as AutoReceiveSupervisor
    participant W as ReceiverWorker
    participant Cal as CalibrationStore
    participant DB as ProfileStore / HistoryStore
    UI->>API: POST /api/sender-profiles/{id}/activate
    UI->>API: POST /api/receive/auto {enabled: true}
    API->>DB: active profile, auto_receive = on
    loop every 0.5 s
        Sup->>DB: auto on? active profile?
        Sup->>W: start_worker_for_profile(profile)
    end
    W->>Cal: hints: active profile, then same-device profiles
    W->>W: validate 3 fresh calibration frames
    W->>Cal: save sampling under matched profile
    W-->>Sup: matched_profile_id (if another PC)
    Sup->>DB: set active profile
    W->>W: receive and reconstruct one file
    W->>DB: record_received (not trial, not duplicate)
    W-->>UI: complete event
    Sup->>W: re-arm after 1 s
```

## Completion notifications

When `ReceiverWorker` publishes `complete` for a new file (not a trial, not a
duplicate), it records the history entry and calls
`adapters.notifier.TransferNotifier`, which sends the email on a background
thread when SMTP is enabled. A failed send is only logged. The Receive page
also shows a browser notification on the same `complete` event when it is
enabled in Settings for that browser; browsers only allow this on `https` or
`localhost`, so a receiver opened over plain `http` from another LAN machine
can only use email.

## Persistent state

- `HDMI_TRANSFER_STATE_DIR` (default `~/.hdmi-transfer`) holds `settings.json`
  (`core.settings`, used by the CLI send/receive consoles, defaults from
  `domain.transfer_defaults`) and
  `calibration.json` (`adapters.calibration_store`, versioned, at most 64 entries
  keyed by a hash of device, source, backend, profile and capture shape). Both
  files are replaced atomically; calibration entries are hints that are always
  revalidated against live frames. An entry saved for a sender PC records its
  `sender_profile` id.
- The same directory holds two SQLite files used by the web receiver, both best
  effort (a broken database logs a warning and never blocks a transfer):
  `history.sqlite3` (`adapters.history_store`, created on first write; the
  history page can import entries kept by older browser versions through
  `/api/history/import`) and `profiles.sqlite3` (`adapters.profile_store`;
  columns added later are created by `ALTER TABLE` on open).
- `notifications.json` (`adapters.notifier.NotificationStore`) holds the SMTP
  settings for the completion email. The password is stored in clear text there
  and is never returned by `/api/notifications/email`.
- `tls/cert.pem` and `tls/key.pem` hold the self-signed certificate of
  `hdmi-web --https` (`web.tls`), renewed when the LAN address changes.
- Received files are written to `received_files/` (configurable output).
- In Docker, `compose.yaml` mounts the `received-files` and `calibration-state`
  volumes on `/app/received_files` and `/app/state`, and sets
  `HDMI_TRANSFER_STATE_DIR=/app/state`.

```mermaid
erDiagram
    profiles {
        INTEGER id PK
        TEXT name "unique, case-insensitive"
        TEXT device_name
        INTEGER device_index
        TEXT profile "speed | balanced | quality"
        TEXT mode "fountain | sequential | auto"
        INTEGER bpc "1-3"
        INTEGER preview_quality
        INTEGER fps
        INTEGER redundancy_pct
        REAL tuned_at
        REAL tuned_kbps
        TEXT tuning_json
        REAL created_at
        REAL updated_at
    }
    state {
        TEXT key PK "active_profile_id, auto_receive"
        TEXT value
    }
    transfers {
        INTEGER id PK
        TEXT type "received"
        TEXT filename
        INTEGER size
        REAL duration_s
        REAL speed_bps
        INTEGER success
        TEXT protocol
        TEXT system_path
        INTEGER timestamp_ms "unique with filename"
    }
    calibration_entry {
        TEXT key PK "hash incl. sender_profile"
        INTEGER sender_profile
    }
    profiles ||--o{ calibration_entry : "calibration.json"
    state }o--o| profiles : "active_profile_id"
```

`profiles` and `state` live in `profiles.sqlite3`, `transfers` in
`history.sqlite3`; `calibration_entry` is a JSON entry, not a table.

## Web application

- `hdmi_transfer.interfaces.web.app_factory.create_app` creates the Flask
  application, the `HistoryStore`, the `ProfileStore`, the `NotificationStore`
  with its `TransferNotifier` and the auto receive supervisor.
- Pages: `/` (receiver), `/history`, `/settings` (sender PCs card), `/sender`,
  `/sender/app` (generated sender), `/sender/test`, `/certificate` (public certificate in HTTPS mode).
- `routes_devices.py`, `routes_receive.py`, `routes_files.py`,
  `routes_history.py` (`GET|DELETE /api/history`, `DELETE /api/history/<id>`,
  `POST /api/history/import`) and `routes_profiles.py`
  (`GET|POST /api/sender-profiles`, `PUT|DELETE /api/sender-profiles/<id>`,
  `POST /api/sender-profiles/<id>/activate`, `POST /api/sender-profiles/active`,
  `GET|POST /api/receive/auto`) define HTTP routes.
- `routes_notifications.py` (`GET|PUT /api/notifications/email`,
  `POST /api/notifications/email/test`) reads and saves the SMTP settings and
  sends a test email.
- `hdmi-web --tls http|https|auto` picks the scheme (`--http` / `--https` are
  shortcuts). `https` serves the same application on port 5443 with the
  certificate from `web.tls`, or `--cert`/`--key`. `auto`, used by
  `start.bat` / `start.sh`, falls back to HTTP on port 5000 when the
  certificate cannot be created or loaded, or port 5443 is taken.
- `preview_stream.py` belongs to the interface layer because it serves an HTTP stream; it uses `CaptureManager` for capture.
- `python -m hdmi_transfer.web` listens on `0.0.0.0` by default so the sender
  PC can open `/sender` from the LAN (`--host 127.0.0.1` keeps it local);
  `web/banner.py` and `web/network.py` print the local and LAN addresses. The
  Docker compose file still binds `127.0.0.1` unless `HDMI_BIND_ADDRESS` is set.

## To check

- The HTTP API has no authentication. With the default `0.0.0.0` bind, anyone
  on the LAN can read or delete the history, edit sender PCs, toggle auto
  receive and download received files. The [quick start](../README.md#quick-start)
  binds the receiver to loopback for HDMI-only transfers.
- With auto receive on, the web server keeps the capture card open; the CLI
  `hdmi-recv` cannot use it at the same time.
- The spec named the routes `/api/profiles`; the code uses
  `/api/sender-profiles`. This document follows the code.

## Quality checks

- Fountain performance budgets are enforced by `tests/test_fountain_overhead.py` and `tests/perf/test_fountain_budget.py`.
- Check generated browser assets with `uv run python tools/build_sender_html.py --check`.
- Run the local/CI quality gate through `tools/run_quality_gate.ps1`.

## Repository layout

- `src/`: application package, installed as `hdmi_transfer` through `pyproject.toml`.
- `hdmi_transfer/`: local import bootstrap for scripts run directly from a checkout.
- `tests/`: unit, contract, performance and optional hardware checks.
- `tools/`: repeatable build, diagnostic and validation commands.
- `docs/`: user and developer guides; `docs/images/` holds documentation images and the animated logo.
- `src/web/static/images/`: web application images, included in the Python package.
- `docker/`, `Dockerfile`, `compose*.yaml`: container runtime and startup configuration.
- `sender.html`: generated standalone sender for offline use.

Run the public commands (`hdmi-web`, `hdmi-send`, `hdmi-recv`, `hdmi-calibrate`, `hdmi-bench`, `hdmi-sender`, `hdmi-receiver`) after installing the relevant extras. Runtime output belongs in ignored directories such as `received_files/`.
