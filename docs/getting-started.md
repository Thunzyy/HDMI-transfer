# Install and start HDMI Transfer

[Back to the overview](../README.md)

## Docker option

With Docker running, run `docker compose up --build -d --wait`, then open `http://localhost:5000`. No local Python installation is needed. Received files persist in a Docker volume. Physical capture requires access to a capture device inside the container; Docker Desktop does not automatically expose host USB capture cards. For native Linux device mapping, see [hardware setup](hardware-setup.md#docker-on-native-linux).

## Prerequisites

- Receiver PC: Git, [uv](https://docs.astral.sh/uv/getting-started/installation/), the capture-card driver and a suitable USB port.
- Sender PC: a recent browser and an HDMI output. `sender.html` does not require Python.
- Connection: an HDMI cable and an HDMI-to-USB capture card. Two HDMI outputs cannot receive video from each other.
- Python: version 3.11 or later. uv uses `.python-version` and can download Python if needed.

Install uv on Windows:

```powershell
winget install --id=astral-sh.uv -e
```

On macOS with Homebrew:

```bash
brew install uv
```

For Linux and other methods, follow the [official uv instructions](https://docs.astral.sh/uv/getting-started/installation/). Reopen your terminal, then check `uv --version` and `git --version`.

## Repository access

If the repository is private, sign in with an authorized account through Git Credential Manager or GitHub CLI:

```bash
gh auth login
gh repo clone Thunzyy/HDMI-transfer
cd HDMI-transfer
```

With Git authentication already configured:

```bash
git clone https://github.com/Thunzyy/HDMI-transfer.git
cd HDMI-transfer
```

You can also use **Code → Download ZIP** on GitHub. Extract the entire folder and open a terminal there.

## Install and launch the receiver

On Windows:

```powershell
.\start.bat
```

On Linux/macOS:

```bash
sh start.sh
```

Or run the commands directly:

```bash
uv sync --locked --extra web
uv run --no-sync hdmi-web
```

The launchers start over HTTPS when they can, on [https://localhost:5443](https://localhost:5443), and fall back to HTTP on [http://localhost:5000](http://localhost:5000) when they cannot (certificate creation failing, or port 5443 taken). The banner shows the address in use. `.\start.bat --http` or `.\start.bat --https` forces a mode. The launchers run from the project directory, synchronize `.venv` with `uv.lock`, and forward arguments to the server. They stop if installation fails. The first launch may download Python and dependencies; later launches reuse the environment.

The server listens on every network interface by default, so other computers on the LAN can open it; pass `--host 127.0.0.1` to keep it on this computer. Received files are stored in `received_files/` relative to the launch directory. Keep the terminal open; press `Ctrl+C` to stop the server.

On an interactive terminal the server first prints the HDMI Transfer logo with its local and network addresses and the folder for received files. Pass `--no-banner` or set `HDMI_NO_BANNER=1` to print only the addresses; the banner is left out when the output is redirected, as in Docker. Pass `--debug` to see Flask's request log again.

To change the port:

```powershell
.\start.bat --port 5001
```

On POSIX systems, use `sh start.sh --port 5001`. The port applies to the mode in use, so open the address the banner shows.

## Two PCs without a shared network

```text
Sender PC                   Capture card                 Receiver PC
sender.html → HDMI output → HDMI input → USB output → Receive interface
```

1. Install the receiver and copy `sender.html` to the sender PC in advance using an authorized method.
2. Connect the card and its USB cable. Use the driver and USB port required by the manufacturer.
3. In the sender PC's display settings, identify the output connected to the card. Start at 1920 × 1080 and 60 Hz.
4. Open `sender.html` locally, select a small test file and move the browser window to that output. The default mode is **2-PC offline sender**, with no receiver API.
5. Select the card in **Receive**. Leave [**Automatic · display**](calibration.md#automatic-display-setup) enabled on the sender for a first transfer. At native 1080p60 it selects **Fountain**, **1080p · 1 px** and **5 bpc**. Keep **Preview quality: Low** on the receiver.
6. Click **Start** on the receiver, then **Start transmission** on the sender. Allow full-screen mode if prompted. Nothing should cover the signal shown to the capture card. For the first offline transfer, wait for **Calibration saved** on the receiver, then press **Enter on the sending computer**. The saved setup is rechecked briefly on later transfers. See [calibration and saved setups](calibration.md) to force recalibration or use automatic confirmation in local test mode.
7. Wait for **Download**, save the file and stop transmission. Compare SHA-256 hashes of the original and downloaded files to validate the hardware path.

To [measure the best settings](calibration.md#find-best-settings-tuning) without a shared network, click **Find best settings** on the receiver first. In **sender.html** choose **Quick** (up to a minute) or **Full** (up to four minutes), then click **Find best settings**. Enter the receiver's code on the sender and click **Apply**.

In PowerShell:

```powershell
Get-FileHash .\myfile.zip -Algorithm SHA256
```

Run this on both computers for the corresponding files. A browser-only test does not replace this end-to-end check.

## Two PCs on a trusted LAN

To load the sender from the receiver's server, start it as usual with `.\start.bat` (or `sh start.sh`). The banner lists the addresses, `https://…:5443` in HTTPS mode or `http://…:5000` after a fallback to HTTP:

- `Local`: the address on the receiver.
- `Network`: `https://RECEIVER_IP:5443/`, from another computer.
- `Sender`: `https://RECEIVER_IP:5443/sender`, to open on the sender PC.

If the banner shows no `Network` line, use `ipconfig` on Windows to find the receiver's IPv4 address. On first launch Windows may ask whether Python may accept connections; allow it on private networks, or allow the port through the firewall's private-network profile. The server exposes reception, history and downloads; do not publish it directly to the Internet.

The LAN serves the interface. The file is encoded in the browser and carried over HDMI. To avoid a shared LAN entirely, use the local HTML file described above.

## Resume an interrupted transfer

Fountain stores completed segments under `received_files/.partial/` until
the transfer finishes. The standard segment limit is 32 MiB. On compatible
offline Reed-Solomon profiles, **Advanced → Parity group** can set the
segment size to 16, 32 or 64 data frames instead, up to 256 MiB per segment.
The receiver needs space for the pending segments and the assembled file.

On **Receive → Partial transfers**, find the interrupted transfer. Select
the unchanged file or folder in Fountain mode on the sender with the same
settings, including the parity group. Start the receiver. In **Start at
segment or repair code**, choose one of the following options.

- Enter the number from **Resume at segment N** and click **Resume
  transmission**. The sender repeats the header for 12 frames after
  calibration and sends from N through the end. Segment 1 starts over.
- For gaps, enter the complete code shown by the receiver and click
  **Repair transfer**. For example, `Rabc123:2,5-7` requests segments
  2, 5, 6 and 7. The prefix identifies the transfer. Use your own code.

Stop with **Esc** when the receiver finishes. **Last sent** shows what
the sender displayed. Only the receiver can confirm delivery.

### Optional settings

- **Network debugging**. Open the sender with `?receiverApi=1` on the
  receiver server to enable feedback. Select the same file
  or folder again and press Start. The sender asks the receiver which segments
  are missing and sends only those. If the receiver already has every segment
  (it stopped while finishing), the sender shows header frames until the
  receiver has finished the transfer. The sender stops by itself when the
  receiver reports an error for this transfer, or that it already received it.
- **Slow links**. Append `?segmentSize=8388608` to the sender URL for
  an 8 MiB limit. Values from 65536 through 33554432 bytes are supported.
  A smaller limit disables the parity group selector. Resume with the same
  value because it affects the transfer ID.

Partial transfers are listed in the receiver under **Partial transfers**, where
they can be deleted. A transfer is only continued when the files are unchanged
(same paths, sizes, modification times and start of data). Select a folder the
same way each time: the folder picker and a drag-and-drop can give a different
transfer (only a drop keeps empty folders), so resume with the method you
started with.

A transfer that got every segment before the receiver stopped is finished the
next time the receiver starts. A file received again with **Receive again**
in the History is accepted within a few seconds, without restarting the
receiver.

Received folders appear in the History like files: they can be opened in the
file manager and deleted (with everything in them), but not downloaded as one
file. The SHA-256 shown for a single file is the file's own hash, the value
`Get-FileHash` gives; for a folder it is the hash of the whole transfer.

On Windows, a deep folder can exceed the 260-character path limit while it is
received: files are written under `received_files\.partial\<id>\tree\`, about
30 characters longer than their final path. Enable long paths
(`LongPathsEnabled` in the registry, or the "Enable Win32 long paths" policy)
when you send deep folder trees.

## Test with one PC

A loopback test still requires an HDMI output connected to a capture input:

1. Start the receiver.
2. Open `http://localhost:5000/sender/test` to enable the local test API explicitly.
3. Show the sender on the output connected to the card and receive on the same computer.

The sender and receiver share CPU/GPU resources, so this setup may be slower than two separate PCs. See [wiring and calibration](hardware-setup.md).

## Get notified when a transfer completes

Open **Settings → Notifications** on the receiver:

- **Browser notification**: the browser asks for permission once. The notification appears while the Receive page is open, even in a background tab. Browsers only allow it on `https` or `localhost`: on the receiver itself, `http://localhost:5000` is enough. From another PC, start the receiver in HTTPS mode (below).
- **Email**: enter your SMTP server (for example `smtp.gmail.com`, port 587, STARTTLS, with an app password), the sender address and one or more recipients. Click **Send test email**, then **Save email settings**. The receiver sends the email itself, so it also works with Auto receive and no browser open. The email gives the file name, size, duration, speed, SHA-256 result and save path.

The SMTP password is kept in `notifications.json` in the state folder (`~/.hdmi-transfer` by default) and is never shown again by the web interface.

### HTTPS mode

`.\start.bat` (or `sh start.sh`) starts in HTTPS mode by default, and `--https` forces it with no fallback to HTTP. It serves the receiver on `https://<receiver>:5443` with a self-signed certificate created in the state folder (`tls/`). The certificate names `localhost`, the computer name and its LAN address, and is renewed when the address changes. To use your own certificate, pass `--cert cert.pem --key key.pem`.

The first time, the browser of another PC warns that the certificate is not trusted. To trust it once on that PC (Windows), download it from `https://<receiver>:5443/certificate` and run:

```powershell
certutil -user -addstore Root "$HOME\Downloads\hdmi-transfer.crt"
```

Restart the browser. If the receiver's LAN address changes, a new certificate is created and has to be installed again.

## Command-line usage

Install the CLI extras in each relevant clone:

```bash
uv sync --locked --extra all
```

On the receiver:

```bash
uv run --no-sync hdmi-recv 0 --mode fountain --profile hd1 --bpc 5 --output received_files
```

On the sender:

```bash
uv run --no-sync hdmi-send myfile.zip --mode fountain --profile hd1 --bpc 5 --screen 1
```

`0` and `1` are example device and monitor indices; adjust them to your setup. The receiver also accepts `name:Elgato`, `raw:1` or a local video path. Run each command with `--help` for all options.

| Command | Purpose |
| --- | --- |
| `hdmi-web` | Local web interface |
| `hdmi-send` / `hdmi-recv` | CLI transmission / reception |
| `hdmi-sender` / `hdmi-receiver` | Interactive consoles |
| `hdmi-calibrate` | Signal calibration |
| `hdmi-bench` | Software benchmark |

The launchers install only the `web` extra. After using them, run `uv sync --locked --extra all` again for CLI commands, or use `--extra dev` for development tools.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `uv` not found | Install uv and reopen the terminal. |
| `Repository not found` | Check repository access and the signed-in GitHub account. |
| Port 5000 is occupied | Restart with `--port 5001` and use that address. |
| No capture device detected | Check USB and drivers, click **Detect devices**, and close OBS or other apps using the card. |
| Black preview | Check the HDMI input/output, display and capture device; start the sender to produce a signal. |
| Visible frames but unstable decoding | Match protocol/profile/encoding on both sides; return to Fountain + Balanced + 2 bpc, then calibrate. |
| Speed makes no difference | Check the actual negotiated refresh rate throughout the path, including the capture card. |
| Sender continues after reception | Offline mode receives no acknowledgement; stop it manually after **Download**. |
| `/sender/app` returns 404 | Keep `sender.html` at the clone root or regenerate it. |
| CLI or pytest missing after a web launch | Reinstall the `all` or `dev` extra as appropriate. |

## Development and updates

In a clone with no local changes:

```bash
git pull --ff-only
uv sync --locked --extra dev
uv run --no-sync python tools/build_sender_html.py --check
```

`sender.html` is generated from `src/interfaces/browser_sender/`. To rebuild it:

```bash
uv run --no-sync python tools/build_sender_html.py
```

On Windows, run the [quality gate](testing.md):

```powershell
uv run --no-sync powershell -ExecutionPolicy Bypass -File tools/run_quality_gate.ps1
```

This guide does not claim hardware validation on Linux/macOS. Software tests and screenshots do not prove compatibility with every capture card.
