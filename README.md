<p align="center">
  <img src="docs/images/logo.svg" alt="HDMI Transfer — file transfer over HDMI video" width="160" />
</p>

<h1 align="center"> HDMI Transfer</h1>

<p align="center"><strong>Send files and folders over HDMI. Resume interrupted transfers without a shared network.</strong></p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11 or later" />
  <img src="https://img.shields.io/badge/Sender-Standalone_HTML-E34F26?logo=html5&amp;logoColor=white" alt="Standalone HTML sender" />
  <img src="https://img.shields.io/badge/Transport-HDMI-7c8aff" alt="HDMI video transport" />
</p>

<p align="center">
  <a href="https://github.com/Thunzyy/HDMI-transfer/releases/latest/download/sender.html">Download sender.html</a> ·
  <a href="#resume-an-interrupted-transfer">Resume a transfer</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#transfer-speeds">Transfer speeds</a> ·
  <a href="docs/getting-started.md">Installation guide</a> ·
  <a href="docs/hardware-setup.md">Hardware setup</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="#faq">FAQ</a>
</p>

**HDMI Transfer** turns files into video frames on the sending PC. On the other PC, a USB capture card reads the HDMI signal and the receiver reconstructs the files. The two computers can stay on separate networks or entirely offline.

**Fastest verified transfer during development on SentitoPC → Elgato 4K X → PCFIXE**

