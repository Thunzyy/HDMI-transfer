<p align="center">
  <img src="docs/images/logo.svg" alt="HDMI Transfer" width="144" />
</p>

<h1 align="center">HDMI Transfer</h1>

<p align="center"><strong>Send files and folders over HDMI, even when the two PCs share no network.</strong></p>

<p align="center">
  <a href="https://zhpwtdtwpzldtyrobkjk.supabase.co/storage/v1/object/public/blog-videos/hdmi-transfer/en/hdmi-transfer-en-56d16882fedb.mp4">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/hdmi-transfer-poster.jpg" />
      <img src="docs/images/hdmi-transfer-demo.webp" width="800" alt="Play the 30-second HDMI Transfer demo with sound" />
    </picture>
  </a>
  <br />
  <a href="https://zhpwtdtwpzldtyrobkjk.supabase.co/storage/v1/object/public/blog-videos/hdmi-transfer/en/hdmi-transfer-en-56d16882fedb.mp4"><strong>Watch the demo with sound</strong> · 30 seconds · 1080p</a>
</p>

<p align="center">
  <a href="https://github.com/Thunzyy/HDMI-transfer/blob/main/sender.html"><strong>Sender HTML</strong></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#resume-an-interrupted-transfer">Resume</a> ·
  <a href="docs/benchmarks.md">Benchmarks</a> ·
  <a href="https://lucas.pgnrd.fr/en/blog/hdmi-transfer-video-file-transfer">Blog EN</a> ·
  <a href="https://lucas.pgnrd.fr/fr/blog/hdmi-transfer-fichiers-par-video">Blog FR</a>
</p>

**50 GiB in just over five minutes, with no retransmission.** The sender opens a single HTML file in Chrome and draws the data as colored pixels. The receiver reads those pixels through an HDMI capture card, reconstructs the file and checks its SHA-256. Only the receiver knows which segments arrived.

<p align="center">
  <img src="docs/images/how-it-works.svg" alt="A browser displays encoded frames. An HDMI cable carries them to a USB capture card on the receiving PC." width="920" />
</p>

## Measured file transfers

Our fastest verified transfer averaged **176.70 MiB/s (185.28 MB/s)** across a 4 GiB file. Here are the best results by file size and refresh rate on the same pair of PCs.

| File | HDMI signal | Receiver time | Useful rate | Sender code |
| ---: | :--- | ---: | ---: | :--- |
| 4 GiB | 1080p60 | 23.18 s | **176.70 MiB/s** | `5-60-20-1-zai2` |
| 10 GiB | 1080p60 | 58.76 s | **174.27 MiB/s** | `5-60-25-1-zai2g16` |
| 50 GiB | 1080p60 | 302.54 s | **169.23 MiB/s** | `5-60-30-1-zai2g16` |
| 10 GiB | 1080p30 | 106.55 s | **96.11 MiB/s** | `5-30-15-1-zai2g32` |

Receiver time includes any repairs and file verification. We also read every output back from disk and compared its SHA-256 with the expected hash. The [test notes](docs/benchmarks.md) include startup times, buffer settings and a run where write stalls led to a second pass.

### Test hardware

| Role | Hardware and software |
| --- | --- |
| Sender | Acer Aspire 3 A315-58 · Intel Core i7-1165G7 · Iris Xe · 16 GB RAM · Kingston NVMe SSD · Windows 11 Home · Chrome |
| Video path | HDMI at 1920 × 1080, 60 or 30 Hz → Elgato 4K X → USB |
| Receiver | Intel Core i9-13900 · 32 GB RAM · Samsung 990 PRO 2 TB NVMe · Windows 11 Pro · DirectShow with native Reed-Solomon acceleration |

All four runs used **5 bits per color channel**, **1 pixel per block** and **16-zone Reed-Solomon** with two interleaved segments. A capture card that resizes the image or changes colors may need larger blocks or fewer color levels.

### How does HDMI compare with a phone camera?

