# Calibration and saved setups

The receiver learns the position and scale of the video grid before accepting a
file. It checks three distinct calibration frames, including their known color
pattern, then saves the sampling geometry. The web interface and CLI default to
**Fountain, 1080p · 1 px, 5 bits per color channel** for native 1080p60.
If the signal is scaled, try **Balanced** with **2 bpc** on both PCs.

## Automatic display setup

On the first launch, **Send** and the standalone **sender.html** select
**Automatic · display**. Move the window to the HDMI output. The sender
reads the screen dimensions, pixel ratio and color depth, then samples
the browser's frame rate. It reuses the last estimate for that display
while checking the current rate. No test file or fullscreen sweep is needed.

| Display reported by the browser | Starting settings |
| --- | --- |
| 1920 × 1080, 24-bit color or higher, at least 50 Hz | 1 px, 5 bpc, 16 zones, 40% redundancy, two interleaved aligned segments |
| Same grid below 50 Hz | 1 px, 5 bpc, 16 zones, 35% redundancy, one segment at a time |
| Other sizes or lower color depth | Balanced, 8 px, 2 bpc, Fountain, 50% redundancy |

Automatic mode caps the rate at 60 fps. It tracks display changes while
idle and keeps up to eight display configurations. Changing a transfer
setting, choosing a preset or entering a receiver code switches to **Manual**.
Existing saved PCs start with their saved settings. To enable automatic
updates for one, select that PC in **Send** and choose **Automatic · display**.

Without a named sender PC, **Receive** checks both automatic grids during
normal calibration. Set **Settings → Without a sender PC → Display setup**
to **Manual** to use a fixed grid. With a saved PC and an offline sender,
match the sender's grid on the receiver.

The browser can report a 1080p desktop even when the HDMI output scales it
to 4K. Check the active signal if calibration fails. Only **Find best settings**
measures the complete path and adds successful trials to the ranking.

## First transfer

1. Connect the HDMI output to the capture card and select the card on the receiver.
2. Match the profile and encoding on both computers. Start the receiver first.
3. Load the file in `sender.html` and click **Start transmission**. Move this window
   to the HDMI display before starting. The full-screen pattern must remain unobstructed.
4. For an offline transfer, wait until the receiver reports **Calibration saved**
   or a verified signal, then press **Enter on the sending computer**. No file data
   is emitted before that first confirmation. The sender needs at least three
   seconds of unobstructed pattern display before accepting Enter.
5. The receiver reconstructs the file and checks its SHA-256 hash. Confirm that
   result before using the received file.

The explicit local test mode with receiver API access confirms calibration
automatically. It requires a newly started reception; a previous completed or
already calibrated session cannot acknowledge a new transfer. Failed or silent
API requests stop the sender with an error, without sending the file.

## Subsequent transfers

With a sender PC selected in Fountain mode and a geometry already saved for it,
the receiver starts on that geometry at once. A connected sender can send data
immediately. Each data frame still carries its own CRC and the file its
SHA-256, so a stale geometry costs time, never a wrong file. If a picture keeps
arriving but nothing decodes for 20 seconds, the receiver goes back to waiting
for the calibration pattern, and a connected sender shows it, then resumes.
**Calibrate** (receiver or sender) always runs a fresh calibration.

Without a sender PC, or for an offline sender's first confirmation, the steps
below still apply.

On the same capture setup, the receiver first tries its saved sampling geometry.
Three new, distinct calibration frames verify that it still works. The expensive
geometry search runs only if those parameters fail.

The offline sender remembers the setup that the user confirmed. With the same
profile, encoding, monitor position and displayed dimensions, it emits a short
one-second verification pattern before continuing automatically. The receiver
can skip this pattern when it already has a matching calibration. The sender
cannot observe the result over a
one-way HDMI connection. If the receiver remains in calibration, stop sending
and recalibrate both sides. No offline completion message proves successful
reception: use the receiver's SHA-256 result.

