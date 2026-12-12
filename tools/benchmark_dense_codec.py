"""Compare identical GF and pixel kernels. Replay saved v3 arrival times if supplied."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

import numpy as np
from hdmi_transfer.adapters.trial_segments import trial_seed
from hdmi_transfer.core.protocols import encoding
from hdmi_transfer.core.protocols import reed_solomon as rs
from hdmi_transfer.core.protocols.fountain import FountainDecoder


def compare(repeats: int = 15) -> dict[str, float]:
    """Report warm medians in ms, checking each implementation byte for byte."""
    results = {}
    rng = np.random.default_rng(42)
    bgr = rng.integers(256, size=(1080, 1920, 3), dtype=np.uint8)

    def bench(label, run, expected=None):
        output = run()
        if expected is not None:
            np.testing.assert_array_equal(output, expected)
        timings = []
        for _ in range(repeats):
            start = time.perf_counter_ns()
            run()
            timings.append(time.perf_counter_ns() - start)
        results[label] = round(statistics.median(timings) / 1e6, 3)
        return output

    for bits, pack in [(4, encoding._pack_rgb444), (5, encoding._pack_rgb555)]:
        lut = np.digitize(np.arange(256), encoding.DECODE_THRESHOLDS[bits]).astype(np.uint8)
        rgb = bgr[..., ::-1]
        ref = bench(f"numba_rgb{bits}", lambda fn=pack, table=lut, grid=rgb: fn(grid, table))
        if rs.NATIVE:
            def native(n=ref.size, table=lut, bpc=bits):
                out = np.empty(n, dtype=np.uint8)
                rs.NATIVE.hdmi_pack(bgr.ctypes.data, table.ctypes.data, out.ctypes.data,
                                    bgr.size // 3, bpc)
                return out
            bench(f"rust_rgb{bits}", native, ref)
    data = rng.integers(256, size=3110341, dtype=np.uint8)
    out = np.empty_like(data)

    def madd(simd=None):
        out.fill(0)
        if simd is None:
            rs._numba_madd(out, data, rs.MUL[117])
        else:
            rs.NATIVE.hdmi_madd(out.ctypes.data, data.ctypes.data, data.size, 117, simd)
        return out

    expected = rs.MUL[117, data]
    bench("numba_gf", madd, expected)
    if rs.NATIVE:
        bench("rust_scalar_gf", lambda: madd(False), expected)
        bench("rust_auto_gf", lambda: madd(True), expected)
    return results


def replay(trace: list, k: int, budget: int) -> dict:
    """Compare first-pass recovery at the same observed positions, ignoring duplicates.

    Trace rows: timestamp, segment, Fountain wire seed, feed time, K, inline.
    This cannot simulate different pacing or the effect of decoder CPU load.
    """
    segments: dict[int, set[int]] = {}
    last = -1
    for _, index, seed, _, chunks, _ in trace:
        if index is None:
            continue
        if index < last:
            break
        last = index
        if chunks == k and trial_seed(k, seed) <= budget:
            segments.setdefault(index, set()).add(seed)
    recovered = 0
    for seeds in segments.values():
        decoder = FountainDecoder(k, 1)
        for seed in sorted(seeds, key=lambda s: trial_seed(k, s)):
            decoder.add_droplet(seed, b"\x00")
            if decoder.is_complete():
                recovered += 1
                break
    return {"observed_segments": len(segments), "k": k, "budget": budget,
            "fountain": recovered, "rs": sum(len(s) >= k for s in segments.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--chunks", type=int, default=11)
    parser.add_argument("--budget", type=int, default=16)
    args = parser.parse_args()
    print(json.dumps(compare()))
    if args.trace:
        print(json.dumps(replay(json.loads(args.trace.read_text()), args.chunks, args.budget)))
