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

A folder or several files selected or dropped in the browser sender are packed
offline by `interfaces/browser_sender/archive.js` (deflate through
`CompressionStream` when it helps, stored otherwise, 65 535 entries max) into a
single `<folder>.zip` or `files.zip`. The archive then follows the normal
single-file path, so the receiver and the wire protocol are unchanged and the
result is received as one `.zip`.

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
- **Find best settings** (browser sender, `tuneBtn` in `app.js`): sends several
  `trial` payloads that the receiver decodes and checks but neither saves nor
  records in history, then writes the best setup into the profile (`bpc`,
  `fps`, `tuned_at`, `tuned_kbps`, `tuning_json`).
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
  receive and download received files. Fine on a trusted network; worth a
  sentence in the README or a token if the receiver runs elsewhere.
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