Entering native browser fullscreen can briefly cover the signal with a browser
notification. After a new successful fullscreen transition, the sender displays
the calibration pattern for five seconds to let that notification clear, then
starts the normal check: one further second for a saved setup, or three seconds
before the first Enter confirmation. Connected mode also starts its calibration
timeout and encoding fallback timers after this settling interval. This is a
display allowance, not an acknowledgement from the receiver. Browser or system
notifications that remain longer still require stopping and recalibrating.

To avoid a second fullscreen prompt, move the sender to the HDMI display
and press **F11 in Chrome on Windows** before starting. Wait for the browser
controls to disappear. When the browser reports fullscreen and the viewport
fills the display, the sender reuses it for calibration, tuning, transfers
and resume, even if Windows reports space reserved for the taskbar.
The browser controls any exit notice, including the `file://` label.
Keep the taskbar, pointer and other overlays off the signal. If the taskbar
stays visible, bring the sender to the foreground and re-enter F11.

Saved geometry reduces repeated computation; it does not increase the physical
refresh rate or guarantee a particular transfer speed.

## Changed setup or failed verification

- **Calibrate without a file**: click **Calibrate** on the receiver, then
  **Calibrate** on the sender. The sender shows the pattern with no file
  selected. The receiver ignores the cached hint, validates three fresh frames,
  saves the geometry, stores the encoding the sender really uses (bpc) in the
  selected sender PC profile, and stops. Offline, press Enter on the sender once
  the receiver shows *Calibrated*; with the receiver API the sender stops by
  itself. The next **Start** (or auto receive) reuses this calibration at once.
- **Sender: Calibrate** also forgets the previous offline confirmation.
- The receiver cache separates device identity, opened source, capture backend,
  video profile, encoding and incoming image dimensions. A changed configuration
  uses another entry. A corrupt or unwritable cache does not prevent calibration.
- The cache is a hint. Even a matching entry is checked against the current signal.

The application does not measure a full bit-error-rate distribution during this
short check. It validates the calibration pattern and then validates each data
frame and the reconstructed file.

## CLI

```bash
hdmi-recv 0 --profile hd1 --mode fountain --bpc 5
hdmi-send payload.bin --profile hd1 --mode fountain --bpc 5 --screen 1
```

The CLI sender also displays the pattern and waits for Enter the first time. An
explicitly confirmed matching display setup gets the short check next time.
Use `--recalibrate` on either command to force a fresh setup. For compatibility
with older senders or specialist diagnostics, `--no-calibration` bypasses that
phase explicitly. Video-file reception keeps its existing playback path.

## Find best settings (tuning)

Choose **Quick** for a first measurement or **Full** to compare more settings.
Use the updated receiver and sender together. The v0.5.0 receiver accepts up
to 15 passes and cannot read a Full sweep.

| Mode | Standalone sender at 1080p60 | Time budget |
| --- | --- | --- |
| Quick · current profile | Uses the selected profile and its fallbacks | Up to 1 minute |
| Quick · 1080p up to 15 bits/pixel | Includes dense trials even from a low-bit profile | Up to 1 minute |
| Full · 1080p | 39 layouts across 52 passes, with a second file for every 1 px layout | Up to 4 minutes |

Full compares 60 and 30 fps on a 60 Hz display. It tries 4 and 5 bpc at
1 px, 2–5 bpc at 2 px, 2–4 bpc at 4 and 6 px, and 1–3 bpc at 8 px.
It includes RGB 5/4/5, aligned and unaligned segments, and an interleaved
pair at the highest rate. At 30 Hz it uses 20 layouts across 27 passes.
The Full option applies to the 1080p profiles from 1 through 8 px.

### Two PCs on separate networks

1. On the receiving PC, open **Settings → Sender PCs**, choose the sending
   computer and check its capture card. Under **Find best settings**, click
   **Start on receiver**. Stay on this page to see progress and the winning
   code. Without a saved PC, choose a card and preset in **Receive** and
   click **Find best settings** there.