[176.70 MiB/s (185.28 MB/s) for a 4 GiB file](#measured-file-transfers) at native 1080p60. The fastest 10 GiB runs reached **174.27 MiB/s at 60 Hz** and **96.11 MiB/s at 30 Hz** on the same link. All used 5 bpc, 1 px blocks and 16-zone Reed-Solomon with aligned segments interleaved in pairs.

On this setup, try `5-60-30-1-zai2g16` for large files. The [50 GiB transfer](#parity-groups-on-sentitopc-13-december-2026) finished in one pass at **169.23 MiB/s**. For a faster first pass, `5-60-25-1-zai2g16` reached 174.27 MiB/s on 10 GiB. Keep the standard `5-60-30-1-zai2` for existing transfers that started with that code. All reported files passed independent SHA-256 checks.

The screenshots follow a 95 MiB example file. The receiver has saved the first of three segments and shows **Resume at segment 2** under **Partial transfers**.

<p align="center">
  <img src="docs/images/receiver.png" alt="HDMI Transfer receiver: capture device selection, Balanced profile, video preview and file progress" width="1100" />
</p>

## How it works

<p align="center">
  <img src="docs/images/how-it-works.svg" alt="Sender PC encodes a file into video frames; an HDMI cable carries the signal to a capture card; USB carries captured video to the receiver PC, which reconstructs the file" width="1200" />
</p>

1. **Choose** a file in the browser sender or through the command line.
2. **Display** the encoded frames full-screen on the HDMI output connected to the capture card.
3. **Receive** through the local interface, then download the reconstructed file.

## Why HDMI Transfer?

- **Video transport**: move a file between two computers using HDMI and a USB capture card.
- **Standalone sender**: open `sender.html` locally in a browser, with no Python installation on the sending computer.
- **Large files and folders**. Fountain streams files larger than 4 GiB. Standard segments hold up to 32 MiB. Offline Reed-Solomon can group up to 64 data frames per segment. Drop a folder to keep its structure, including empty folders. The sender shows the file count while scanning and reports read errors.
- **Browser-based reception**: select a capture device, preview the signal, track progress, download files and browse history.
- **Fountain codes**: reconstruct a file from enough packets, even when some video frames are lost.
- **Explicit settings**: choose the native 1080p grid, larger blocks or a 4K profile and configure the encoding.
- **CLI tools**: send, receive, calibrate and benchmark for reproducible experiments.

## Quick start

### Docker

```bash
docker compose up --build -d --wait
```

Open **[http://localhost:5000](http://localhost:5000)**

```bash
docker compose stop    # Stop; keep received files
docker compose start  # Start again
```

### Native installation

### 1. Prepare the receiving computer

Install [Git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/), then open a terminal:

```bash
git clone https://github.com/Thunzyy/HDMI-transfer.git
cd HDMI-transfer
```

### 2. Launch

**Windows — PowerShell or terminal:**

```powershell
.\start.bat
```

**Linux / macOS — shell:**

```bash
sh start.sh
```

The launchers install web dependencies into `.venv`, then start the server. The first launch requires access to dependency downloads. Open the address the banner shows and keep the terminal open: **https://localhost:5443** when HTTPS can start, otherwise **http://localhost:5000**. `--https` or `--http` forces a mode. Stop the server with `Ctrl+C`. See [HTTPS mode](docs/getting-started.md#https-mode) to trust the certificate on another PC.

Windows is the automated quality-gate platform. A POSIX launcher is provided for Linux/macOS; capture-card and driver compatibility must be checked on each system.

<details>
<summary>Manual commands, without a launcher</summary>

```bash
uv sync --locked --extra web
uv run --no-sync hdmi-web
```

</details>

### 3. Transfer your first file

1. Connect **sender PC HDMI output → capture card HDMI input → receiver PC USB port**.
2. Download [`sender.html`](https://github.com/Thunzyy/HDMI-transfer/releases/latest/download/sender.html) and copy it to the sending computer using an authorized method, then open it in a browser. It runs in offline mode by default.
3. Open **Receive**, choose the capture card and keep **Preview Low**. The sender starts with [**Automatic · display**](docs/calibration.md#automatic-display-setup), which selects **Fountain · 1080p · 1 px · 5 bpc** for native 1080p60.
4. On the sender, choose a small test file and match the receiver’s protocol, profile and encoding settings.
5. Move the sender window to the display connected to the capture card. Click **Start** on the receiver, then **Start transmission** on the sender. The signal must fill the captured display. On the first offline transfer, wait for **Calibration saved** on the receiver, then press **Enter on the sender** to send the file. The confirmed setup is remembered; later transfers use a short verification pattern.
6. Once reception is complete, use **Download** on the receiver. Press **Esc** or **Space** in the sender to stop the repeating stream.

**Avoid the fullscreen prompt on Windows.** Move Chrome to the HDMI display and press **F11** before starting or resuming. Wait for browser controls to disappear. The sender reuses browser fullscreen, so it skips the second request that triggers the `file://` exit notice. If you start from a normal window, Chrome can still show the notice.

**Need to load the sender over a LAN or test on a single PC?** The [step-by-step guide](docs/getting-started.md) covers both options, display settings and common problems.

See [calibration and saved setups](docs/calibration.md) for automatic confirmation in local test mode, forced recalibration, CLI options and persistent settings.

![Standalone sender ready to send the example file from segment 1](docs/images/offline.png)

## Resume an interrupted transfer

Use **Fountain** for resumable transfers. HDMI carries the signal in one direction. Only the receiver knows which segments it saved.

1. On **Receive**, find your file under **Partial transfers**. Read **Resume at segment N** and keep the partial transfer on disk.
2. On the sender, select the same unchanged file or folder in the same way as before. If you dragged a folder, drag it again. Keep the same segment size and encoding settings.
3. Enter **N** in **Start at segment or repair code** above the send button. In the example below, enter **2**. The sender's **Last sent** value records transmission only.
4. Start reception, then click **Resume transmission**. After calibration, 12 extra header frames precede the selected segment. The sender repeats from N through the end until you stop it. At 4 or 5 bpc or on the 1 and 2 px grids, it alternates full passes and short bursts of fresh correction frames when several segments remain.
5. Check completion on the receiver, then press **Esc** or **Space** on the sender. If an earlier segment is missing, use its number on the next pass.

If the receiver saved later segments after a gap, it can also show a **Repair code** on Receive and under Partial transfers. For example, `Rabc123:2,5-7` requests only segments 2, 5, 6 and 7. Enter the complete code on the sender and click **Repair transfer**. The first six hexadecimal digits help catch a mismatched selection. Use the same files and settings, including the parity group. If the holes are too numerous for a short code, resume at the first missing segment as usual.

During reception the app keeps eight unfinished segments in memory. Temporary files can hold up to 128 more with Reed-Solomon or 64 with Fountain, subject to a shared 2 GiB cap and available disk space. When the cache fills, the receiver favors the Reed-Solomon segments closest to completion. Keep the receiver running to combine those partial segments with later repair frames. After a restart, resume from the first missing segment as above.

![Sender with Start at segment set to 2 of 3 and Resume transmission ready](docs/images/sender.png)

| Goal | Sender setting |
| --- | --- |
| Start from the beginning | Enter **1** and click **Start transmission**. The receiver keeps verified segments. |
| Resume offline | Enter the first missing segment shown on the receiver. Numbering starts at **1**. |
| Retry only gaps | Enter the receiver's `R…` code in the same field. The sender repeats only the listed segments. |
| Reduce the amount to repeat after an interruption | Before the first transfer, open `sender.html?segmentSize=1048576` for 1 MiB segments. Keep that value on resume. |
| Debug automatic feedback on one machine | Open `/sender?receiverApi=1` on the receiver server. The sender can ask for missing segments over HTTP. |

The standalone file and the server's `/sender/app` use the same HTML and JavaScript. The hosted page adds navigation and access to server profiles. Offline sending, manual calibration and segment selection work from the local file. **Sequential** reads the file or ZIP into memory and has no segment resume.

<details>
<summary>Receiver settings and sender profiles</summary>

Use **Settings** on the receiver to manage sender PCs, preview preferences and notifications. Use **Calibrate** in the sender's right sidebar to repeat the signal check.

![Receiver settings for sender profiles, capture preferences and notifications](docs/images/settings.png)

</details>

## Choose your setup

| Goal | Setup |
| --- | --- |
| Two PCs with no shared network | Local `sender.html` + local web receiver |
| Load the sender from the receiver on a trusted LAN | Start the server, then open the `Sender` address it prints |
| Test on one PC with an HDMI capture card | `/sender/test` — explicit local test mode |
| Automate sending or receiving | [CLI commands](docs/getting-started.md#command-line-usage) |

LAN mode uses the network to serve the interface. To avoid any network dependency between the two computers, prepare the standalone HTML file in advance. The local server exposes received files: restrict LAN access to a trusted network.

## Profiles

| Profile | Resolution | Target FPS | When to use it |
| --- | --- | ---: | --- |
| **Balanced** | 1920 × 1080 | 60 | Fallback for scaled signals, with 8 px blocks |
| 1080p · 6 px (`hd6`) | 1920 × 1080 | 60 | Use a denser grid when 4 px blocks are unreliable |
| 1080p · 4 px (`hd4`) | 1920 × 1080 | 60 | Use on a clear Full HD signal |
| 1080p · 2 px (`hd2`) | 1920 × 1080 | 60 | Try when the capture preserves small blocks |
| 1080p · 1 px (`hd1`) | 1920 × 1080 | 60 | Recommended for native 1080p60 with 5 bpc |
| Speed | 1920 × 1080 | 240 | A high-refresh-rate HDMI path and compatible capture card |
| Quality | 3840 × 2160 | 30 | Experiments with a 4K-compatible chain |

Selecting Speed does not turn a 60 Hz capture card into a 240 Hz device. See [calibration and signal checks](docs/hardware-setup.md).

## Transfer speeds

### Theoretical speeds at 2 bpc

These **theoretical encoded-payload ceilings** assume Fountain v2, 2 bits per RGB channel and delivery of every frame at the stated cadence. Balanced, Speed and Quality use 8 px blocks.

| Profile | Resolution / effective FPS assumed | Payload per frame | Theoretical MB/s | Theoretical Mbps |
| --- | --- | ---: | ---: | ---: |
| **Balanced** | 1920 × 1080 / 60 | 24,284 bytes | **1.46** | **11.66** |
| 1080p · 6 px | 1920 × 1080 / 60 | 43,184 bytes | 2.59 | 20.73 |
| 1080p · 4 px | 1920 × 1080 / 60 | 97,184 bytes | 5.83 | 46.65 |
| 1080p · 2 px | 1920 × 1080 / 60 | 388,784 bytes | 23.33 | 186.62 |
| 1080p · 1 px | 1920 × 1080 / 60 | 1,555,184 bytes | 93.31 | 746.49 |
| Speed | 1920 × 1080 / 240 | 24,284 bytes | 5.83 | 46.63 |
| Quality | 3840 × 2160 / 30 | 97,184 bytes | 2.92 | 23.32 |

The browser caps sending at the detected display refresh rate. Speed and Balanced have the same ceiling on a 60 Hz display. Actual throughput depends on capture quality, redundancy, decoding and file reconstruction.

### Measured file transfers

**SentitoPC → Elgato 4K X → PCFIXE** used standalone Chrome and segmented transfers without receiver feedback. The sending PC generated the test files. The receiver reconstructed each file over HDMI and its SHA-256 was independently checked on disk. Useful rate divides the source file size by receiver time, including any repeats. Time from Start also includes preparation and calibration.

#### Manual 4 and 5 bpc at native 1920 × 1080

In **Send** or the standalone **sender.html**, changing **Encoding**, **Redundancy (%)** or the grid switches to manual settings. Under **Advanced**, choose a manual frame rate and block size if needed. Use the same grid and encoding on **Receive**. The frame rate is capped by the display. On a scaled path, try Balanced and 2 bpc on both PCs.

All rows below use 1 px blocks. The 10 GiB source reads the same random 1 GiB file ten times. The 10 GiB destination is a single file verified on disk.

If the receiver reports that part of the calibration pattern is unreadable, move the pointer into the middle of the sender display and clear any overlays. On SentitoPC a visible taskbar covered the bottom of the signal even though Chrome reported fullscreen. Calibration succeeded once the full pattern was visible.

#### Recovery and disk performance

**Advanced → Parity group** is available for offline Reed-Solomon at 4 or 5 bpc on 1 or 2 px grids up to 1080p. Choose **Standard** (the default), **16**, **32** or **64 data frames**. Larger groups share recovery frames across more data. They also take longer to decode and use more memory. The menu limits interleaving to fit the group size.

At 1080p60, `5-60-25-1-zai2g16` sends 16 data frames and four recovery frames per full segment, alternating between two segments. The letter `g` sets the group size. The percentage controls how many recovery frames are added. **Keep the same group size when resuming** so the segment numbers and repair code still refer to the same data. The manual group choice is available in both Send and `sender.html`. Automatic tuning still measures standard groups.

**Advanced → Interleaving** lets an offline Reed-Solomon sender alternate between 2, 4 or 8 segments. The default is **Off**. Larger groups need more memory. They can spread short bursts of missing frames, but prolonged or periodic losses can still affect several segments.

When you send multiple segments offline with Reed-Solomon, the first pass adds three parity rows to each segment that holds the file manifest. This lets the receiver start placing data on disk sooner if it misses part of the header. Each short repair pass sends three fresh parity rows per selected segment even with interleaving off. The sender reuses the segment hashes for that pass. The receiver still verifies every reconstructed segment and the file.

For a single file of at least 64 MiB with a one-segment manifest, the receiver reads back the contiguous data already committed to disk and updates SHA-256 during capture. It stops at gaps, discards the in-memory digest on restart and verifies any remaining bytes before publishing the file. Folders retain the final ordered readback.

The receiver sizes its queue of decoded frames from available memory when capture starts. To set the payload budget manually, set `HDMI_TRANSFER_QUEUE_MIB` to a whole number from 32 to 1024 before launching the receiver. This controls the frame queue only.

For 1 px transfers at 4 or 5 bpc, the web receiver can keep decoding during a slow disk write. It buffers up to 32 verified segments, using at most one eighth of available memory or 640 MiB by default, whichever is smaller. It writes synchronously if available memory is unknown or below 1 GiB. Set `HDMI_TRANSFER_WRITE_MIB` from 0 to 1024 to override the write buffer in MiB. Zero disables it. The receiver finishes pending writes on a normal stop. After a power loss, resume at the first missing segment shown by the receiver. Only segments committed to disk count towards progress.

A separate local 10 GiB storage test on PCFIXE measured 5.7 ms to finalize after incremental verification and 8.20 s for an independent SHA-256 readback. The incremental reads took place during writes. These timings do not measure end-to-end HDMI throughput.

#### Parity groups on SentitoPC (13 December 2026)

Each row below represents one physical HDMI transfer. The sender read repeated slices from a 1 GiB random file. The receiver wrote the entire output, then the test harness independently read it back and checked its SHA-256. Receiver time includes recovery and file verification. Both times exclude the extra independent read. Row counts include data and parity, with three additional rows for the manifest segment.

| File | Code | Rows per full segment | Gaps after first pass | Receiver time | From Start | Useful rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 4 GiB | `5-60-35-1-zai2` | 11 | 0 | 25.47 s | 29.47 s | 160.82 MiB/s |
| 4 GiB | `5-60-35-1-zai2g16` | 22 | 0 | 25.44 s | 27.34 s | 161.01 MiB/s |
| 4 GiB | `5-60-35-1-zai2g32` | 44 | 0 | 25.50 s | 28.18 s | 160.63 MiB/s |
| 4 GiB | `5-60-35-1-zai2g64` | 87 | 0 | 25.68 s | 29.06 s | 159.50 MiB/s |
| 10 GiB | `5-60-25-1-zai2g16` | 20 | 0 | 58.76 s | 60.63 s | 174.27 MiB/s |
| 10 GiB | `5-60-25-1-zai2g32` | 40 | 5 | 106.89 s | 109.26 s | 95.80 MiB/s |
| 50 GiB | `5-60-30-1-zai2g16` | 21 | 0 | 302.54 s | 304.51 s | 169.23 MiB/s |
| 10 GiB | `5-30-15-1-zai2g16` | 19 | 0 | 109.48 s | 114.01 s | 93.53 MiB/s |
| 10 GiB | `5-30-15-1-zai2g32` | 37 | 0 | 106.55 s | 109.25 s | 96.11 MiB/s |

The 4 GiB and 10 GiB runs at 60 Hz used the initial grouped encoder. The 50 GiB and 30 Hz runs used the final single-buffer implementation.

The four 4 GiB runs at 35% differed by less than 1%. Median reconstruction time per segment increased from 7.5 ms for eight data frames to 21.2, 43.2 and 86.9 ms for 16, 32 and 64. On the 10 GiB run with 32 data frames, the write queue stalled for a cumulative 10.91 s and the capture ring lost 156 frames. Five segments were incomplete after the first pass. Another full pass was needed.

The 50 GiB file had the same SHA-256 as in the [earlier endurance run](#sender-timing-and-endurance-13-december-2026). It took 302.54 s with 16 data frames versus 560.66 s with eight. The newer run also had a faster display cadence (59.94 versus 54.15 draws/s during seconds 2–54) and zero capture ring drops versus 152. These conditions changed together, so the timing difference cannot isolate the effect of group size.

At 30 Hz, `5-30-15-1-zai2g32` reached **96.11 MiB/s**. The laptop panel stayed at 60 Hz. Windows reported a 1920 × 1080 HDMI signal at 30 Hz and the sender was set to 30 fps. Both 30 Hz files finished in one pass. Each setting was tested once.

At 60 Hz, 16 data frames plus five recovery frames give a nominal 169.50 MiB/s for full segments on this grid. The measured 169.23 MiB/s is 99.84% of that rate. Other redundancy settings have different limits.

#### Sender timing and endurance (13 December 2026)

These tests used 1080p60, CPU rendering, the 1 px RGB555 grid and automatic receiver buffers. Each run read a 1 GiB pseudorandom file repeatedly and produced one independently verified output file. Draws/s covers seconds 2–54 in Chrome. It counts calls to draw the image, so it can exceed the number of distinct rows received.

| File | Sender / receiver | Sender code | Draws/s | Initial gaps | Receiver time | From Start | Useful rate |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 10 GiB | Previous / previous | `5-60-20-1-zai2` | 54.12 | 25 of 346 | 88.88 s | 90.82 s | 115.21 MiB/s |
| 10 GiB | Updated / previous | `5-60-20-1-zai2` | 54.60 | 29 of 346 | 93.33 s | 95.14 s | 109.72 MiB/s |
| 10 GiB | Updated / previous | `5-60-30-1-zai2` | 54.10 | 8 of 346 | 91.19 s | 93.11 s | 112.29 MiB/s |
| 50 GiB | Updated / previous | `5-60-30-1-zai2` | 54.63 | 75 of 1,727 | 806.66 s | 808.57 s | 63.47 MiB/s |
| 50 GiB | Updated / updated | `5-60-30-1-zai2` | 54.15 | 73 of 1,727 | 560.66 s | 562.61 s | **91.32 MiB/s** |

At eight source rows per segment, the WebAssembly encoder now combines the rows in registers. On PCFIXE, computing one 3,887,875-byte parity row took a median **2.13 ms**, down from **3.49 ms** in 120 alternating comparisons in Node.js. The inputs were already in WebAssembly memory. All outputs matched. The HDMI runs did not establish a speed gain for a complete file. All three 10 GiB runs above needed a short repair pass.

The first 50 GiB run left 75 segments incomplete. The old receiver could retain at most 72. Its sequential repair sweep displaced partial rows before it could use them, leaving all 75 segments incomplete. The next full pass finished the file. The updated receiver keeps more Reed-Solomon entries within the same 2 GiB limit and favors the most complete segments.

On the second 50 GiB run, the updated receiver recovered 72 of 73 missing segments during the short sweep. It completed segment 306 on the next full pass. This run finished **246 seconds earlier**. Both files passed independent SHA-256 checks. The capture ring dropped 119 frames on the first run and 152 on the second, so the two live runs experienced different losses.

Two checks isolated recovery behavior.

* We replayed the first 50 GiB run with the recorded row order, seeds and zone masks, 128-byte payloads and a proportionally scaled disk budget. When duplicate copies were ambiguous, the damaged copy came first. The original receiver still needed 75 segments after the short sweep. The updated receiver completed all of them during that sweep. Both reconstructed the same small test file. Replaying the second recording left 73 segments missing after the short sweep with the original receiver and one with the updated receiver.
* On a separate 4 GiB HDMI run, the test harness admitted at most seven distinct rows for segments 2 through 76 during the initial pass. All 78 incomplete segments recovered on the short sweep. The updated receiver verified the file in 38.21 s at 107.20 MiB/s.

The sender keeps its standard drawing path. Preparing pixels between refreshes yielded 107.78–113.40 MiB/s in three 10 GiB trials. WebGL2 reached 54.93 MiB/s on Intel Iris Xe. A separate worker-rendering trial reached 52.57 MiB/s while the receiver lost 521 frames during storage stalls. Two interrupted trials completed after switching back to standard rendering. Their timings are excluded from this comparison.

#### Storage and sustained throughput · 13 December 2026

The 1080p60 tests below used 5 bpc, 1 px, 16 zones, aligned segments, two-way interleaving and Rust/WebAssembly rendering. The source repeated a generated 1 GiB file four or ten times. All ten output files passed independent SHA-256 checks. The simulated stall lasted 4.25 seconds just before saving the 80th segment to the resume record. The receiver still flushed the data and committed the state for each segment.

| File | Write buffer | Capture queue | Capture drops around the stall | Useful rate |
| --- | ---: | ---: | ---: | ---: |
| 4 GiB | Off | 69 frames | 220 | 66.78 MiB/s |
| 4 GiB | 576 MiB | 69 frames | 0 | 158.64 MiB/s |
| 10 GiB | Off | 64 frames | 167 | 66.88 MiB/s |
| 10 GiB | 616 MiB | 82 frames | 0 | 133.59 MiB/s |

All four runs used `5-60-30-1-zai2`. The 4 GiB pair kept the capture queue at 256 MiB. The 10 GiB runs used automatic capture queue sizing. Drops count frames overwritten in the software capture ring from the last sample before the stall through the first sample at least five seconds after it began. Display cadence and losses elsewhere varied, so the end-to-end rate includes more than the disk delay.

**Separate tests without a simulated delay**

| File | Buffer sizing | Redundancy | Rows per full segment | Initial gaps | Useful rate |
| --- | --- | ---: | ---: | ---: | ---: |
| 4 GiB | Fixed | 10% | 9 | 1 of 139 | 153.06 MiB/s |
| 4 GiB | Fixed | 20% | 10 | 0 of 139 | 176.70 MiB/s |
| 4 GiB | Fixed | 30% | 11 | 0 of 139 | 143.92 MiB/s |
| 10 GiB | Automatic | 20% | 10 | 24 of 346 | 118.03 MiB/s |
| 10 GiB | Automatic | 25% | 10 | 44 of 346 | 109.93 MiB/s |
| 10 GiB | Fixed | 20% | 10 | 80 of 346 | 85.00 MiB/s |

Fixed sizing used 256 MiB for frames and 576 MiB for writes. At a steady 60 fps, ten rows per full segment would carry 177.78 MiB/s for this 10 GiB source. The sender drew 53.54 and 52.94 frames/s between seconds 2 and 54 on the 20% and 25% runs. Both needed repairs. On the final 10 GiB run, successive slow writes filled both buffers. The capture ring dropped 201 frames and the short repair pass reduced 80 missing segments to 19. The next full pass completed the file. For this setup, start with 30% or 35%, which give the same eleven rows. Set 10% manually in **Redundancy (%)** for the nine-row experiment.

#### Reed-Solomon over HDMI · 13 December 2026

Two series of 10 GiB transfers used 5 bpc, 1 px, 16 zones, aligned segments, two-way interleaving, CPU rendering and native 1080p60 HDMI. The receiver used DirectShow and the native decoder. All 346 segments and the file SHA-256 passed verification on every run. The first six runs used the JavaScript pixel converter. The last three used the Rust/WebAssembly converter. The table follows test order. Rows include data and parity for one full segment before the manifest bonus. Initial gaps count segments still missing at least one row in a zone after the first pass.

| Renderer | Sender code | Rows | Initial gaps | Recovery | Receiver time | From Start | Useful rate |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: |
| JS | `5-60-35-1-zai2` | 11 | 0 | One pass | 63.54 s | 65.30 s | 161.16 MiB/s |
| JS | `5-60-30-1-zai2` | 11 | 0 | One pass | 64.06 s | 65.97 s | 159.85 MiB/s |
| JS | `5-60-35-1-zai2` (repeat) | 11 | 0 | One pass | 76.33 s | 78.28 s | 134.15 MiB/s |
| JS | `5-60-40-1-zai2` | 12 | 50 | Another full pass | 142.02 s | 144.00 s | 72.10 MiB/s |
| JS | `5-60-25-1-zai2` | 10 | 3 | Short repair | 73.26 s | 75.27 s | 139.78 MiB/s |
| JS | `5-60-20-1-zai2` | 10 | 1 | Short repair | 74.97 s | 76.88 s | 136.59 MiB/s |
| Wasm | `5-60-35-1-zai2` | 11 | 0 | One pass | 64.00 s | 65.87 s | 160.00 MiB/s |
| Wasm | `5-60-30-1-zai2` | 11 | 0 | One pass | 63.37 s | 65.66 s | **161.59 MiB/s** |
| Wasm | `5-60-35-1-zai2` (repeat) | 11 | 0 | One pass | 63.53 s | 65.42 s | 161.18 MiB/s |

To try the fastest result in this series, enter `5-60-30-1-zai2` under **Receiver code** in **Send** or **sender.html**. Match the 5 bpc, 1 px grid on **Receive**.

Eight source rows per full segment make 20% and 25% equivalent on this grid. The same applies to 30% and 35%. The manifest gets three extra rows once. At 11 rows per full segment, sending all 3,801 scheduled frames at exactly 60 fps would deliver 161.64 MiB/s. The first three runs used that same budget and completed without repairs. On the third run the sender drew 51.4 frames/s between seconds 2 and 54, down from 59.98 on the first run.

All three WebAssembly runs finished in one pass. The 30 GiB took 190.90 seconds of receiver time **(160.92 MiB/s)** or 196.95 seconds including startup and calibration **(155.98 MiB/s)**. Chrome drew 59.44, 60.00 and 59.96 frames/s respectively between seconds 2 and 54. The two series ran under varying load, so the comparison cannot isolate the effect of WebAssembly.

The 40% run encountered long storage delays. One segment write took 4.25 s. The reconstruction queue filled, capture spent 18.03 s waiting for space and the software ring dropped 629 frames. Results reflect the whole system under varying load. The extra redundancy alone cannot explain this slowdown.

**Controlled loss test** · In a separate 1 GiB run, the receiver kept seven of the eight rows needed for the manifest and five for segment 5. The first extra manifest row recovered the header on the initial pass. Repair rows 12, 13 and 14 completed segment 5 on the short pass. All 35 segments and the file SHA-256 verified.

#### Reed-Solomon over HDMI · 12 December 2026

On **Send** or in **sender.html**, select **Fountain**, **5 bpc** and **1080p · 1 px**. Under **Advanced**, choose **Reed-Solomon · 16 zones**. Match the grid and encoding on **Receive**. These measurements used the standalone sender with CPU rendering, DirectShow capture and native decoding. The laptop display stayed at 60 Hz while the HDMI output ran at the indicated rate.

To reproduce the 12 December peak settings, open **Receiver code** and apply `5-60-35-1-zai2` for 60 Hz or `5-30-20-1-zai2` for 30 Hz. Both codes enable **Align segments** and set **Interleaving** to **2 segments**. Match the frame rate to the HDMI signal. Use an updated receiver for either Reed-Solomon option. Older senders and existing Fountain transfers remain supported.

**With two repair rows per segment** · Each run sent 10 GiB at 1080p60 without deliberate losses. Initial gaps count incomplete segments after the first pass.

| Sender code | Initial gaps | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: |
| `5-60-35-1-zai2` | 0 of 346 | 63.62 s | 65.42 s | **160.96 MiB/s** |
| `5-60-35-1-zai2` (repeat) | 41 of 346 | 154.88 s | 156.66 s | 66.12 MiB/s |
| `5-60-25-1-zai2` | 50 of 346 | 161.82 s | 163.75 s | 63.28 MiB/s |

The fastest transfer needed no repairs. The short pass on the repeat recovered 28 of 41 missing segments. The sender began another full pass to recover the remaining 13. Conditions varied between runs, so the peak alone does not measure the effect of the repair update.

At 25%, the receiver was one row short on the first segment, which contains the file manifest. It had to stage 296 other segments before it recovered the manifest. Writing that first segment and placing the staged data took 29.92 seconds.

**Controlled loss tests** · With interleaving off at 35%, the receiver was given only seven of the nine required rows for segment 5 of a 1 GiB file and segment 93 of a 10 GiB file. In both tests, rows 14 and 15 recovered the segment during the short pass. Segment 72 in the 10 GiB run was also three rows short due to natural losses. Row 16 arrived 29.4 seconds after row 15. Both files passed independent SHA-256 checks.

**Earlier runs with incremental verification**, including 30 Hz measurements

| File | Sender code | Recovery | Receiver time | From Start | Useful rate |
| --- | --- | --- | ---: | ---: | ---: |
| 10 GiB | `5-60-35-1-zai2` | One pass | 64.90 s | 66.69 s | **157.78 MiB/s** |
| 10 GiB | `5-60-35-1-zai2` (repeat) | Short repair | 87.63 s | 89.52 s | 116.85 MiB/s |
| 10 GiB | `5-60-40-1-zai2` | Full pass restarted | 132.97 s | 134.85 s | 77.01 MiB/s |
| 10 GiB | `5-60-35-1-z` | Full pass restarted | 116.72 s | 118.50 s | 87.73 MiB/s |
| 10 GiB | `5-30-20-1-zai2` | One pass | 115.06 s | 116.99 s | **89.00 MiB/s** |
| 10 GiB | `5-30-20-1-z` | One pass | 117.88 s | 119.59 s | 86.87 MiB/s |
| 1 GiB | `5-60-35-1-zai2` | One pass | 6.40 s | 8.14 s | 160.00 MiB/s |
| 1 GiB | `5-60-35-1-za` | One pass | 6.49 s | 8.28 s | 157.78 MiB/s |
| 1 GiB | `5-60-35-1-z` | One pass | 7.14 s | 11.22 s | 143.42 MiB/s |
| 1 GiB | `5-60-25-1-z` | One pass | 6.61 s | 8.39 s | 154.92 MiB/s |
| 1 GiB | `5-60-25-1-zi4` | One pass | 6.72 s | 8.73 s | 152.38 MiB/s |
| 1 GiB | `5-60-25-1-zi8` | One pass | 6.79 s | 9.42 s | 150.81 MiB/s |
| 1 GiB | `5-30-20-1-zai2` | One pass | 11.52 s | 13.43 s | 88.89 MiB/s |
| 1 GiB | `5-30-20-1-z` | One pass | 11.74 s | 15.63 s | 87.22 MiB/s |

Each row represents one transfer with incremental verification. These measurements predate the sender's repair hash cache and the second repair row with interleaving off. In the 157.78 MiB/s run, the receiver read back the file during capture and took 4.92 ms to finalize it after writing the last segment. On the repeat, one zone of segment 151 was short of a frame. A short repair recovered it.

With interleaving and alignment off at 35%, segments 52 and 93 were incomplete. Segment 93 needed two more frames and the short repair supplied only one, so another full pass started. The 40% run needed repairs for 19 segments between 40 and 83. Losses varied between trials, so the results do not isolate the effect of redundancy.

In a separate 1 GiB recovery test we deliberately skipped segment 5 of 33. We entered the receiver's repair code in the offline sender. The receiver saw only segment 5 after restart and the file passed an independent SHA-256 check.

**How close to the limit?** At 1080p with 5 bpc and 1 px blocks, a frame carries 3,888,000 bytes before headers. For this file, eight aligned source frames carry 31,102,964 bytes. The 60 Hz profile sends 11 frames per full segment, for a steady-state ceiling of **161.79 MiB/s**. The 30 Hz profile sends 10, for **88.99 MiB/s**. Rounding and the shorter final segment can slightly change a whole-file result.

Dropping one parity frame per segment would raise the 60 Hz ceiling to 177.97 MiB/s. In a replay of the earlier 157.78 and 116.85 MiB/s runs, discarding the last scheduled frame in each of the 345 full segments increased the number needing repairs from 0 to 6 and from 1 to 13. This calculation holds the observed losses fixed. Timing on a live link can change.

#### Earlier runs before incremental verification · 12 December 2026

| File | Sender code | Rendering | Receiver time | From Start | Useful rate |
| --- | --- | --- | ---: | ---: | ---: |
| 10 GiB | `5-60-35-1-z` | CPU | 78.73 s | 80.60 s | **130.06 MiB/s** |
| 10 GiB | `5-60-25-1-z` | CPU | 102.33 s | 104.16 s | 100.07 MiB/s |
| 10 GiB | `5-60-20-1-z` | CPU | 164.43 s | 166.37 s | 62.28 MiB/s |
| 10 GiB | `5-60-35-1-zm` | CPU | 84.32 s | 86.20 s | **121.44 MiB/s** |
| 10 GiB | `5-60-25-1-zm` | CPU | 184.40 s | 186.33 s | 55.53 MiB/s |
| 10 GiB | `5-60-25-1-zm` (repeat) | CPU | 184.28 s | 186.23 s | 55.57 MiB/s |
| 10 GiB | `5-30-20-1-z` | CPU | 126.69 s | 128.53 s | **80.83 MiB/s** |
| 10 GiB | `5-30-35-1-z` | CPU | 147.58 s | 151.61 s | 69.39 MiB/s |
| 1 GiB | `5-30-20-1-zm` | CPU | 13.84 s | 15.60 s | 73.99 MiB/s |
| 1 GiB | `5-60-20-1-zm` | CPU | 9.36 s | 13.39 s | 109.40 MiB/s |
| 10 GiB | `4-60-30-1-r` | CPU | 92.82 s | 94.69 s | 110.32 MiB/s |
| 1 GiB | `5-60-35-1-z` | CPU | 8.13 s | 11.99 s | 125.95 MiB/s |
| 1 GiB | `5-60-35-1-r` | CPU | 13.59 s | 17.73 s | 75.35 MiB/s |
| 1 GiB | `4-60-30-1-ra` | CPU | 8.55 s | 10.30 s | 119.77 MiB/s |
| 1 GiB | `4-60-30-1-r` | CPU | 9.05 s | 13.32 s | 113.15 MiB/s |
| 1 GiB | `4-60-30-1-z` | CPU | 9.08 s | 13.17 s | 112.78 MiB/s |
| 1 GiB | `4-60-30-1-z` | WebGL2 | 9.01 s | 12.90 s | 113.65 MiB/s |
| 1 GiB | `5-60-35-1-z` | WebGL2 | 15.83 s | 17.64 s | 64.69 MiB/s |

Each row is one verified run with DirectShow and native receiver acceleration. The 10 GiB RGB555 runs at 35% and the 30 Hz RGB555 run at 20% each took one pass. At 60 Hz, reducing RGB555 redundancy to 25% left six segments to repair. At 20%, the receiver needed another full pass. The RGB555 runs at 35% were measured before the single-bit correction update.

At 30 Hz, the updated receiver corrected isolated bit errors inside each strip before Reed-Solomon recovery. On the same 1 GiB input at 20%, the number of captured frames with incomplete strips dropped from 166 to 2. On 10 GiB, the new 20% run finished 20.89 seconds faster than the earlier 35% run. Both the redundancy and the receiver changed between those runs.

At 60 Hz, the new RGB545 mode with 35% redundancy delivered all 321 segments in one pass. Both 10 GiB RGB545 runs at 25% needed an extra full pass. The first pass missed 85 segments in one run and seven in the other. The longest segment write took 4.22 s and 0.11 s respectively. Both runs had zero incomplete strips in accepted frames. A short HDMI test cannot predict long write stalls or bursts of dropped frames.

At 4 bpc, one segment needed a repair frame. The 5 bpc GPU run needed two more passes. Rates can change with frame loss, so test a large file on your own link before relying on a short calibration.

The code suffix starts with `r` for Reed-Solomon or `z` for its 16-zone variant. The latter keeps the intact parts of a partially corrupted image. An extra `a` enables **Align segments**, which reduces padding by fitting a whole number of frames into each segment. A final `m` selects **14-bit RGB**. **For resume, keep the same bit layout, alignment, grid and error correction** so the segment boundaries stay the same. The sender still needs only the first missing segment displayed by the receiver.

At 4 bpc the encoder uses all 12 bits per pixel. At 1920 × 1080 that gives 3,110,400 bytes per frame before headers, checksums and redundancy. For an intermediate density, select **5 bpc**, **1 px** and either Reed-Solomon option, then enable **14-bit RGB** in Advanced. This uses 5 red, 4 green and 5 blue bits (3,628,800 bytes per frame), compared with 3,888,000 bytes for the standard 5 bpc layout. Leave Receive at 5 bpc. The receiver detects the layout automatically. Image-only tests at 13 bits also worked, while 16 and 18 bits lost symbols.

#### Fountain baseline · 12 December 2026

The HDMI signal was checked separately from the laptop display, which stayed at 60 Hz. Each row represents one complete transfer. All ten destination hashes matched. The first-pass counts use the captured frame sequence.

| File | Encoding | HDMI output | Sender target | Redundancy | First pass | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 4 bpc | 60 Hz | 60 fps | 40% | 33/33 | 9.66 s | 13.62 s | **106.00 MiB/s** |
| 1 GiB | 5 bpc | 60 Hz | 60 fps | 50% | 29/33 | 11.48 s | 15.49 s | 89.20 MiB/s |
| 10 GiB | 4 bpc | 60 Hz | 60 fps | 40% | 320/321 | 124.54 s | 128.70 s | **82.22 MiB/s** |
| 10 GiB | 5 bpc | 60 Hz | 60 fps | 50% | 275/321 | 148.70 s | 152.93 s | 68.86 MiB/s |
| 1 GiB | 4 bpc | 30 Hz | 30 fps | 45% | 31/33 | 30.74 s | 35.29 s | 33.31 MiB/s |
| 1 GiB | 4 bpc | 30 Hz | 30 fps | 45% | 32/33 | 21.34 s | 23.36 s | 47.99 MiB/s |
| 1 GiB | 5 bpc | 30 Hz | 30 fps | 50% | 31/33 | 18.86 s | 22.99 s | 54.29 MiB/s |
| 1 GiB | 5 bpc | 30 Hz | 30 fps | 50% | 32/33 | 21.55 s | 25.55 s | 47.52 MiB/s |
| 10 GiB | 4 bpc | 30 Hz | 30 fps | 45% | 321/321 | 180.53 s | 184.75 s | **56.72 MiB/s** |
| 10 GiB | 5 bpc | 30 Hz | 30 fps | 50% | 298/321 | 213.62 s | 215.49 s | 47.94 MiB/s |

At 60 Hz the 10 GiB transfer at 4 bpc recovered its only missing segment during the short repair pass. At 5 bpc that pass recovered 45 of 46 missing segments. The next pass recovered the last one. At 30 Hz the shorter runs varied more, so check a large file on your own hardware before lowering redundancy.

The receiver prefers the direct Windows capture device on this Elgato. When forced to use the named FFmpeg input at 1080p60, the receiver was still waiting for calibration after 24 seconds at both 4 and 5 bpc on the 1 px grid. Those checks produced no file rate.

<details>
<summary>Previous 4 and 5 bpc measurements</summary>

| File | Encoding | HDMI output | Sender target | Redundancy | First pass | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 4 bpc | 60 Hz | 60 fps | 40% | 33/33 | 10.01 s | 14.03 s | **102.30 MiB/s** |
| 1 GiB | 5 bpc | 60 Hz | 60 fps | 50% | 29/33 | 12.18 s | 16.30 s | 84.07 MiB/s |
| 1 GiB | 5 bpc | 60 Hz | 30 fps | 50% | 33/33 | 16.41 s | 20.50 s | 62.40 MiB/s |
| 1 GiB | 5 bpc | 30 Hz | 30 fps | 40% | 25/33 | 21.22 s | 23.20 s | 48.26 MiB/s |
| 1 GiB | 5 bpc | 30 Hz | 30 fps | 50% | 31/33 | 19.25 s | 23.38 s | 53.19 MiB/s |
| 1 GiB | 5 bpc | 30 Hz | 30 fps | 60% | 31/33 | 22.53 s | 24.58 s | 45.45 MiB/s |
| 10 GiB | 5 bpc | 60 Hz | 60 fps | 50% | 267/321 | 219.59 s | 223.88 s | 46.63 MiB/s |

At native 30 Hz, the best 5 bpc result was within 0.1 MiB/s of the previous 4 bpc result. At 60 Hz, **4 bpc** remains the better starting point on this setup. At 5 bpc, the 10 GiB run still needed five segments after the short repair pass. The next full pass recovered them. At 6 bpc, even after per-channel calibration, three 1 px test patterns produced 55,288 incorrect channel values out of 18,662,400. The sender offers up to 5 bpc.

**Recovery test with deliberate losses.** In a separate 10 GiB transfer at 4 bpc, 60 fps and 40% redundancy, the test harness discarded selected frames in 20 segments. The first pass delivered 301 of 321 segments. One short repair pass recovered all 20, including 13 restored from temporary files. The file passed SHA-256 verification in 143.06 seconds of reception (71.58 MiB/s).

</details>

#### Earlier 4 bpc runs at native 1920 × 1080

At 4 bpc, each data frame carries transfer metadata. This removes the separate, mostly black header frames during transmission. Use matching sender and receiver builds. The standalone sender and the hosted page can prepare the next frames in background workers while Canvas displays the current segment.

| File | Grid | HDMI output | Sender target | Redundancy | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 1 px | 60 Hz | 60 fps | 40% | 10.85 s | 12.80 s | **94.38 MiB/s** |
| 1 GiB | 1 px | 60 Hz | 60 fps | 40% | 15.12 s | 17.02 s | 67.72 MiB/s |
| 1 GiB | 1 px | 60 Hz | 60 fps | 85% | 14.08 s | 16.05 s | 72.73 MiB/s |
| 1 GiB | 1 px | 30 Hz | 30 fps | 45% | 19.22 s | 23.42 s | **53.28 MiB/s** |
| 10 GiB | 1 px | 60 Hz | 60 fps | 40% | 272.87 s | 274.92 s | 37.53 MiB/s |
| 10 GiB | 1 px | 60 Hz | 60 fps | 85% | 144.96 s | 146.94 s | **70.64 MiB/s** |

At 40%, the fastest 1 GiB run completed in one pass. The repeat needed a short repair pass. The 10 GiB tests used a virtual file with ten copies of the same random 1 GiB source. All 10 GiB went over HDMI and the receiver wrote a single file to disk. These runs used successive development builds. The 85% run included the extra parity equations for 11-chunk segments.

Before the temporary cache was introduced, the first pass at 40% recovered 301 of 321 segments. The remaining 20 exceeded the eight unfinished segments kept in memory, so a second full pass was needed. With **85%** entered manually under **Redundancy (%)**, all 321 segments arrived on the first pass. Try this setting on long transfers if your link regularly drops groups of frames. The offline sweep tests up to 65%. The manual default stays at 50%.

#### Earlier 4 bpc runs with inline headers

| File | Grid | HDMI output | Sender target | Redundancy | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 1 px | 60 Hz | 60 fps | 20% | 13.49 s | 17.24 s | **75.91 MiB/s** |
| 1 GiB | 1 px | 60 Hz | 60 fps | 40% | 14.76 s | 16.49 s | 69.38 MiB/s |
| 1 GiB | 1 px | 30 Hz | 30 fps | 45% | 19.51 s | 23.50 s | **52.49 MiB/s** |
| 1 GiB | 2 px | 60 Hz | 60 fps | 20% | 31.78 s | 35.71 s | 32.22 MiB/s |
| 1 GiB | 2 px | 60 Hz | 60 fps | 25% | 33.52 s | 37.30 s | 30.55 MiB/s |

These are the best full-file results for each setting during development. After the padding and receive queue changes, two 1 px runs at 20% reached 68.13 and 53.84 MiB/s. The latter recovered three segments during the short repair pass. At 40%, two runs reached 65.14 and 68.49 MiB/s on the first pass. The offline tuner chose **`4-60-40-1`** for its extra protection.

At 2 px and 25%, a separate run recovered segment 27 during the short repair pass and finished at 26.35 MiB/s. A manual stop after 12 segments and resume at segment 13 also produced a matching file. Resumed runs and tests with deliberately discarded frames are excluded from the speed table.

#### Earlier 4 bpc runs with separate headers

The best 1 GiB run completed all 33 segments on the first pass at **67.02 MiB/s**. A second run at 20% reached 66.84 MiB/s with a short repeat. The offline tuner chose **`4-60-40-1`** for more correction margin. Both 40% runs reached 59.60 MiB/s. These are measurements on this particular HDMI path.

| File | Grid | HDMI output | Sender target | Redundancy | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 1 px | 60 Hz | 60 fps | 20% | 15.28 s | 19.21 s | **67.02 MiB/s** |
| 1 GiB | 1 px | 60 Hz | 60 fps | 40% | 17.18 s | 20.97 s | 59.60 MiB/s |
| 1 GiB | 1 px | 60 Hz | 30 fps | 30% | 19.36 s | 23.18 s | 52.89 MiB/s |
| 1 GiB | 1 px | 30 Hz | 30 fps | 45% | 20.53 s | 22.20 s | **49.88 MiB/s** |
| 1 GiB | 2 px | 60 Hz | 60 fps | 20% | 38.42 s | 42.42 s | 26.65 MiB/s |
| 63 MiB | 1 px | 30 Hz | 30 fps | 30% | 1.38 s | 5.67 s | 45.65 MiB/s |
| 63 MiB | 2 px | 30 Hz | 30 fps | 25% | 3.59 s | 7.46 s | 17.55 MiB/s |
| 63 MiB | 4 px | 30 Hz | 30 fps | 20% | 13.49 s | 17.37 s | 4.67 MiB/s |

Check the **active HDMI signal** as well as the desktop resolution. The 1 px runs used native 1080p output and capture. A 1080p desktop scaled to a 4K signal can lose the individual pixel values. Keep the pointer, taskbar and notifications off the signal. Use matching sender and receiver builds with 4 bpc support.

The 63 MiB checks cover just two segments. On 1 GiB files a lost segment near the end can cost most of a second pass. At 1 px and 60 Hz, 15% redundancy gave 34.34 MiB/s and two 30% runs gave 35.07 and 59.67 MiB/s. Verify several large files before reducing the margin.

#### Earlier 3 bpc runs

These measurements used 15% redundancy and the earlier display configuration. The grid, encoding, signal and sender implementation changed between the two series.

| Source file | Grid | HDMI output | Sender | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 8 px | 60 Hz | 60 fps | 578.45 s | 585.09 s | 1.77 MiB/s |
| 1 GiB | 4 px | 60 Hz | 60 fps | 147.78 s | 154.44 s | 6.93 MiB/s |
| 1 GiB | 4 px | 60 Hz | 30 fps | 291.58 s | 305.34 s | 3.51 MiB/s |
| 63 MiB | 4 px | 30 Hz | 30 fps | 17.56 s | 31.39 s | 3.59 MiB/s |

The 60 fps rows used a saved calibration. The 30 fps rows included manual confirmation. A repeat at 60 fps with manual confirmation took 161.39 seconds from Start and 147.67 seconds of reception (6.93 MiB/s). In another 1 GiB run, segment 31 needed a retry. Resuming at 31 completed the file in 182.74 seconds from Start. Keep the display clear during transmission and test a large file before lowering redundancy.

### Tuning a 30 Hz display

**Find best settings** works over HDMI alone. Use the same profile on both PCs and choose the capture card in **Receive**. Click **Find best settings** on the receiver first. In the matching **sender.html**, choose [Quick or Full](docs/calibration.md#find-best-settings-tuning) and start the measurement. Quick takes up to a minute. Full compares up to 39 configurations at native 1080p60 in up to four minutes. Enter the receiver's code on the sender and click **Apply**. For example, `2-30-20` selects 2 bpc, 30 fps and 20% redundancy.

At 1080p and 30 Hz the Balanced sweep with 2 bpc selected compares 4, 6 and 8 px blocks at both 3 and 2 bpc. The receiver verifies consecutive segments and the file SHA-256 before recommending a setting. For example, `3-30-15-4` selects 3 bpc, 30 fps, 15% redundancy and the 4 px grid. Use the same grid on both ends. **Balanced** still uses 8 px blocks. You can select 1 bpc manually.

Choose **4 bpc** on the Balanced sender to test 1, 2 and 4 px alongside fallbacks. Choose **5 bpc** to compare 5 and 4 bpc at 1 px. Update both PCs before running a dense sweep. The sender now repeats the fastest 1 px trials at the end with fresh data, for up to 11 trials at 60 Hz with Fountain or 15 with Reed-Solomon. The extra pairs test 14-bit RGB and aligned segments interleaved in groups of two. Both passes must verify. The receiver [replays one additional lost frame](docs/calibration.md#find-best-settings-tuning) at each observed position and increases redundancy if needed. It ranks the slower estimate of each pair using the fraction of frames received.

For a dense Reed-Solomon sweep, select 5 bpc, choose 1 px under **Advanced**, and set **Error correction** before clicking **Find best settings**. The receiver reads the selected code from the HDMI signal. On SentitoPC, the 15-trial sweep took 42.83 seconds and selected `5-60-35-1-z`. The aligned, two-segment profile did not pass both calibration trials. In one trial the receiver saw only seven of the eight distinct frames needed for a segment. Check the result on a large file before relying on its estimated rate.

In earlier tests, an initial 41.32-second sweep selected `5-60-25-1-zm`. After two [10 GiB file tests](#measured-file-transfers) needed another full pass, we raised the 60 Hz RGB545 minimum to 35% for ten source frames. A new 41.30-second sweep selected `5-60-35-1-zm`, which delivered 121.44 MiB/s on 10 GiB. At 30 Hz, a confirmed 16-zone setup can use 20% if both passes have two spare intact frames per replayed segment. You can still set colour depth, frame rate, block size, error correction and redundancy manually in the app or **sender.html**.

In **Send** or **sender.html**, select **Fountain** and set **Redundancy (%)** below **Mode**. The default of **50%** schedules about 150 data frames per 100 source chunks in each full offline pass. The sender remembers the setting in that browser. **Estimated rate** accounts for the extra frames and the header format. Only the receiver can confirm successful reconstruction.

At 1080p, 8 px, 30 fps and 2 bpc, full 32 MiB segments take about 70 seconds at 50%, 66 seconds at 40% and 63 seconds at 35%. These are first-pass estimates. Start at 50% and reduce in steps of five percentage points. Check several large transfers with different files for missing segments and verify the output hashes. Leave a margin above the lowest reliable setting. A second pass can cost more time than a lower percentage saves.


To compare settings on your own hardware, divide the verified file size by the receiver's transfer duration. Record the time from Start separately to include setup and calibration.

**Scale comparison only, not a head-to-head benchmark.** 

| Connection / example configuration | Rate (Mbps) | Equivalent MB/s |
| --- | ---: | ---: |
| Bluetooth Classic, EDR 3 Mb/s mode | 3 | 0.375 |
| **HDMI Transfer — Balanced** | **11.66** | **1.46** |
| HDMI Transfer — Quality | 23.32 | 2.92 |
| HDMI Transfer — Speed | 46.63 | 5.83 |
| Wi-Fi 6 — Intel AX203, 2×2 | 1,200 | 150 |
| USB 3.2 Gen 1 — USB 5Gbps | 5,000 | 625 |

HDMI Transfer demonstrates a video-based file channel when a shared network is unavailable. For routine large-file transfers, a working Wi-Fi/Ethernet connection or suitable USB storage is generally a more practical choice.

### Optional receiver acceleration

The browser includes the Rust WebAssembly encoder and RGB555 pixel converter in **sender.html**. At 5 bpc and 1 px, CPU rendering uses the converter automatically when available. JavaScript remains the fallback. The receiver uses Numba when the optional native library is absent. To build both accelerators from source with Rust and Cargo available, run `rustup target add wasm32-unknown-unknown` followed by `python tools/build_codec.py` from the repository root. Restart the receiver after building. Run `python tools/benchmark_dense_codec.py` for byte-checked local timings.

## FAQ

### Can I transfer files with just an HDMI cable between two computers?

The receiving computer needs an HDMI input. Most PC HDMI ports are outputs, so an HDMI-to-USB capture card is required.

### Do I need Internet access or a shared network?

Initial installation downloads dependencies. After setup, the file payload travels over HDMI. A local HTML sender and an already-installed receiver can operate without a shared network.

### Is the transfer encrypted?

Video encoding and fountain codes are not encryption. Encrypt the file before sending it if confidentiality is required.

### What throughput should I expect?

The [measured transfers](#measured-file-transfers) range from 1.77 MiB/s on the 8 px grid at 3 bpc to 176.70 MiB/s on the 1 px grid at 5 bpc for a 4 GiB file. Your capture card, resolution, refresh rate and error rate determine which settings work.

### Why is the preview black, or why does decoding fail?

Check the capture source, close other applications using the card, verify the correct HDMI display and return to **Fountain + Balanced + 2 bpc** on both sides. See [troubleshooting](docs/getting-started.md#troubleshooting).

## License

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 Thunzyy.
