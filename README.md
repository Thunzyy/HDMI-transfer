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
- **Large files and folders**. Fountain streams files larger than 4 GiB in verified segments of up to 32 MiB. Drop a folder to keep its structure, including empty folders. The sender shows the file count while scanning and reports read errors.
- **Browser-based reception**: select a capture device, preview the signal, track progress, download files and browse history.
- **Fountain codes**: reconstruct a file from enough packets, even when some video frames are lost.
- **Explicit settings**: choose Balanced, Speed or Quality profiles and configure the encoding.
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
3. On the receiver, open **Receive**, choose the capture card and select **Fountain · Balanced · 2 bpc · Preview Low**.
4. On the sender, choose a small test file and match the receiver’s protocol, profile and encoding settings.
5. Move the sender window to the display connected to the capture card. Click **Start** on the receiver, then **Start transmission** on the sender. The signal must fill the captured display. On the first offline transfer, wait for **Calibration saved** on the receiver, then press **Enter on the sender** to send the file. The confirmed setup is remembered; later transfers use a short verification pattern.
6. Once reception is complete, use **Download** on the receiver. Press **Esc** or **Space** in the sender to stop the repeating stream.

**Need to load the sender over a LAN or test on a single PC?** The [step-by-step guide](docs/getting-started.md) covers both options, display settings and common problems.

See [calibration and saved setups](docs/calibration.md) for automatic confirmation in local test mode, forced recalibration, CLI options and persistent settings.

![Standalone sender ready to send the example file from segment 1](docs/images/offline.png)

## Resume an interrupted transfer

Use **Fountain** for resumable transfers. HDMI carries the signal in one direction. Only the receiver knows which segments it saved.

1. On **Receive**, find your file under **Partial transfers**. Read **Resume at segment N** and keep the partial transfer on disk.
2. On the sender, select the same unchanged file or folder in the same way as before. If you dragged a folder, drag it again. Keep the same segment size and encoding settings.
3. Enter **N** in **Start at segment** above the send button. In the example below, enter **2**. The sender's **Last sent** value records transmission only.
4. Start reception, then click **Resume transmission**. After calibration, 12 extra header frames precede the selected segment. The sender repeats from N through the end until you stop it.
5. Check completion on the receiver, then press **Esc** or **Space** on the sender. If an earlier segment is missing, use its number on the next pass.

![Sender with Start at segment set to 2 of 3 and Resume transmission ready](docs/images/sender.png)

| Goal | Sender setting |
| --- | --- |
| Start from the beginning | Enter **1** and click **Start transmission**. The receiver keeps verified segments. |
| Resume offline | Enter the first missing segment shown on the receiver. Numbering starts at **1**. |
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
| **Balanced** | 1920 × 1080 | 60 | Start here with 8 px blocks |
| 1080p · 6 px (`hd6`) | 1920 × 1080 | 60 | Use a denser grid when 4 px blocks are unreliable |
| 1080p · 4 px (`hd4`) | 1920 × 1080 | 60 | Highest density on a clear Full HD signal |
| Speed | 1920 × 1080 | 240 | A high-refresh-rate HDMI path and compatible capture card |
| Quality | 3840 × 2160 | 30 | Experiments with a 4K-compatible chain |

Selecting Speed does not turn a 60 Hz capture card into a 240 Hz device. See [calibration and signal checks](docs/hardware-setup.md).

## Transfer speeds

These **theoretical encoded-payload ceilings** assume Fountain v2, 2 bits per RGB channel and delivery of every frame at the stated cadence. Balanced, Speed and Quality use 8 px blocks.

| Profile | Resolution / effective FPS assumed | Payload per frame | Theoretical MB/s | Theoretical Mbps |
| --- | --- | ---: | ---: | ---: |
| **Balanced** | 1920 × 1080 / 60 | 24,284 bytes | **1.46** | **11.66** |
| 1080p · 6 px | 1920 × 1080 / 60 | 43,184 bytes | 2.59 | 20.73 |
| 1080p · 4 px | 1920 × 1080 / 60 | 97,184 bytes | 5.83 | 46.65 |
| Speed | 1920 × 1080 / 240 | 24,284 bytes | 5.83 | 46.63 |
| Quality | 3840 × 2160 / 30 | 97,184 bytes | 2.92 | 23.32 |