2. On the other PC, open the current **sender.html** on the HDMI display.
   Use the same preset. If using the served **Send** page, select **No sender PC**
   for this one-way measurement. No file selection is needed.
3. Choose the measurement mode in **sender.html** and click **Find best settings**.
   The sender sets the mode over HDMI. The receiver detects it automatically
   and displays the trial number and total. Leave the fullscreen image
   unobstructed until the sweep finishes. To cancel, press Escape on the sender
   and click **Stop measurement** in Settings or **Stop** in Receive.
4. Type the code shown on the receiving PC into **Receiver code** on the
   sender and click **Apply**.
   For example, `3-30-15-4` sets Fountain, 3 bpc, 30 fps, 15% redundancy and
   4 px blocks. A three-part code such as `2-30-20` keeps the standard
   8 px grid on Full HD. The receiver applies the winning grid and encoding. If no pass qualifies,
   check the display and preset before retrying. Previous settings are kept.
   After a reload, expand **Receiver code** to enter a result without
   repeating the measurement.

### Switch between measured settings

Each Sender PC keeps its five highest-ranked distinct configurations across
runs. Only successful file trials qualify. Ranking uses the estimated rate
at the recommended redundancy when available, otherwise the measured rate,
weighted by the fraction of expected frames received. The measured rate
reflects the extra parity sent during the sweep. Check the estimate by
timing the payload of a real transfer with the chosen code.

Choose a code in **Receive** or the connected sender to apply it immediately.
In **Settings → Sender PCs**, open the PC and click **Apply** next to a
ranked configuration or a successful result in **Best settings**. This saves
the transfer settings for that PC immediately. **Applied** marks the saved
configuration. **Best** marks the winner of the last measurement.

To prepare an offline transfer, enter the same code on the sender first.
Click **Calibrate** in **Best settings**, then **Calibrate** on the sender.
When the PC page reports **Calibrated**, press Enter on the sender. Select
that PC in **Receive** for the next transfer. With the same capture card,
signal, grid and encoding, Fountain reuses the saved geometry.

For a standalone sender, enter each code once under **Receiver code**.
The sender remembers the five most recently used codes in that browser.
Select the same code on both PCs before starting a transfer.

Each block carries three times the bits per channel (bpc) in RGB, or 14
bits in RGB 5/4/5. With 1 px blocks that is also the number of bits per
pixel. For example, 5 bpc with 2 × 2 blocks carries 15 bits across four
pixels. Select **Advanced → Color depth → Keep selected** to stop when
calibration cannot confirm the chosen depth. **Allow fallback** permits
a lower depth when the sender has receiver feedback.

The sender measures the fullscreen display's refresh rate and caps the
cadence at the preset limit. On a 1080p30 display, the Balanced
sweep with 2 bpc selected compares 4, 6 and 8 px blocks at both 3 and 2 bpc. At 50 Hz
and above the sweep includes selected half-rate trials to account for a
slower capture card. Smaller or slower displays also get a 1 bpc pass.
The Full HD sweep always sends the calibration pattern and binary markers
on the 8 px grid. This lets the receiver find the next pass even when it
cannot read the preceding grid.

For a pixel-accurate HDMI path, choose **4 bpc** on the Balanced sender
before starting the sweep, or select a 1 or 2 px preset. On a Full HD
display at 30 Hz or higher the sweep then tries 4 bpc at 1, 2 and 4 px,
with lower-density fallbacks. At 50 Hz or above it also tests 1 and 2 px
at half rate. Check the **active signal** in the sending PC's display
settings. A 1920 × 1080 desktop upscaled to 4K and captured at 1080p can
lose data. On a clean native 1080p60 link, `4-60-40-1` selects 4 bpc,
60 fps, 40% redundancy and 1 px blocks.

To compare 5 bpc with 4 bpc, select **5 bpc** on the Balanced sender
before the sweep. The 1 px trials at 5 bpc replace the 3 bpc trials at
4 px. The 4 bpc and 2 bpc alternatives remain available. On a 60 Hz
display both 60 and 30 fps are tested. A result such as `5-30-50-1`
uses 5 bpc at 30 fps, 50% redundancy and 1 px blocks. Check a full file
on your own HDMI path before relying on a higher colour depth.