| Method | Receiver | File | Rate | What the clock includes |
| --- | --- | ---: | ---: | --- |
| [AirQR](https://github.com/Thunzyy/AirQR/blob/main/docs/blog/assets/benchmark-iphone-17-pro.csv) · 4 colors, 30 fps | iPhone 17 Pro | 48 KiB | **53.02 kB/s** | First display to confirmation, mean of two times |
| [Lumi’Air](https://get-lumiair.pages.dev/en) · 8 colors, 20 fps | iPhone | 10 MiB | **311.56 kB/s** | Scan only, median of five verified transfers |
| [HDMI Transfer](docs/benchmarks.csv) · 1080p60 | Elgato 4K X | 4 GiB | **185.28 MB/s** | Fastest verified receiver run, including repairs and verification |

Lumi’Air scanned 10 MiB in **33.656 s** at the median. With startup and confirmation, the median rose to **37.002 s** (**283.38 kB/s**). HDMI Transfer reads the digital signal directly. Its 4 GiB run took **23.18 s**, or **24.98 s** including setup and calibration.

The tests used different files and timing windows. The rates above use decimal units (1 MB/s = 1,000 kB/s). The HDMI result corresponds to **176.70 MiB/s** in the table above.

## Quick start

### 1. Start the receiver

Connect the sending PC’s HDMI output to the capture card’s **HDMI IN**, then connect the card to the receiving PC over USB. Most computers only have an HDMI output, so a cable between two ordinary PCs will not work.

Install [Git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/) on the receiver. Clone the current version below. To reproduce the benchmark, see the [build used for the 50 GiB run](https://github.com/Thunzyy/HDMI-transfer/tree/a2487aecf5181a0577eb78383d0b4c84414e0b0d).

```bash
git clone https://github.com/Thunzyy/HDMI-transfer.git
cd HDMI-transfer
```

For HDMI-only use, run `.\start.bat --host 127.0.0.1` on Windows or `sh start.sh --host 127.0.0.1` on Linux and macOS. This keeps the receiver interface on the receiving PC. By default, the launchers also make it available on the LAN without a sign-in.

The first launch installs dependencies. Open the address printed in the terminal, usually [https://localhost:5443](https://localhost:5443). See the [installation guide](docs/getting-started.md) for Docker, HTTP and CLI options.

### 2. Send a small file

1. Copy `sender.html` from the project folder to the sending PC or use **Download raw file** on the **Sender HTML** link above. Open the saved file in Chrome and move the window to the HDMI display.
2. On **Receive**, select the capture card. Keep [**Automatic · display**](docs/calibration.md#automatic-display-setup) enabled on the sender. For native 1080p60 it selects **Fountain**, **1 px** and **5 bpc**. Match those settings on the receiver.
3. Drop a file or folder on the sender. Click **Start** on the receiver, then **Start transmission** on the sender.
4. Keep the pattern fully visible. When the receiver confirms calibration, press **Enter** on the sender. Once the receiver reports completion, press **Esc** on the sender.

<p align="center">
  <img src="docs/images/offline.png" alt="Standalone sender with a file selected and the starting segment set to 1" width="860" />
</p>

### 3. Tune the link

Click **Find best settings** on the receiver first. On the sender, choose [**Quick** or **Full**](docs/calibration.md#find-best-settings-tuning) and click **Find best settings**. Quick takes up to a minute and Full up to four minutes. Enter the receiver’s code on the sender and click **Apply**. This works offline.

For our 50 GiB run we used `5-60-30-1-zai2g16`. That gives each group of 16 data frames five recovery frames. You can adjust **Redundancy (%)** and **Advanced → Parity group** in both **Send** and `sender.html`. The group selector appears for offline Reed-Solomon at 4 or 5 bpc on 1 or 2 px grids up to 1080p. Automatic tuning uses **Standard** groups.

## Resume an interrupted transfer

<p align="center">
  <img src="docs/images/receiver.png" alt="The receiver has saved one segment and shows Resume at segment 2 under Partial transfers" width="860" />
</p>

In **Fountain** mode, open **Receive → Partial transfers**. Select the same unchanged file or folder on the sender and keep the original settings, including the parity group.

| Receiver shows | Enter in **Start at segment or repair code** | What the sender repeats |
| --- | --- | --- |
| Resume at segment 2 | `2` | Segment 2 through the end |
| Repair code, for example `Rabc123:2,5-7` | The complete code from your receiver | Only segments 2, 5, 6 and 7 |

Start reception, then choose **Resume transmission** or **Repair transfer**. The sender repeats the header for 12 frames before resuming. Use the receiver’s progress to decide when to stop. **Last sent** only records what the sender displayed.

## Documentation

- [Installation and troubleshooting](docs/getting-started.md) · [Capture hardware](docs/hardware-setup.md) · [Calibration](docs/calibration.md)
- [Benchmark method and results](docs/benchmarks.md) · [Protocol and architecture](docs/architecture.md) · [Testing](docs/testing.md)
- [English article](docs/blog/hdmi-transfer-video-file-transfer.mdx) · [Article en français](docs/blog/hdmi-transfer-fichiers-par-video.mdx)

HDMI Transfer checks integrity but does not encrypt the signal. Encrypt sensitive files before sending them.

## License

[MIT](LICENSE)
