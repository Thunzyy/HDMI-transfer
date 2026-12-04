"""Node contract: browser segments.js must emit the same bytes as the Python encoder."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hdmi_transfer.core.file_handling.stream_manifest import ManifestEntry, encode_manifest
from hdmi_transfer.core.protocols.segmented import SegmentedStreamEncoder
from hdmi_transfer.interfaces.browser_sender import render_protocol_javascript

SENDER = Path(__file__).resolve().parents[1] / "src/interfaces/browser_sender"
PAYLOAD_SIZE = 512
SEGMENT_SIZE = 4096
FRAME_SIZE = 600
NAME = "photos"

# (path, content or None for an empty folder, last_modified_ms)
LAYOUT = [
    ("photos/é/b.bin", bytes(range(256)) * 14, 1_700_000_000_123),
    ("photos/a.txt", b"hello world\n" * 120, 1_600_000_000_000),
    ("photos/empty.dat", b"", 1_500_000_000_000),
    ("photos/vide", None, 1_400_000_000_000),
    ("photos/z.bin", bytes((i * 7 + 3) & 0xFF for i in range(2500)), 1_800_000_000_001),
]


def _function(source: str, name: str) -> str:
    match = re.search(r"  (?:async )?function " + name + r"\(.*?\n  }\n", source, re.S)
    assert match is not None, name
    return match.group(0)


def _app_prelude() -> str:
    source = (SENDER / "app.js").read_text(encoding="utf-8")
    crc_table = source[source.index("  const CRC32_TABLE"):source.index("  function crc32")]
    rsd = source[source.index("  const RSD_C"):source.index("  function robustSolitonCdf")]
    parts = [crc_table, _function(source, "crc32"), _function(source, "computeSHA256"),
             _function(source, "createPRNG"), rsd, _function(source, "robustSolitonCdf"),
             _function(source, "sampleDegree")]
    return "\n".join(parts)


def _expected() -> dict:
    entries = [
        ManifestEntry(p, "dir" if c is None else "file", 0 if c is None else len(c), m)
        for p, c, m in LAYOUT
    ]
    manifest = encode_manifest(entries)
    stream = manifest + b"".join(
        c for p, c, _ in sorted(LAYOUT, key=lambda r: r[0].encode()) if c
    )
    enc = SegmentedStreamEncoder(
        stream, NAME, PAYLOAD_SIZE, SEGMENT_SIZE, manifest_size=len(manifest),
    )
    last = enc.segment_count - 1
    assert last >= 1
    frames = {}
    for index in (0, last):
        frames[str(index)] = [
            hashlib.sha256(f).hexdigest()
            for f in enc.iter_segment_frames(index, 6, FRAME_SIZE)
        ]
    return {
        "manifest": manifest.hex(), "stream_size": len(stream),
        "transfer_id": f"{enc.header.transfer_id:016x}",
        "segment_count": enc.segment_count, "frames": frames,
        "k": {str(i): enc.k(i) for i in (0, last)},
    }


_DRIVER = r"""
const L = %(layout)s;
const hex = (u) => Buffer.from(u).toString('hex');
const sha = (u) => require('crypto').createHash('sha256').update(u).digest('hex');
(async () => {
  const items = L.map(([path, content, lastModified]) => content === null
    ? { path, isDir: true, lastModified }
    : { path, file: new Blob([Buffer.from(content, 'hex')]), lastModified });
  items.reverse();
  const stream = buildStreamManifest(items);
  const P = %(payload)d, S = %(segsize)d, F = %(frame)d;
  const segCount = segmentCount(stream.totalSize, S);
  const out = { manifest: hex(stream.bytes), stream_size: stream.totalSize,
    segment_count: segCount, rootName: stream.rootName, frames: {}, raw: {}, k: {},
    plan: planSegmentSize(P) };
  const seg0 = await readStreamRange(stream, 0, Math.min(S, stream.totalSize));
  const seg0Sha = await computeSHA256(seg0);
  const tid = await computeTransferId(stream.bytes, seg0Sha);
  out.transfer_id = tid.hex;
  const header = { transferId: tid.id, totalSize: stream.totalSize, manifestSize: stream.manifestSize,
    segmentSize: S, segmentCount: segCount, name: %(name)s };
  for (const index of (%(indices)s || [0, segCount - 1])) {
    const content = await readStreamRange(stream, index * S, Math.min((index + 1) * S, stream.totalSize));
    const wrapped = wrapSegment(content, await computeSHA256(content));
    const { K, chunks } = segmentChunks(wrapped, P);
    out.k[index] = K;
    const frames = [], raw = []; let seed = 1;
    for (let pos = 0; pos < %(count)d; pos++) {
      if (pos %% SEG_HEADER_INTERVAL_FRAMES === 0) {
        const f = buildSegmentedHeaderFrame(F, header); raw.push(hex(f)); frames.push(sha(f)); continue;
      }
      const meta = { transferId: tid.id, segmentIndex: index, segmentCount: segCount, segmentSize: S, seed, K };
      const f = buildSegmentedDataFrame(F, meta, buildSegmentedDroplet(chunks, seed));
      raw.push(hex(f)); frames.push(sha(f));
      seed++;
    }
    out.frames[index] = frames; out.raw[index] = raw;
  }
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _run_node(layout, payload, segsize, frame, name, indices=None, count=6) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed for the segments.js contract test")
    script = (
        render_protocol_javascript() + "\n" + _app_prelude() + "\n"
        + (SENDER / "segments.js").read_text(encoding="utf-8") + "\n"
        + _DRIVER % {
            "layout": json.dumps([[p, None if c is None else c.hex(), m] for p, c, m in layout]),
            "payload": payload, "segsize": segsize, "frame": frame, "name": json.dumps(name),
            "indices": json.dumps(indices), "count": count,
        }
    )
    result = subprocess.run([node, "-"], input=script, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_node_output_is_byte_identical_to_python() -> None:
    expected = _expected()
    got = _run_node(LAYOUT, PAYLOAD_SIZE, SEGMENT_SIZE, FRAME_SIZE, NAME)
    assert got["manifest"] == expected["manifest"]
    assert got["stream_size"] == expected["stream_size"]
    assert got["segment_count"] == expected["segment_count"]
    assert got["transfer_id"] == expected["transfer_id"]
    assert got["k"] == expected["k"]
    assert got["frames"] == expected["frames"]
    assert got["plan"] == min(32 * 1024 * 1024, 60000 * PAYLOAD_SIZE - 36)
    assert got["rootName"] == "photos"


def test_root_name_rules() -> None:
    def root(paths):
        layout = [(p, b"x", 1) for p in paths]
        return _run_node(layout, PAYLOAD_SIZE, SEGMENT_SIZE, FRAME_SIZE, "n")["rootName"]

    assert root(["solo.txt"]) == "solo.txt"
    assert root(["d/a", "d/b"]) == "d"
    assert root(["d/a"]) == "d"
    assert root(["a.txt", "b.txt"]) == "files"
    assert root(["d/a", "e/b"]) == "files"


def _run_node_snippet(body: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed for the segments.js contract test")
    script = (
        render_protocol_javascript() + "\n" + _app_prelude() + "\n"
        + (SENDER / "segments.js").read_text(encoding="utf-8") + "\n"
        + "(async () => {\n" + body + "\n})().catch((e) => { console.error(e); process.exit(1); });"
    )
    result = subprocess.run([node, "-"], input=script, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_segment_first_seed_per_pass() -> None:
    got = _run_node_snippet("""
      process.stdout.write(JSON.stringify([
        segmentFirstSeed(0, 50), segmentFirstSeed(1, 50), segmentFirstSeed(2, 50),
        segmentFirstSeed(1, 0xFFFFFFFF), segmentFirstSeed(3, 0x80000000),
      ]));
    """)
    assert got == [1, 51, 101, 1, 0x80000001]
