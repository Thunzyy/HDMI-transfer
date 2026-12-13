"""Rank only complete passes. Keep the trial rate separate from the projected rate."""

import json

from hdmi_transfer.core.config import PROFILES


def _rate(value):
    return type(value) in (float, int) and 0 < value < 1e12


def trial_preset(row):
    """Return the complete settings of a verified trial, even outside the top five."""
    if (
        not isinstance(row, dict)
        or row.get("ok") is not True
        or row.get("probe")
        or row.get("skipped")
    ):
        return None
    profile = row.get("profile", "balanced")
    bpc, fps, extra = (row.get(k) for k in ("bpc", "fps", "redundancy_pct"))
    if not isinstance(profile, str) or profile not in PROFILES:
        return None
    if not all(type(v) is int for v in (bpc, fps, extra)):
        return None
    if not (
        1 <= bpc <= 5
        and 1 <= fps <= 360
        and 0 <= extra <= 400
        and _rate(row.get("kbps"))
    ):
        return None
    block = PROFILES[profile].block_size
    codec = row.get("codec", "fountain")
    depth, rows = row.get("interleave", 1), row.get("rs_rows", 0)
    if (
        codec not in ("fountain", "rs", "zones")
        or depth not in (1, 2, 4, 8)
        or rows not in (0, 16, 32, 64)
    ):
        return None
    if type(depth) is not int or type(rows) is not int:
        return None
    aligned, mixed = row.get("aligned") is True, row.get("mixed") is True
    if codec != "fountain" and (block > 2 or bpc < 4):
        return None
    if codec == "fountain" and (mixed or aligned or depth != 1 or rows):
        return None
    if mixed and (block != 1 or bpc != 5):
        return None
    settings = {
        "profile": profile,
        "mode": "fountain",
        "bpc": bpc,
        "fps": fps,
        "redundancy_pct": extra,
        "codec": codec,
        "align_segments": aligned,
        "rgb545": mixed,
        "gpu": row.get("gpu") is True,
        "interleave": depth,
        "rs_rows": rows,
    }
    code = f"{bpc}-{fps}-{extra}"
    if profile.startswith("hd"):
        code += f"-{block}"
    if codec != "fountain":
        code += "-z" if codec == "zones" else "-r"
        code += ("a" if aligned else "") + ("m" if mixed else "")
        if depth > 1:
            code += f"i{depth}"
        if rows:
            code += f"g{rows}"
    estimate = row.get("estimated_kbps")
    estimate = estimate if _rate(estimate) else None
    score = estimate or row["kbps"]
    observed, expected = row.get("observed_frames"), row.get("expected_frames")
    if _rate(expected) and _rate(observed):
        score *= min(1, observed / expected)
    return {
        "settings": settings,
        "code": code,
        "kbps": row["kbps"],
        "estimated_kbps": estimate,
        "score": round(score, 3),
        "block_size": block,
    }


def top_presets(previous, results):
    if isinstance(results, str):
        try:
            results = json.loads(results)
        except ValueError:
            return previous
    candidates = [trial_preset(row) for row in results] if isinstance(results, list) else []
    ranked = sorted(
        [p for p in candidates if p] + previous, key=lambda p: p["score"], reverse=True
    )
    distinct = {}
    for preset in ranked:
        distinct.setdefault(tuple(sorted(preset["settings"].items())), preset)
    return list(distinct.values())[:5]