For 4 or 5 bpc at 1 or 2 px, **Advanced → Error correction** can select
Reed-Solomon. Each full segment uses up to 64 source rows. Any K distinct,
intact rows recover K source rows. The zoned variant adds a protected
64-byte table of 16 CRC32 values and recovers each strip independently.
If a strip has a single flipped bit, the receiver locates it with the CRC
and checks the corrected strip. It discards strips that still fail.
Only complete images count towards the confirmation margin.
The segment and file SHA-256 checks still apply. If the offline queue
contains multiple segments, the first pass adds three Reed-Solomon
rows to each segment holding the manifest. Each short repair pass sends
three fresh rows per segment, even with interleaving off. A single
selected segment repeats its full budget. The redundancy control sets
the regular full-pass budget, rounded up to whole rows. For example,
eight source rows need ten transmitted rows at either 20% or 25%,
eleven at 30% or 35%, and twelve at 40%.
Select 2, 4 or 8 segments under **Advanced → Interleaving** to stagger
data and parity. With nine source rows the sender first displays eight
per segment, then returns to each segment for the last row and parity.
Small segments and short repair passes alternate frame by frame.

Codes such as `5-30-20-1-z` carry the selected codec over HDMI.
Use `r` for ordinary Reed-Solomon and `z` for 16 zones. An optional
`a` aligns full segments to the frame payload. An optional `m` selects
**14-bit RGB**. For example, `5-60-25-1-zm` uses 5 red, 4 green and
5 blue bits, 60 fps, 25% redundancy and 16 zones. This option requires
5 bpc, 1 px and Reed-Solomon. Keep Receive on 5 bpc. The receiver
detects the layout from each segmented frame. RGB545 uses the CPU and
preserves the GPU preference for other modes. A final `i2`, `i4` or `i8`
sets the interleaving depth. For example, `5-60-40-1-zai2` selects
aligned segments, 16 zones and two-way interleaving. The sender also
accepts older codes, which turn off interleaving. A code without a suffix
uses the original Fountain format.

For resume, keep the same grid, bit layout, alignment and codec.
Changing the frame payload can change segment boundaries.

In Quick mode the offline sender repeats each full-rate 1 px setting at the end of
the sweep, in reverse order. At 60 Hz this gives 10 trials with 4 bpc
or 11 with 5 bpc enabled. Selecting 5 bpc and Reed-Solomon adds two
14-bit trials at the highest frame rate. With alignment off, the sender
also tries aligned segments in pairs, for up to 15 trials. A paired
trial interleaves its first two segments and keeps the third separate
so the receiver sees both parity tails. If the trial budget fits only
two segments it tests alignment alone. Each combination must pass its
own confirmation. Update both PCs first.
Each repeat sends a new file of up to three 32 MiB segments.
The receiver drops a setting if either pass is missing, fails verification
or lacks margin. It applies the larger redundancy requirement to both
passes. For each fully observed segment it replays the received frame
positions at the proposed redundancy, dropping one more position at a
time. If any replay fails, it raises the budget in five-point steps up
to 65% and rejects the setting if it still fails. This checks the
recorded loss patterns, which can differ from those of a longer file.

The receiver estimates both speeds at the resulting budget. To rank
the pair, it multiplies the lower estimate by the fraction of distinct
frames received across both passes. Each segment counts through its redundant tail, apart
from the last segment, where capture ends as soon as the file verifies.
Duplicate frames count once. This weighting affects selection only. A
single row reports both passes. Half-rate and coarser grids remain alternatives
when the full-rate signal is unreliable.

Use the same grid on both ends when sending a file. After a manual Enter
confirmation in native fullscreen, the sender keeps showing the pattern
for five seconds so the browser notice can clear. A saved confirmation
skips this extra wait.

