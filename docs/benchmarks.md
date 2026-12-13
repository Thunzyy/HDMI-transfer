# HDMI transfer benchmarks

[Back to the README](../README.md) · [Download the measurements](benchmarks.csv) · [Calibration](calibration.md)

On 13 December 2026 we tested two Windows PCs connected by HDMI. The fastest 4 GiB transfer averaged **176.70 MiB/s**. For a long transfer we would start with **`5-60-30-1-zai2g16`**. It delivered 50 GiB in one pass, including the final integrity check.

## Test setup

- **Sender** — Acer Aspire 3 A315-58, Core i7-1165G7, Intel Iris Xe, 16 GB RAM, Kingston NVMe SSD, Windows 11 Home. Chrome ran the local `sender.html` in fullscreen with CPU canvas rendering and WebAssembly.
- **Capture** — Elgato 4K X connected to the receiver by USB. The HDMI input ran at 1920 × 1080 at 60 or 30 Hz. For the 30 Hz runs we checked the actual HDMI timing and set the sender to 30 fps. The laptop’s own panel stayed at 60 Hz.
- **Receiver** — Core i9-13900, 32 GB RAM, Samsung 990 PRO 2 TB NVMe, Windows 11 Pro. DirectShow captured the signal. The receiver used native Rust acceleration for Reed-Solomon. The desktop also had GeForce RTX 5060 and RTX 3050 cards installed. These tests used CPU decoding.

The test harness controlled the sender remotely. The file traveled over HDMI, with receiver feedback disabled. Chrome read repeated slices of a 1 GiB pseudorandom file. For the 50 GiB run, the receiver wrote a single 53,687,091,200-byte file. This exercises the full video and write path. Caching the small source can reduce read latency compared with a large file on a NAS.

## How to read the numbers

**Useful rate** is verified file bytes divided by 1,048,576 and by the receiver’s elapsed seconds. It includes repair passes and file verification. **From Start** includes setup and calibration. After the run we independently reread the entire output and compared its SHA-256 with the expected hash. Neither timer includes that extra read.

Each row below is one transfer. All ten files passed. The first row is the earlier 4 GiB record. The other nine runs total **106 GiB**. All use 5 bpc, 1 px blocks, 16-zone Reed-Solomon and interleaving across two segments.

| File | Code | Data + recovery¹ | Receiver | From Start | Useful rate |
| ---: | :--- | ---: | ---: | ---: | ---: |
| 4 GiB | `5-60-20-1-zai2` | 8 + 2 | 23.18 s | 24.98 s | **176.70 MiB/s** |
| 4 GiB | `5-60-35-1-zai2` | 8 + 3 | 25.47 s | 29.47 s | **160.82 MiB/s** |
| 4 GiB | `5-60-35-1-zai2g16` | 16 + 6 | 25.44 s | 27.34 s | **161.01 MiB/s** |
| 4 GiB | `5-60-35-1-zai2g32` | 32 + 12 | 25.50 s | 28.18 s | **160.63 MiB/s** |
| 4 GiB | `5-60-35-1-zai2g64` | 64 + 23 | 25.68 s | 29.06 s | **159.50 MiB/s** |
| 10 GiB | `5-60-25-1-zai2g16` | 16 + 4 | 58.76 s | 60.63 s | **174.27 MiB/s** |
| 10 GiB | `5-60-25-1-zai2g32` | 32 + 8 | 106.89 s | 109.26 s | **95.80 MiB/s** |
| 50 GiB | `5-60-30-1-zai2g16` | 16 + 5 | 302.54 s | 304.51 s | **169.23 MiB/s** |
| 10 GiB | `5-30-15-1-zai2g16` | 16 + 3 | 109.48 s | 114.01 s | **93.53 MiB/s** |
| 10 GiB | `5-30-15-1-zai2g32` | 32 + 5 | 106.55 s | 109.25 s | **96.11 MiB/s** |

¹ A full segment gets the stated number of data and recovery frames. The sender rounds recovery up to whole frames and adds three more frames to protect the initial manifest. The last segment may be shorter.

## Picking a group size

At 35% redundancy the four 4 GiB runs were within 1% of each other. Median reconstruction time per segment rose from 7.5 ms for eight data frames to 21.2, 43.2 and 86.9 ms for 16, 32 and 64. Bigger groups cover longer bursts of lost frames but also keep more bytes in memory.

- **60 Hz.** The 10 GiB run at 25% with 16 data frames finished in one pass. With 32 data frames the receiver waited a cumulative 10.91 s for write capacity. Its capture ring lost 156 frames, five segments remained incomplete and a full repeat was needed. This is the 95.80 MiB/s result.
- **30 Hz.** With 15% redundancy, 16 data frames require three recovery frames and 32 require five. The larger group carried a higher proportion of useful data. Both runs completed on the first pass.
- **50 GiB.** The 16-frame run completed all 864 segments in 302.54 s despite 68 partially damaged frames. The receiver could keep the valid zones in each frame and recover the missing data without waiting for a repeat. A full segment carried 62,205,964 bytes in 21 frames. At 60 fps that works out to 169.50 MiB/s, so this run reached **99.84% of the rate for that specific setting**. Changing the redundancy changes that ceiling.

An earlier eight-frame run took 560.66 s. Chrome also drew 59.94 versus 54.15 frames/s during seconds 2–54 and capture ring drops fell from 152 to zero. Several conditions changed, so the timings alone cannot tell us how much the larger group helped.

## Reproducing a run

1. Use [the tested revision](https://github.com/Thunzyy/HDMI-transfer/tree/a2487aecf5181a0577eb78383d0b4c84414e0b0d) for the 50 GiB and 30 Hz tests. The 4 GiB record used [21282c2](https://github.com/Thunzyy/HDMI-transfer/commit/21282c2) with `HDMI_TRANSFER_QUEUE_MIB=256` and `HDMI_TRANSFER_WRITE_MIB=576`. The other 60 Hz tests used an intermediate grouped encoder. The CSV includes the sender hash for each run.
2. Follow the [setup guide](getting-started.md). To build the optional native codec with Rust and Cargo installed, run `rustup target add wasm32-unknown-unknown`, then `python tools/build_codec.py` in the project environment before starting the receiver.
3. Set the HDMI output to native 1080p and match the 1 px grid and 5 bpc on both ends. In the offline sender apply the code from the table. For example, `5-60-30-1-zai2g16` selects 5 bpc, 60 fps, 30% redundancy, 1 px, 16 zones, alignment, two interleaved segments and 16 data frames per segment.
4. Send a small file first. If calibration stalls, clear overlays and move the pointer away from the screen edge. Verify a larger file on your own storage before reducing redundancy. Record the number of repairs as well as the final rate.
