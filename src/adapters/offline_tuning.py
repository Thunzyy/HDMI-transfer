"""One-way HDMI calibration. The sender never needs receiver status or a clock sync."""
from __future__ import annotations

import json
import math
import re
from dataclasses import replace

from hdmi_transfer.adapters.trial_segments import TrialSegments, trial_seed
from hdmi_transfer.application.segmented_receive import SegmentedReceive
from hdmi_transfer.core.config import PROFILES, ResolutionProfile
from hdmi_transfer.domain.protocol_manifest import SEG_INLINE_FIXED
from hdmi_transfer.domain.transfer_defaults import SUPPORTED_BITS_PER_CHANNEL
from hdmi_transfer.core.protocols.encoding import pixels_to_buffer, pixels_to_bytes
from hdmi_transfer.core.protocols.segmented import (
    DATA_HEADER_SIZE, DEFAULT_SEGMENT_SIZE, HEADER_INTERVAL_FRAMES, parse_frame_bytes, segment_k,
)

# Separate CRC-covered tags keep tuning frames out of normal reception.
CONTROL_MAGIC = 0x4843
TRIAL_MAGIC = 0x4854
_TRIAL_NAME = "tuning.bin"


class OfflineTuning:
    """Consume repeated control headers and isolated, fixed-budget v3 passes."""

    def __init__(self, profile: ResolutionProfile = PROFILES["balanced"]) -> None:
        self.control_profile = profile
        self.data_profile = profile
        self.run = None
        self.index = -1
        self.count = 0
        self.bpc = 0
        self.results = []
        self._verified = {}
        self._confirm = set()
        self._session = None

    def feed(self, sampled_bgr, sample_data=None) -> dict | None:
        """Always read control on the original grid, even after an unreadable dense pass."""
        rgb = sampled_bgr[..., ::-1]
        # Control headers use binary symbols even if the current data
        # encoding cannot be decoded. Probe just the tag on ordinary frames.
        if int.from_bytes(pixels_to_bytes(rgb[:1], 1)[:2], "big") == CONTROL_MAGIC:
            marker = parse_frame_bytes(pixels_to_bytes(rgb, 1), 0, magic=CONTROL_MAGIC)
            if marker and marker.header:
                return self._control(marker, rgb.size)
            return None
        if not self._session:
            return None
        if self.data_profile.block_size != self.control_profile.block_size:
            if sample_data is None:
                return None
            rgb = sample_data(self.data_profile)[..., ::-1]
        raw = pixels_to_buffer(rgb, self.bpc)
        frame = parse_frame_bytes(raw, len(raw) - DATA_HEADER_SIZE, magic=TRIAL_MAGIC)
        if not frame or not frame.data or frame.data.k != self._k:
            return None
        if trial_seed(frame.data.k, frame.data.seed) > self._target or not self._store.observe(frame):
            return None
        for event in self._session.feed(frame):
            if event.kind == "complete":
                if event.data["sha256"] == self._hash:
                    self._verified[self.index] = self._store
                self._session = None
            elif event.data.get("state") == "error":
                self._session = None
        return None

    def _control(self, marker, symbols: int) -> dict | None:
        h = marker.header
        try:
            meta = json.loads(h.name)
        except (ValueError, RecursionError):
            return None
        if not isinstance(meta, dict):
            return None
        run, index, count = (meta.get(k) for k in ("run", "index", "count"))
        if not isinstance(run, str) or not re.fullmatch("[0-9a-f]{16}", run):
            return None
        if type(count) is not int or type(index) is not int or not 1 <= count <= 11:
            return None
        if self.run is not None and (run != self.run or count != self.count):
            return None
        if index == count and self.run is not None:
            times = meta.get("elapsed")
            if isinstance(times, list) and len(times) == count:
                return self._finish(times)
            return None
        if not self.index < index < count:
            return None
        bpc, fps, digest = (meta.get(k) for k in ("bpc", "fps", "hash"))
        if type(bpc) is not int or bpc not in SUPPORTED_BITS_PER_CHANNEL or type(fps) is not int or not 1 <= fps <= 360:
            return None
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return None
        if not (2 <= h.segment_count <= 8 and 0 < h.manifest_size < h.segment_size
                <= DEFAULT_SEGMENT_SIZE and h.total_size == h.segment_size * h.segment_count):
            return None
        profile_name = meta.get("profile", self.control_profile.name)
        if not isinstance(profile_name, str):
            return None
        if profile_name == self.control_profile.name:
            profile = self.control_profile
        elif self.control_profile.name == "balanced" and profile_name in ("hd1", "hd2", "hd4", "hd6"):
            profile = PROFILES[profile_name]
            symbols = profile.blocks_per_frame * 3
        else:
            return None
        inline = meta.get("inline", False)
        confirm = meta.get("confirm", False)
        if not isinstance(inline, bool) or not isinstance(confirm, bool):
            return None
        prefix = SEG_INLINE_FIXED + len(_TRIAL_NAME.encode("utf-8")) if inline else DATA_HEADER_SIZE
        payload = symbols * bpc // 8 - prefix
        if payload <= 0 or segment_k(h.segment_size, payload) > 4096:
            return None
        if confirm:
            self._confirm.add(index)
        self.run, self.index, self.count = run, index, count
        self.data_profile = profile
        self.bpc, self._hash = bpc, digest
        self._k = segment_k(h.segment_size, payload)
        self._target = math.ceil(self._k * 1.65)
        self._store = TrialSegments(h.transfer_id)
        self._session = SegmentedReceive(self._store, progress_due=lambda _: False)
        # A control marker carries JSON instead of the filename. Open the
        # trial under the same name as its inline frames, so all transfer
        # fields can be checked exactly as they are for a real file.
        self._session.feed(replace(marker, header=replace(h, name=_TRIAL_NAME)))
        self.results.append(dict(index=index, bpc=bpc, fps=fps, profile=profile.name,
                                 block_size=profile.block_size, inline=inline, ok=False, reason="incomplete"))
        return dict(state="tuning", message=f"Measuring {index + 1}/{count} · {profile.block_size} px · {bpc} bpc · {fps} fps")

    @staticmethod
    def _frames(k: int, inline: bool, extra: int) -> int:
        data = math.ceil(k * ((100 + extra) / 100))
        return data if inline else data + math.ceil(data / (HEADER_INTERVAL_FRAMES - 1))

    def _confirmed_results(self) -> list[dict]:
        """A missing or failed confirmation disqualifies the entire setting."""
        groups = {}
        for row in self.results:
            key = row["index"]
            if key in self._confirm:
                key = (row["profile"], row["bpc"], row["fps"], row["inline"])
            groups.setdefault(key, []).append(row)
        results = []
        for pair in groups.values():
            row = pair[0].copy()
            results.append(row)
            if row["index"] not in self._confirm:
                continue
            if len(pair) != 2 or not all(item["ok"] for item in pair):
                row.update(ok=False, reason="unconfirmed")
                for metric in ("kbps", "estimated_kbps", "segments", "redundancy_pct"):
                    row.pop(metric, None)
                continue
            # Reprice both passes at the larger margin before comparing
            # throughputs. Rounding to whole frames matters at K=9 or 11.
            extra = max(item["redundancy_pct"] for item in pair)
            estimates = []
            for item in pair:
                k = self._verified[item["index"]].samples[0]["chunks"]
                estimates.append(item["kbps"] * self._frames(k, item["inline"], 65)
                                 / self._frames(k, item["inline"], extra))
            row.update(redundancy_pct=extra, segments=sum(item["segments"] for item in pair),
                       kbps=min(item["kbps"] for item in pair), estimated_kbps=round(min(estimates), 1))
        return results

    def _finish(self, times: list) -> dict:
        for row in self.results:
            store = self._verified.get(row["index"])
            elapsed = times[row["index"]]
            if not store or type(elapsed) is not int or not 0 < elapsed <= 60000:
                continue
            projection = store.project_full_segment()
            if not projection:
                continue
            # A fixed pass also tests every shorter prefix. Use the worst
            # verified seed count plus the same headroom as connected tuning.
            ratio = max(s["last_seed"] / s["chunks"] for s in [*store.samples, projection])
            required = (ratio - 1) * 100
            # Keep all 14 RGB555 or 16 RGB444 protected positions at 1 px.
            floor = {9: 50, 11: 40, 44: 25}.get(projection["chunks"], 15)
            extra = max(floor, 5 * math.ceil((required + 10 - 1e-8) / 5))
            if extra > 65:
                row["reason"] = "low margin"
                continue
            k = store.samples[0]["chunks"]

            frames = len(store.samples) * self._frames(k, row["inline"], 65)
            recommended = len(store.samples) * self._frames(k, row["inline"], extra)
            seconds = max(elapsed / 1000, frames / row["fps"])
            size = store.header.total_size - store.header.manifest_size
            rate = size / 1024 / seconds
            row.update(ok=True, reason="", redundancy_pct=extra, segments=len(store.samples),
                       kbps=round(rate, 1), estimated_kbps=round(rate * frames / recommended, 1))
        results = self._confirmed_results()
        best = max((r for r in results if r["ok"]), key=lambda r: r["estimated_kbps"], default=None)
        if best:
            best["selected"] = True
        return dict(state="tuned", best=best, tuning_json=results,
                    message="Measurement complete" if best else "No intact pass with enough margin.")