Each pass sends at least two consecutive segments with a fixed budget of
65% extra droplets. When the display falls behind, the next trial uses a
smaller file so the remaining profiles and final result fit into the minute.
The requested FPS and redundancy stay the same. The receiver verifies the segment hashes and the file
SHA-256. It records how many frames were needed before each segment
decoded. Replaying the worst observed loss pattern at the chunk count of
a 32 MiB segment estimates the overhead for larger transfers. The decoder
uses one byte per chunk for this projection.

The receiver takes the larger requirement from the replay and the measured
segments, adds ten percentage points, rounds up to a multiple of five and
sets a minimum based on the code. Reed-Solomon uses 35% for nine chunks,
35% for ten RGB545 chunks above 30 fps, 30% for eleven chunks and 25%
otherwise. Above 30 fps, aligned segments with eight, nine or ten chunks
keep at least four parity rows. A confirmed 1 px, 5 bpc sweep at up
to 30 Hz can go down to 20% for unaligned 16-zone segments with nine
or ten chunks. This includes RGB545. A 30 fps fallback in a 60 Hz
sweep does not qualify. At 25% redundancy or below, each replayed
Reed-Solomon segment must keep at least two spare intact frames across
both trials. Higher budgets require one spare frame.
Fountain starts at 15% for most sizes.
For nine Fountain chunks, 50% schedules nine source
frames and five parity frames, enough to recover any three losses.
When a full segment has eleven chunks, the minimum
is 40%. This schedules eleven source frames and five parity frames,
enough to recover any three missing frames from that group. For 44 chunks,
25% schedules 44 source frames and eleven parity frames with the same
three-frame guarantee. The sender can still use a lower manual value.
A pass requiring more than 65% is rejected. Ranking starts with estimated
useful speed at the recommended redundancy and applies the delivery
fraction for repeated 1 px trials. The measured speed includes the
full 65% budget and any separate header frames. At 4 or 5 bpc or on the 1 and
2 px grids each data frame carries its own transfer header.
The default manual setting remains 50%. Trial data stays out of the
output directory and history. On the 1 and 2 px grids the offline sweep
uses the same background frame preparation as file transfers.

For long transfers on a native 1080p60 link with 4 bpc and 1 px blocks,
try **85%** in **Redundancy (%)** if short passes leave gaps. That sends
21 frames per full 11-chunk segment and can recover any five missing
frames in that group. At 80%, 20 frames recover any four losses.
Both are manual settings outside the 65% sweep. Check a multi-gigabyte
file on the actual HDMI path before choosing between speed and margin.

### Dense capture and decoding measurements

On 12 December 2026 the Elgato 4K X received a synthetic RGB444 image
at 1920 × 1080 and 60 Hz. Comparing the final sample against all
6,220,800 channel symbols gave the following results on PCFIXE.

| Capture path | Incorrect channel symbols |
| --- | ---: |
| OpenCV DirectShow, device default | 0 |
| GStreamer 1.26.9, mfvideosrc BGR | 0 |
| OpenCV Media Foundation, device default | 2,764,690 |
| FFmpeg DirectShow, default | 2,785,842 |

