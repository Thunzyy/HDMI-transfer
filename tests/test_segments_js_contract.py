"""Node contract: browser segments.js must emit the same bytes as the Python encoder."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from itertools import pairwise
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
    result = subprocess.run([node, "-"], input=script, capture_output=True, encoding="utf-8", timeout=60)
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


def _run_node_snippet(body: str, *, extra: str = ""):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed for the segments.js contract test")
    script = (
        render_protocol_javascript() + "\n" + _app_prelude() + "\n"
        + (SENDER / "segments.js").read_text(encoding="utf-8") + "\n"
        + extra + "\n(async () => {\n" + body + "\n})().catch((e) => { console.error(e); process.exit(1); });"
    )
    result = subprocess.run([node, "-"], input=script, capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_targeted_repair_codes_validate_transfer_and_preserve_missing_ranges():
    from hdmi_transfer.application.segmented_receive import repair_code

    tid = 0x1234ABCDEF567890
    code = repair_code(tid, 12, frozenset({0, 2, 3, 7, 8, 10}), 1)
    assert code == "R1234ab:2,5-7,10,12"
    assert repair_code(tid, 12, frozenset(range(10)), 10) is None
    assert repair_code(tid, 12, frozenset(range(12)), None) is None
    assert repair_code(tid, 5000, frozenset({1}), 0) is None
    values = [code, "4", "0", "13", "Rabcdef:2", "R1234ab:3,2", "R1234ab:1-3,3",
              "R1234ab:1-13", "R1234ab:2,5-", "R1234ab:0", "R1234ab:3-1"]
    result = _run_node_snippet(
        (SENDER / "segmented_sender.js").read_text(encoding="utf-8")
        + "const values = " + json.dumps(values) + ";"
        + 'console.log(JSON.stringify(values.map(x => offlineSelection(x, {hex:"1234abcdef567890",segmentCount:12}))));'
    )
    assert result[:2] == [{"indices": [1, 4, 5, 6, 9, 11]}, {"start": 4}]
    assert not any(result[2:])


def test_interleaving_staggers_parity_and_never_starves_a_short_last_segment():
    rows = _run_node_snippet((SENDER / "segmented_sender.js").read_text(encoding="utf-8") + """
      const group = [9, 9, 1].map(K => ({K, pass: 0, sent: 0, target: Math.ceil(K * 1.25)}));
      const rows = [];
      for (let lane = 0; lane >= 0; lane = nextLane(group, lane)) {
        rows.push(lane);
        group[lane].sent++;
        if (rows.length > 26) throw Error("non-terminating group");
      }
      console.log(JSON.stringify(rows));
    """)
    assert rows == [0] * 8 + [1] * 8 + [2] + [0] * 4 + [1] * 4 + [2]


def test_worker_frames_match_synchronous_encoder_on_full_and_repair_passes():
    assert _run_node_snippet((SENDER / "segmented_sender.js").read_text(encoding="utf-8") + """
      const name = "vidéo.bin", payload = 511, frameSize = payload + inlinePrefixSize(name);
      for (const k of [1, 9, 11, 44]) {
        const bytes = Uint8Array.from({length: k * payload - 87}, (_, i) => i * 19);
        const blob = new Blob([bytes]);
        const header = {name, transferId: 99n, segmentSize: bytes.length, totalSize: bytes.length*4,
                        segmentCount: 4, manifestSize: 43};
        const wrapped = wrapSegment(bytes, await computeSHA256(bytes));
        const { K, chunks } = segmentChunks(wrapped, payload);
        fillSegmentPadding(chunks[K - 1], wrapped.length - (K - 1) * payload);
        const inline = inlineSegmentFrame(frameSize, header, 2, K);
        for (const pass of [0, 1, 2]) {
          const {target, seed} = offlinePassPlan(k, Math.ceil(k * 1.4), pass, true);
          const { frames } = await prepareInlineFrames({blob, header, index: 2, frameSize, target, seed});
          if (new Set(frames.map(f => f.buffer)).size !== target) throw Error("shared buffer");
          for (let i = 0; i < target; i++) {
            const expected = inline.render(chunks, segmentWireSeed(K, seed + i));
            if (Buffer.compare(expected, frames[i])) throw Error([k, pass, i]);
          }
        }
      }
      console.log(true);
    """)


def test_offline_repair_reuses_only_the_digest_and_has_identical_wire_bytes():
    source = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js", "segmented_sender.js",
    ))
    assert _run_node_snippet("""
      const name = "repair.bin", original = computeSHA256;
      let hashes = 0;
      computeSHA256 = bytes => { hashes++; return original(bytes); };
      for (const codec of ["rs", "zones"]) {
        for (const size of [51, 8 * 511 - 36, 8 * 511 + 9]) {
          const content = Uint8Array.from({ length: size }, (_, i) => i * 19);
          const blob = new Blob([content]);
          const stream = { totalSize:size, manifestSize:0, entries:[{ kind:"file", offset:0, size, file:blob }] };
          const header = { name, transferId: 31n, segmentSize: size, totalSize: size,
                           manifestSize: 0, segmentCount: 1 };
          const job = { blob, header, index:0, codec, frameSize:511 + inlinePrefixSize(name,codec) };
          const full = await prepareInlineFrames({ ...job, seed:1, target:13 });
          const repair = { ...job, seed:14, target:2 };
          const fresh = await prepareInlineFrames(repair);
          const count = hashes;
          const recycled = new Uint8Array(job.frameSize).fill(0xff).buffer;
          const cached = await prepareInlineFrames({ ...repair, digest:full.digest, buffers:[recycled] });
          if (cached.frames[0].buffer !== recycled) throw Error("buffer was not reused");
          const normal = await readWrappedSegment(stream, header, 0, full.digest);
          if (hashes !== count || full.digest.length !== 32) throw Error("unnecessary hash");
          if (Buffer.compare(normal.wrapped, wrapSegment(content, await original(content)))) throw Error("fallback");
          for (let i = 0; i < repair.target; i++) {
            if (Buffer.compare(fresh.frames[i], cached.frames[i])) throw Error("parity mismatch");
          }
        }
      }
      console.log(hashes === 12);
    """, extra=source)


def test_padding_preserves_data_and_spans_the_hdmi_range_on_every_pass():
    assert _run_node_snippet("""
      for (const n of [0, 1, 23, 4095, 4096, 4097, 24284, 3110400]) {
        const first = new Uint8Array(53+n).fill(17), next = first.slice();
        next.fill(0, 53);
        fillSegmentPadding(first, 53);
        fillSegmentPadding(next, 53);
        if (first.some((v,i) => v !== next[i] || (i < 53 && v !== 17))) throw Error(n);
        if (n >= 4096 && new Set(first.subarray(53, 53+4096)).size < 250) throw Error(n);
      }
      console.log(true);
    """)


def test_inline_droplet_survives_late_join_and_rejects_corruption():
    from hdmi_transfer.application.segmented_receive import SegmentedReceive
    from hdmi_transfer.core.protocols.segmented import DATA_HEADER_SIZE, parse_frame_bytes
    from tests.test_segmented_receive import FakeStore

    raw = bytes(_run_node_snippet("""
      const h = { transferId: 23, totalSize: 12, segmentSize: 6, segmentCount: 2,
                  manifestSize: 3, name: "vidéo.bin" };
      const frame = inlineSegmentFrame(512, h, 1, 1);
      const content = Uint8Array.from([9, 8, 7, 6, 5, 4]);
      const {chunks} = segmentChunks(wrapSegment(content, await computeSHA256(content)), frame.payload.length);
      console.log(JSON.stringify(Array.from(frame.render(chunks, 89))));
    """))
    capacity = len(raw) - DATA_HEADER_SIZE
    frame = parse_frame_bytes(raw, capacity)
    assert frame.header.name == "vidéo.bin" and frame.data.segment_index == 1
    assert frame.header.transfer_id == frame.data.transfer_id == 23
    for pos in (0, 3, 31, 33, 37, 41, 43, 52, 60, 511):
        bad = bytearray(raw)
        bad[pos] ^= 1
        assert parse_frame_bytes(bad, capacity) is None
    assert parse_frame_bytes(raw[:-1], capacity) is None
    store = FakeStore()
    store.preset(frame.header, {0})
    session = SegmentedReceive(store, progress_due=lambda _: True)
    events = session.feed(frame)
    assert events[-1].kind == "complete"
    assert store.partials[23].written == {1: bytes([9, 8, 7, 6, 5, 4])}


def test_rs_first_pass_protects_manifest_without_reusing_seeds():
    plans = _run_node_snippet("""
      console.log(JSON.stringify([[true,true], [true,false], [false,true]].map(([multi,manifest]) =>
        Array.from({length:5}, (_,pass)=>offlinePassPlan(8, 10, pass, multi, true, manifest)))));
    """, extra=(SENDER / "segmented_sender.js").read_text(encoding="utf-8"))
    assert [p["target"] for p in plans[0]] == [13, 3, 10, 3, 10]
    assert [p["target"] for p in plans[1]] == [10, 3, 10, 3, 10]
    assert [p["target"] for p in plans[2]] == [10] * 5
    for series in plans:
        for first, second in pairwise(series):
            assert first["seed"] + first["target"] == second["seed"]


def test_sender_paces_non_divisible_rates_without_catching_up_after_stalls():
    results = _run_node_snippet("""
      console.log(JSON.stringify([24, 30, 45, 50].map(fps => {
        let t = 0, sent = 0;
        for (let n = 1; n <= 600; n++) {
          const next = nextFrameTime(t, n * 1000 / 60, fps);
          if (next !== t) sent++;
          t = next;
        }
        const stalled = nextFrameTime(t, 12000, fps);
        return [sent, stalled, nextFrameTime(stalled, 12001, fps)];
      })));
    """, extra=(SENDER / "segmented_sender.js").read_text(encoding="utf-8"))
    assert results == [[10 * fps, 12000, 12000] for fps in (24, 30, 45, 50)]


def test_repair_sweeps_are_short_and_send_new_equations_only():
    result = _run_node_snippet((SENDER / "segmented_sender.js").read_text(encoding="utf-8") + """
      console.log(JSON.stringify([true, false].map(repair =>
        Array.from({length: 6}, (_, i) => offlinePassPlan(44, 53, i, repair)))));
    """)
    assert [p["target"] for p in result[0]] == [53, 5] * 3
    assert [p["target"] for p in result[1]] == [53] * 6
    for plans in result:
        for before, after in pairwise(plans):
            assert before["seed"] + before["target"] == after["seed"]


def test_wire_seed_matches_trial_positions() -> None:
    from hdmi_transfer.adapters.trial_segments import trial_seed
    got = _run_node_snippet("""
      console.log(JSON.stringify([9,10,11,12,44].map(k =>
        Array.from({length: 400}, (_, i) => segmentWireSeed(k, i+1)))));
    """)
    assert got == [[trial_seed(k, i) for i in range(1, 401)] for k in (9, 10, 11, 12, 44)]


def test_segment_first_seed_per_pass() -> None:
    got = _run_node_snippet("""
      process.stdout.write(JSON.stringify([
        segmentFirstSeed(0, 50), segmentFirstSeed(1, 50), segmentFirstSeed(2, 50),
        segmentFirstSeed(1, 0xFFFFFFFF), segmentFirstSeed(3, 0x80000000),
      ]));
    """)
    assert got == [1, 51, 101, 1, 0x80000001]


def test_read_stream_range_beyond_4_gib_slices_exact_bounds() -> None:
    big_a, big_b, seg = 5 * 1024 ** 3 + 123, 10_000, 4096
    got = _run_node_snippet("""
      const reads = [];
      const fake = (name, size, fill) => {
        const file = new Blob([new Uint8Array(1)]);
        Object.defineProperty(file, 'size', { value: size });
        file.slice = (start, end) => {
          reads.push([name, start, end]);
          return new Blob([new Uint8Array(end - start).fill(fill)]);
        };
        return file;
      };
      const stream = buildStreamManifest([
        { path: 'big/b.bin', file: fake('b', %(b)d, 2), lastModified: 1 },
        { path: 'big/a.bin', file: fake('a', %(a)d, 1), lastModified: 1 },
      ]);
      const aEnd = stream.manifestSize + %(a)d;
      const start = Math.floor(aEnd / %(seg)d) * %(seg)d;
      const out = await readStreamRange(stream, start, start + %(seg)d);
      const tail = await readStreamRange(stream, stream.totalSize - 7, stream.totalSize);
      process.stdout.write(JSON.stringify({
        manifestSize: stream.manifestSize, totalSize: stream.totalSize, start, reads,
        length: out.length, split: out.indexOf(2), lastA: out[out.indexOf(2) - 1],
        tail: Array.from(tail),
      }));
    """ % {"a": big_a, "b": big_b, "seg": seg})
    m, start = got["manifestSize"], got["start"]
    a_end = m + big_a
    assert got["totalSize"] == m + big_a + big_b
    assert start > 2 ** 32 and start - m > 2 ** 32
    assert got["reads"] == [
        ["a", start - m, big_a],
        ["b", 0, start + seg - a_end],
        ["b", big_b - 7, big_b],
    ]
    assert got["length"] == seg and got["split"] == a_end - start and got["lastA"] == 1
    assert got["tail"] == [2] * 7


def test_slow_probe_limits_validation_data_without_raising_the_time_budget():
    helpers = (SENDER / "segmented_sender.js").read_text(encoding="utf-8")
    assert _run_node_snippet(helpers + """
      console.log(JSON.stringify([1, 3, 4, 6].map(probe => validationBudget(24, probe))));
    """) == [24, 24, 18, 12]


def test_tuning_requires_intact_full_pass_and_headroom() -> None:
    result = _run_node_snippet((SENDER / "segmented_sender.js").read_text(encoding="utf-8") + """
      const plan = tuningPlan(24267, 30, 20, 35, false);
      const n = plan.chunks;
      const trial = {hex: '1234', hash: 'sha', size: plan.segmentSize * plan.count - 34,
        bpc: 2, fps: 30, payload: 24267, elapsedMs: 20000, plan};
      const status = {trial: true, transfer_id: trial.hex, sha256_ok: true, sha256: trial.hash,
        size: trial.size, state: 'complete', transfer_bpc: 2, duration_s: 9,
        trial_segments: [{chunks:n, unique:n, last_seed:n}, {chunks:n, unique:n, last_seed:n+4}],
        trial_projection: {chunks:1383, last_seed:1659}};
      const checks = [{trial:false}, {transfer_id:'other'}, {sha256:'other'}, {sha256_ok:false},
        {size:42}, {transfer_bpc:3}, {trial_projection:null}, {trial_segments:[]},
        {trial_segments:status.trial_segments.map(s => ({...s, last_seed:plan.target+1}))}];
      process.stdout.write(JSON.stringify({
        result: tuningMeasurement(status, trial),
        invalid: checks.map(change => tuningMeasurement({...status, ...change}, trial)),
      }));
    """)
    assert all(value is None for value in result["invalid"])
    assert result["result"]["recommended"] == 30
    assert result["result"]["segments"] == 2
    assert result["result"]["seconds"] >= 20
    assert 500 < result["result"]["kbps"] < 530


def test_reused_unaligned_droplets_match_bytewise_xor() -> None:
    assert _run_node_snippet("""
      for (const size of [1, 2, 3, 5, 512, 12117, 24267, 36417]) {
        const input = Uint8Array.from({length: 37 * size}, (_, i) => (i * 43 + (i >> 8)) % 256);
        const {chunks} = segmentChunks(input, size);
        const frame = new Uint8Array(SEG_DATA_HEADER_LEN + size);
        const scratch = frame.subarray(SEG_DATA_HEADER_LEN);
        for (let seed = 1; seed <= 30; seed++) {
          const ref = new Uint8Array(size);
          for (const idx of segmentsChooseIndices(seed, chunks.length)) {
            for (let i=0; i<size; i++) ref[i] ^= chunks[idx][i];
          }
          const meta = {transferId:1, segmentIndex:0, segmentCount:1,
                        segmentSize:input.length, seed, K:chunks.length};
          const actual = buildSegmentedDataFrame(frame.length, meta,
            buildSegmentedDroplet(chunks, seed, scratch), frame);
          const expected = buildSegmentedDataFrame(frame.length, meta, ref);
          if (actual !== frame || actual.some((b,i) => b !== expected[i])) throw Error(size);
        }
      }
      process.stdout.write("true");
    """)


def test_tuning_filters_by_physical_display_refresh_and_profile():
    source = (SENDER / "app.js").read_text(encoding="utf-8")
    helpers = "".join(_function(source, name) for name in
                      ("topTuningFps", "bytesPerFrameForBpc", "tuningCandidates"))
    result = _run_node_snippet(helpers + """
      const config = {rows: 135, cols: 240, profileName: "balanced"};
      const window = {};
      function candidates(width, height, hz, scale=1) {
        window.screen = {width, height};
        window.devicePixelRatio = scale;
        config.detectedHz = hz;
        return tuningCandidates().map(c => [c.bpc, c.fps, c.block_size]);
      }
      console.log(JSON.stringify([
        candidates(1920,1080,30), candidates(1280,720,30,1.5),
        candidates(3840,2160,120), candidates(1280,720,30), candidates(1920,1080,24),
        (config.bpc = 4, candidates(1920,1080,30)), candidates(1920,1080,60),
        (config.bpc = 5, candidates(1920,1080,30)), candidates(1920,1080,60)
      ]));
    """)
    assert result[0] == result[1] == [[bpc, 30, block] for block in (4, 6, 8) for bpc in (3, 2)]
    assert result[2] == [
        [3, 60, 4], [2, 60, 4], [3, 30, 4], [3, 60, 6], [3, 60, 8],
        [3, 30, 6], [2, 60, 8], [3, 30, 8], [2, 30, 8],
    ]
    assert result[3] == [[3, 30, 8], [2, 30, 8], [1, 30, 8]]
    assert result[4] == [[3, 24, 8], [2, 24, 8], [1, 24, 8]]
    assert result[5][:3] == [[4, 30, block] for block in (1, 2, 4)]
    assert len(result[6]) == len(result[8]) == 9
    assert [5, 30, 1] in result[7]
    assert [5, 60, 1] in result[8] and [5, 30, 1] in result[8]
    for fps in (60, 30):
        assert [4, fps, 1] in result[6] and [4, fps, 2] in result[6]
        assert [2, fps, 8] in result[6]


def test_crc32_matches_zlib_for_dense_unaligned_views():
    import zlib

    got = _run_node_snippet("""
      const bytes = Uint8Array.from({ length: 3110400 }, (_, i) => i * 19 + 3);
      console.log(JSON.stringify([0, 1, 63, 64, 65, 127, 3110371].map(n =>
        crc32(bytes.subarray(29, 29+n), crc32(bytes.subarray(0, 29))))));
    """)
    data = bytes((i * 19 + 3) & 255 for i in range(256)) * 12150
    assert got == [zlib.crc32(data[:29 + n]) for n in (0, 1, 63, 64, 65, 127, 3110371)]


def test_dense_render_matches_the_reference_packer():
    source = (SENDER / "app.js").read_text(encoding="utf-8")
    helpers = source[source.index("  const BPC_LEVELS ="):source.index("  const config =")]
    helpers += source[source.index("  const rgb444 ="):source.index("  function bytesToValues")]
    assert _run_node_snippet(helpers + """
      let surface555 = null; // Exercise the standalone JavaScript fallback.
      const ctx = { putImageData() {} }, imageData = {};
      const gpuRender = { checked: false };
      const config = { rows: 2, cols: 258 };
      // The unaligned view leaves two pixel pairs after the last group of eight.
      const bytes = Uint8Array.from({length: 775}, (_, i) => i * 29 + 7).subarray(1);
      const nibbles = Array.from(bytes).flatMap(b => [b >> 4, b & 15]);
      let buf;
      for (const block of [1, 2, 4, 6, 8]) {
        config.blockSize = block;
        config.width = config.cols * block;
        buf = new Uint32Array(config.rows * block * config.width);
        drawBytes(bytes, 4);
        for (let i = 0; i < buf.length; i++) {
          const y = Math.floor(i / config.width / block), x = Math.floor((i % config.width) / block);
          const j = (y * config.cols + x) * 3;
          const expected = 0xff000000 + 17 * (nibbles[j] + 256 * nibbles[j + 1] + 65536 * nibbles[j + 2]);
          if (buf[i] !== expected) throw Error(block + "/" + i);
        }
      }
      config.blockSize = 1;
      config.width = config.cols = 192;
      buf = new Uint32Array(384);
      const raw = bytes.subarray(0, 720);
      const bits = Array.from(raw, b => b.toString(2).padStart(8, "0")).join("");
      const expected = bits.match(/.{5}/g).map(s => Math.round(parseInt(s, 2) * 255 / 31));
      drawBytes(raw, 5);
      for (let i = 0; i < expected.length; i++) {
        if (((buf[Math.floor(i/3)] >>> ((i%3)*8)) & 255) !== expected[i]) throw Error("RGB555 " + i);
      }
      console.log(true);
    """)


def test_offline_dense_sweep_rechecks_full_rate_after_fallbacks_only():
    helpers = (SENDER / "segmented_sender.js").read_text(encoding="utf-8")
    assert _run_node_snippet(helpers + """
      const cases = [[5,60,1],[4,60,1],[5,30,1],[4,30,1],[4,60,2],[2,60,8]]
        .map(([bpc,fps,block_size]) => ({bpc,fps,block_size}));
      const plan = offlineTrials(cases);
      if (cases.length !== 6 || cases.some(c => c.confirm)) throw Error("changed connected trials");
      console.log(JSON.stringify(plan.map(c => c.confirm ? c.bpc : 0)));
    """) == [5, 4, 0, 0, 0, 0, 4, 5]


def test_full_sweep_grid_coverage_confirmation_and_receiver_limit():
    from collections import Counter

    from hdmi_transfer.adapters.offline_tuning import FULL_LIMIT, QUICK_LIMIT

    helpers = (SENDER / "segmented_sender.js").read_text(encoding="utf-8")
    plans = _run_node_snippet(helpers + """
      console.log(JSON.stringify([60, 30].map(fullOfflineTrials)));
    """)
    assert len(plans[0]) == FULL_LIMIT
    for hz, plan in zip((60, 30), plans, strict=True):
        assert QUICK_LIMIT < len(plan) <= FULL_LIMIT
        rates = {60, 30} if hz == 60 else {30}
        assert {r["fps"] for r in plan} == rates
        for fps in rates:
            for block in (2, 4, 6):
                assert {2, 3, 4} <= {r["bpc"] for r in plan if r["block_size"] == block and r["fps"] == fps}
        layouts = Counter((r["block_size"], r["bpc"], r["fps"], r.get("mixed"),
                           r.get("aligned"), r.get("paired")) for r in plan)
        assert len(layouts) == (39 if hz == 60 else 20)
        assert all(n == (2 if layout[0] == 1 else 1) for layout, n in layouts.items())


def test_full_connected_search_validates_five_after_skipping_failed_probes():
    src = (SENDER / "app.js").read_text(encoding="utf-8")
    helpers = (SENDER / "segmented_sender.js").read_text(encoding="utf-8")
    rows = _run_node_snippet(helpers + _function(src, "findBestSettings") + """
      const state = {tuning:false}, runtimeOptions = {senderPc:{redundancy_pct:40}};
      const config = {}, sweepRange = {value:"full"}, senderPcInfo = {}, tuneDetails = {};
      const detectRefreshRate = async () => 60, topTuningFps = () => 60;
      const renderTuneResults = () => {}, tuneKey = () => "";
      const trialSession = async work => {state.tuning=true; await work(); return {}};
      const measurePass = async (item, seconds, probe) => ({
        ...item, ok:item.block_size >= 2, sample_frames:30, recommended:25, loss_pct:0,
        kbps:1000/item.block_size, seconds, probe
      });
      const finishTuning = (_, rows) => console.log(JSON.stringify(rows));
      await findBestSettings();
    """)
    assert len([r for r in rows if r["probe"]]) == 30
    validated = [r for r in rows if not r["probe"] and r["ok"]]
    assert len(validated) == 5
    assert [r for r in rows if r.get("selected")] == [validated[0]]


def test_pooled_rs_planning_and_tiled_repair_match_scalar_encoding():
    helpers = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js", "segmented_sender.js",
    ))
    assert _run_node_snippet("""
      const width = 3887875;
      for (const k of [16, 32, 64]) {
        const size = planSegmentSize(width, SEG_DEFAULT_SEGMENT_SIZE, k);
        if (size !== width * k - SEG_WRAP_PREFIX_LEN) throw Error("wrong group size");
      }
      if (planSegmentSize(width) !== SEG_DEFAULT_SEGMENT_SIZE) throw Error("changed default");
      for (const k of [16, 32, 64]) {
        const n = 129, name = "test", codec = "zones";
        const length = k * n - SEG_WRAP_PREFIX_LEN;
        const raw = Uint8Array.from({ length }, (_, i) => (i * 197 + (i >> 7)) & 255);
        const header = { name, transferId: 7n, totalSize: length, segmentSize: length,
                         manifestSize: 41, segmentCount: 1 };
        const frameSize = n + inlinePrefixSize(name, codec);
        const { chunks } = segmentChunks(wrapSegment(raw, await computeSHA256(raw)), n);
        for (const seed of [1, k + 1, 252]) {
          const frames = Array.from({length: k + 4}, () =>
            inlineSegmentFrame(frameSize, header, 0, k, undefined, codec));
          rsModule = loadCodec();
          if (!rsEncodeTiles(chunks, frames, seed, 47)) throw Error("tiles not encoded");
          rsModule = null;
          for (const [j, frame] of frames.entries()) {
            const expected = inlineSegmentFrame(frameSize, header, 0, k, undefined, codec);
            const ref = expected.render(chunks, seed + j);
            if (!Buffer.from(ref).equals(Buffer.from(frame.finish(seed + j))))
              throw Error("wrong payload, seed, zone mask or CRC");
          }
        }
      }
      console.log(true);
    """, extra=helpers)


def test_wasm_eight_row_parity_matches_javascript_across_vector_boundaries():
    helpers = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js",
    ))
    assert _run_node_snippet("""
      const wasm = loadCodec();
      if (!wasm) throw Error("Wasm module did not load");
      for (const n of [1, 15, 16, 17, 30, 31, 32, 33, 519, 4097]) {
        const chunks = Array.from({length: 8}, (_, i) =>
          Uint8Array.from({length: n}, (_, j) => (j * 37 + i * 19) ^ (j >> (i % 5))));
        const arena = new Uint8Array(wasm.memory.buffer, wasm.arena(), 9 * n + 1);
        for (const [i, chunk] of chunks.entries()) arena.set(chunk, i * n);
        const input = arena.slice(0, 8 * n);
        rsModule = null; // Independent scalar reference, including repair coefficients.
        for (let row = 8; row < 255; row++) {
          const expected = new Uint8Array(n);
          rsEncode(chunks, row, expected);
          arena.fill(0xa5, 8 * n);
          const offset = wasm.parity(8, n, row);
          if (offset !== 8 * n || !expected.every((v, j) => arena[offset + j] === v))
            throw Error("parity mismatch " + n + "/" + row);
          if (arena[9 * n] !== 0xa5 || !input.every((v, j) => arena[j] === v))
            throw Error("overwrote input or guard byte");
        }
      }
      console.log(true);
    """, extra=helpers)


def test_rgb555_wasm_surface_and_fallback():
    js = (SENDER / "app.js").read_text(encoding="utf-8")
    source = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js",
    ))
    source += """
        const BPC_LEVELS = {5: Array.from({length: 32}, (_, i) => Math.round(i * 255 / 31))};
        const buf = new Uint32Array(1920 * 1080);
        const ImageData = class {
          constructor(data, width, height) {
            if (data.length !== width * height * 4) throw Error("wrong size");
            this.data = data;
          }
        };
    """
    result = _run_node_snippet("""
        const frame = new Uint8Array(buf.length * 15 / 8 + 1).subarray(1);
        const surface = create555Surface(1920, 1080, rgb555);
        for (let round = 0; round < 2; round++) {
          require("crypto").randomFillSync(frame);
          pack555(frame);
          const pixels = surface.render(frame).data;
          if (!Buffer.from(pixels).equals(Buffer.from(buf.buffer))) throw Error("RGBA mismatch");
        }
        if (surface.render(frame.subarray(15))) throw Error("wrong grid");
        if (create555Surface(7680, 4320, rgb555)) throw Error("oversized arena");
        const native = loadCodec();
        for (const n of [0, 1, 16, 0xfffffff0]) if (native.rgb555(n)) throw Error("bad size");
        globalThis.WebAssembly = undefined;
        console.log(JSON.stringify(create555Surface(1920, 1080, rgb555) === null));
    """, extra=source + js[js.index("  const rgb555 ="):js.index("  const mixedPixels =")]
        + _function(js, "pack555"))
    assert result is True


@pytest.mark.parametrize("codec", ["rs", "zones"])
def test_rs_browser_wasm_and_js_recover_missing_rows(codec):
    from hdmi_transfer.core.protocols.reed_solomon import ReedSolomonDecoder
    from hdmi_transfer.core.protocols.segmented import (
        DATA_HEADER_SIZE,
        parse_frame_bytes,
        verified_segment_view,
    )

    source = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js", "segmented_sender.js",
    ))
    result = _run_node_snippet(f'\nconst codec = "{codec}";\n' + """
      const name = "démo", width = 519, frameSize = width + inlinePrefixSize(name, codec);
      const data = Uint8Array.from({ length: 11 * width - 63 }, (_, i) => i * 19);
      const header = { name, transferId: 31n, segmentSize: data.length, totalSize: data.length,
                       manifestSize: 41, segmentCount: 1 };
      const job = {blob: new Blob([data]), header, index: 0, frameSize, target: 16, seed: 1, codec};
      const { frames: first } = await prepareInlineFrames(job);
      if (!rsModule) throw new Error("Wasm module did not load");
      rsModule = null;
      const { frames: second } = await prepareInlineFrames(job);
      if (!first.every((f, i) => Buffer.from(f).equals(Buffer.from(second[i])))) throw Error("parity mismatch");
      const repair = offlinePassPlan(11, 16, 1, true, true);
      if (repair.target !== 3 || repair.seed !== 17) throw Error("repair position");
      const next = offlinePassPlan(11, 16, 2, true, true);
      if (next.target !== 16 || next.seed !== 20) throw Error("overlapping next pass");
      const single = offlinePassPlan(11, 16, 1, false, true);
      if (single.target !== 16 || single.seed !== 17) throw Error("single segment loop");
      console.log(JSON.stringify(first.map(f => Buffer.from(f).toString("hex"))));
    """, extra=source)
    decoder = ReedSolomonDecoder(11, 519, codec == "zones")
    for pos, encoded in enumerate(result):
        raw = bytearray.fromhex(encoded)
        size = len(raw) - DATA_HEADER_SIZE
        corrupt = raw.copy()
        corrupt[7] ^= 16
        assert parse_frame_bytes(corrupt, size) is None
        if pos in (0, 3, 5, 6, 9):
            continue
        if pos == 1:
            corrupt = raw.copy()
            corrupt[-1] ^= 1
            if codec == "zones":
                repaired = parse_frame_bytes(corrupt, size)
                assert repaired.data.zones == 0xFFFF
                assert repaired.payload == raw[-519:]
            corrupt[-1] ^= 2
            partial = parse_frame_bytes(corrupt, size)
            if codec == "zones":
                assert partial.data.zones == 0x7FFF
                decoder.add_droplet(2, partial.payload, partial.data.zones)
                raw[-519] ^= 3
            else:
                assert partial is None
        frame = parse_frame_bytes(raw, size)
        assert frame.data.rs and frame.data.seed == pos + 1
        decoder.add_droplet(frame.data.seed, frame.payload, frame.data.zones)
    assert decoder.is_complete()
    assert verified_segment_view(decoder.get_file_data()) == bytes(i * 19 % 256 for i in range(11 * 519 - 63))


@pytest.mark.parametrize(("depth", "rows"), [
    (1, 9), (2, 9), (4, 9), (8, 9), (2, 16), (2, 32), (2, 64),
])
def test_offline_rs_repair_roundtrip_to_disk(tmp_path, depth, rows):
    from hdmi_transfer.adapters.segment_store import SegmentStore
    from hdmi_transfer.application.segmented_receive import SegmentedReceive
    from hdmi_transfer.core.protocols.segmented import (
        DATA_HEADER_SIZE,
        parse_frame_bytes,
    )

    width = 512
    segment_size = rows * width - 36
    payload = bytes((n * 17 + 3) % 256 for n in range(segment_size * max(2, depth) - 100))
    manifest = encode_manifest([ManifestEntry("dense.bin", "file", len(payload), 1700000000000)])
    stream = manifest + payload
    source = "\n".join((SENDER / f).read_text(encoding="utf-8") for f in (
        "wasm.generated.js", "rs.js", "segmented_sender.js",
    ))
    if rows >= 16:
        # Force the batched tiled path with a scaled arena and short final stripe.
        source = source.replace("const RS_ARENA_BYTES = 48 * 1024 * 1024", "const RS_ARENA_BYTES = 4096")
    setup = json.dumps([stream.hex(), len(manifest), segment_size, depth, width])
    frames = _run_node_snippet("const [hex,manifestSize,segmentSize,depth,width]=" + setup + ";\n" + """
      const name = "dense.bin", codec = "zones", blob = new Blob([Buffer.from(hex,"hex")]);
      const frameSize = width + inlinePrefixSize(name, codec);
      const header = { name, transferId: 0xabcdef0000000031n, segmentSize, totalSize: blob.size,
                       manifestSize, segmentCount: Math.max(2, depth) };
      const result = [];
      const K = (segmentSize + SEG_WRAP_PREFIX_LEN) / width;
      for (const pass of [0,1]) {
        // Drop seven rows from the first segment. All three fresh repair rows are needed.
        const {target, seed} = offlinePassPlan(K, K + 4, pass, true, true);
        const group = Array.from({length:header.segmentCount}, (_, index) => ({index, sent:0, K, pass, target}));
        for (const lane of group) {
          const index = lane.index;
          const { frames } = await prepareInlineFrames({
            blob: blob.slice(index*segmentSize,(index+1)*segmentSize), header, index,
            frameSize, target, seed, codec
          });
          lane.frames = frames;
        }
        function next(lane) {
          if (depth === 1 && group[lane].sent < target) return lane;
          return nextLane(group, lane);
        }
        for (let lane = 0; lane >= 0; lane = next(lane)) {
          const part = group[lane], bytes = part.frames[part.sent++];
          if (pass === 0 && lane === 0 && part.sent <= 7) continue;
          result.push(Buffer.from(bytes).toString("hex"));
        }
      }
      console.log(JSON.stringify(result));
    """, extra=source)
    receiver = SegmentedReceive(SegmentStore(tmp_path), progress_due=lambda _: True)
    events = []
    try:
        for encoded in frames:
            raw = bytes.fromhex(encoded)
            frame = parse_frame_bytes(raw, len(raw) - DATA_HEADER_SIZE)
            events.extend(receiver.feed(frame))
            if events and events[-1].kind == "complete":
                break
    finally:
        receiver.close()
    assert any(e.data.get("repair_code") == "Rabcdef:1" for e in events)
    assert events[-1].kind == "complete"
    assert events[-1].data["sha256"] == hashlib.sha256(payload).hexdigest()
    assert (tmp_path / "dense.bin").read_bytes() == payload


def test_mixed_14_bit_sender_roundtrips_with_5_bpc_receiver():
    import numpy as np
    from hdmi_transfer.core.config import ResolutionProfile
    from hdmi_transfer.core.protocols.segmented import SegmentedProtocol

    source = (SENDER / "app.js").read_text(encoding="utf-8")
    helpers = source[source.index("  const BPC_LEVELS ="):source.index("  const config =")]
    helpers += source[source.index("  const rgb444 ="):source.index("  function bytesToValues")]
    result = _run_node_snippet(helpers + """
      let surface555 = null; // Exercise the standalone JavaScript fallback.
      const ctx = { putImageData() {} }, imageData = {}, gpuRender = { checked: false };
      const config = {rows: 12, cols: 40, blockSize: 1}, buf = new Uint32Array(480);
      const h = {name:"t.bin", transferId: 31n, segmentSize: 480,
                 totalSize: 480, manifestSize: 35, segmentCount: 1};
      const images = [];
      for (const width of [840, 900]) {
        const inline = inlineSegmentFrame(width, h, 0, 1, SEGMENTED_MAGIC, "zones");
        const data = Uint8Array.from({length: inline.payload.length}, (_, i) => (i * 197 + 51) & 255);
        drawBytes(inline.render([data], 1), 5);
        images.push([...new Uint8Array(buf.buffer)]);
      }
      console.log(JSON.stringify(images));
    """, extra=(SENDER / "rs.js").read_text(encoding="utf-8"))
    protocol = SegmentedProtocol(ResolutionProfile("tiny", 40, 12, 1, 60, 5))
    for image, width in zip(result, (840, 900), strict=True):
        grid = np.array(image, dtype=np.uint8).reshape(12, 40, 4)
        bgr = np.ascontiguousarray(grid[:, :, 2::-1])
        frame = protocol.decode_frame(bgr)
        assert frame.is_valid and frame.segmented.data.zones == 65535
        assert frame.data == bytes((i * 197 + 51) % 256 for i in range(width - 47 - 5 - 64))
        assert not protocol.decode_frame(bgr[:, :-4]).is_valid