The browser caps sending at the detected display refresh rate. Speed and Balanced have the same ceiling on a 60 Hz display. Actual throughput depends on capture quality, redundancy, decoding and file reconstruction.

### Measured file transfers

These runs used the standalone sender on SentitoPC, an Elgato 4K X and the receiver on PCFIXE. Each file was generated on the sending PC and verified by SHA-256 on disk. The sender used segmented Fountain at 3 bpc with 15% redundancy and no network feedback. Receiver time starts at detection. Time from Start also includes the fullscreen transition and calibration.

| Source file | Grid | HDMI output | Sender | Receiver time | From Start | Useful rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 GiB | 8 px | 60 Hz | 60 fps | 578.45 s | 585.09 s | 1.77 MiB/s |
| 1 GiB | 4 px | 60 Hz | 60 fps | 147.78 s | 154.44 s | 6.93 MiB/s |
| 1 GiB | 4 px | 60 Hz | 30 fps | 291.58 s | 305.34 s | 3.51 MiB/s |
| 63 MiB | 4 px | 30 Hz | 30 fps | 17.56 s | 31.39 s | 3.59 MiB/s |

The 60 fps rows used a saved calibration. The 30 fps rows included manual confirmation. A repeat at 60 fps with manual confirmation took 161.39 seconds from Start and 147.67 seconds of reception (6.93 MiB/s). In another 1 GiB run, segment 31 needed a retry. Resuming at 31 completed the file in 182.74 seconds from Start. Keep the display clear during transmission and test a large file before lowering redundancy.

### Tuning a 30 Hz display

**Find best settings** works over HDMI alone, including with the standalone **sender.html**. Use **Balanced** on both PCs and choose the capture card in **Receive**. Click **Find best settings** on the receiver first, then on the sender on the HDMI display. After [30–60 seconds](docs/calibration.md#find-best-settings-tuning), enter the receiver's code on the sender and click **Apply**. For example, `2-30-20` selects 2 bpc, 30 fps and 20% redundancy.

At 1080p and 30 Hz the sender compares 4, 6 and 8 px blocks at both 3 and 2 bpc. The receiver verifies consecutive segments and the file SHA-256 before recommending a setting. For example, `3-30-15-4` selects 3 bpc, 30 fps, 15% redundancy and the 4 px grid. Use the same grid on both ends. **Balanced** still uses 8 px blocks. You can select 1 bpc manually.

In **Send** or **sender.html**, select **Fountain** and set **Redundancy (%)** below **Mode**. The default of **50%** schedules about 150 data frames per 100 source chunks in each offline pass. The sender remembers the setting in that browser. **Estimated rate** accounts for the extra frames and periodic segment headers. Only the receiver can confirm successful reconstruction.

At 1080p, 30 fps and 2 bpc, full 32 MiB segments take about 70 seconds at 50%, 66 seconds at 40% and 63 seconds at 35%. These are first-pass estimates. Start at 50% and reduce in steps of five percentage points. Check several large transfers with different files for missing segments and verify the output hashes. Leave a margin above the lowest reliable setting. A second pass can cost more time than a lower percentage saves.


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

## FAQ

### Can I transfer files with just an HDMI cable between two computers?

The receiving computer needs an HDMI input. Most PC HDMI ports are outputs, so an HDMI-to-USB capture card is required.

### Do I need Internet access or a shared network?

Initial installation downloads dependencies. After setup, the file payload travels over HDMI. A local HTML sender and an already-installed receiver can operate without a shared network.

### Is the transfer encrypted?

Video encoding and fountain codes are not encryption. Encrypt the file before sending it if confidentiality is required.

### What throughput should I expect?

See [Transfer speeds](#transfer-speeds): the recommended Balanced configuration has a theoretical ceiling of **1.46 MB/s (11.66 Mbps)** at 60 FPS. Actual file throughput depends on your hardware and protocol overhead; this POC does not guarantee that speed.

### Why is the preview black, or why does decoding fail?

Check the capture source, close other applications using the card, verify the correct HDMI display and return to **Fountain + Balanced + 2 bpc** on both sides. See [troubleshooting](docs/getting-started.md#troubleshooting).

## License

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 Thunzyy.