The direct BGR24 request with FFmpeg and the BGRx request with
GStreamer failed to negotiate. YUY2 and NV12 passed images with symbol
errors in both tools. The GStreamer test checked a static pattern only.
The [full-file measurements](../README.md#measured-file-transfers)
used DirectShow. Other drivers can expose different capture formats.

On a warm local run of `tools/benchmark_dense_codec.py`, multiply-XOR
on a 3,110,341-byte row took 0.27 ms with AVX2, 1.38 ms with Numba and
2.41 ms with scalar Rust. The 1080p pixel packer took 4.29 ms at 4 bpc
and 6.62 ms at 5 bpc with Numba. Scalar Rust took 7.40 and 8.04 ms.
These are medians of 15 iterations per kernel. The receiver uses the
native library for Reed-Solomon only.

Replaying a previous 10 GiB Fountain capture at the first 15 transmitted
positions per 11-chunk segment recovered 318 of 320 full segments with
Fountain and 320 with Reed-Solomon. This comparison fixes the arrival
pattern. A live run can receive a different set of frames.

### Connected diagnostics

On the sending PC, open its profile in the receiver's web interface and click
**Open on sender**. This opens **Send** with that PC selected. Click
**Find best settings** there to start both sides over the network. Leave
**Start on receiver** for the separate-network procedure above.

With HTTP feedback, Full probes up to 30 combinations of grid, color depth
and frame rate at 1080p60. It reserves time for longer verification files
and stops after five successful configurations or when the time budget runs out.

When the sender opens **Send** from the receiver and selects a **Sender PC**,
**Find best settings** can use HTTP feedback. It uses the same display filter,
starts with short probes at 75% redundancy, then verifies the most promising
settings with sustained passes at the proposed redundancy. A slow probe
reduces the size of the validation file to fit the time left. Only a verified
pass can update the profile. **Last measurement** shows the results.

Confirm the chosen settings on several large files on the actual capture
card. A short measurement cannot predict long signal interruptions or
NAS read stalls.

Earlier short-file results, before segmented tuning, are included for context.
Measured on SENTITOPC → Elgato 4K X → PCFIXE (Balanced, 1080p60): 3 bpc reached
1.14 MB/s and 2 bpc 1.25 MB/s, so 2 bpc at 60 fps was kept. A 6 MiB file then
arrived intact in 4.7 s at 1.30 MB/s with no manual step. These are single
measurements on one chain, not a benchmark.

A sender page opened from another machine over plain HTTP is not a secure
browser context, so `crypto.subtle` is missing there: the page hashes files with
its own SHA-256 implementation in that case. The sender pages also opt out of
browser translation, whose prompt would cover part of the pattern.

## Sender PC profiles and auto receive

When several PCs send to the same receiver (for example a work PC and a
personal PC), create one **sender PC** per machine in Settings. A sender PC
keeps its capture device, profile, mode, encoding, frame rate, redundancy and tuning
result, and its own calibration. The settings under **Without a sender PC**
only apply when no sender PC is selected. Pick it in the Receive sidebar; changing a setting there saves
it to that PC.

When a transfer starts, the receiver tries the selected PC's saved geometry
first, then the geometry of the other sender PCs on the same capture card and
profile. If one of them matches the live signal, the receiver switches to that
PC and says so in the log. If none matches, it calibrates as usual. A saved
geometry is still only a hint: three fresh calibration frames must confirm it.

**Auto receive** (switch in the Receive sidebar) keeps the receiver armed for
the selected PC, with or without the page open, and re-arms it after each
file. Stop or Reset pauses it. After 3 receptions in a row that end without a
file, it pauses and shows why. Turn the switch off and on to resume. While it
is on, the web server holds the capture card, so turn it off before using
`hdmi-recv`.

## Storage

- Receiver geometry: `~/.hdmi-transfer/calibration.json` (versioned, up to 64 entries).
- Sender PCs, the selected PC and the auto receive switch: `~/.hdmi-transfer/profiles.sqlite3`.
- CLI preferences and sender confirmation: `~/.hdmi-transfer/settings.json`.
- Browser preferences and offline confirmation: local browser storage. Clearing
  that storage or using another browser requires confirmation again.
- `HDMI_TRANSFER_STATE_DIR` overrides the native state directory.
- Docker Compose persists receiver state in the separate `calibration-state`
  volume mounted at `/app/state`. Received files remain in `received-files`.

## Validation

Run the normal quality gate, then the browser checks:

```powershell
uv run --no-sync powershell -ExecutionPolicy Bypass -File tools/run_quality_gate.ps1
uv run --no-sync pytest tests/browser/test_sender_calibration.py --browser -v
```

The browser checks run real Chrome without a capture device. They exercise
first use, saved setup, explicit recalibration, connected confirmation and silent
or stale receivers; actual canvas calibration pixels are decoded by Python.
Hardware throughput requires a separate measurement on the intended HDMI chain.
