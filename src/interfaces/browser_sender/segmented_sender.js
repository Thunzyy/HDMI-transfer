// Segmented (v3) sending plan: transfer identity, segment order and segment reads.
// Builds on segments.js; the render loop and UI that use it live in app.js. No DOM access.

// Reads segment 0 only: the transfer id needs its SHA-256, never the whole stream.
async function planSegmentedTransfer(stream, payloadSize, segmentSizeLimit = SEG_DEFAULT_SEGMENT_SIZE, rows = 0) {
  const segmentSize = planSegmentSize(payloadSize, segmentSizeLimit, rows, stream.totalSize);
  const count = segmentCount(stream.totalSize, segmentSize);
  const segment0 = await readStreamRange(stream, 0, Math.min(segmentSize, stream.totalSize));
  const { id, hex } = await computeTransferId(stream.bytes, await computeSHA256(segment0));
  return {
    id, hex, segmentSize, segmentCount: count,
    header: {
      transferId: id, totalSize: stream.totalSize, manifestSize: stream.manifestSize,
      segmentSize, segmentCount: count, name: stream.rootName,
    },
  };
}

// Segments holding manifest bytes: the receiver needs them before it can place anything.
function manifestSegmentIndices(manifestSize, segmentSize) {
  const last = Math.floor(Math.max(0, manifestSize - 1) / segmentSize);
  return Array.from({ length: last + 1 }, (_, i) => i);
}

// The receiver's first missing segment implies it already has the prefix,
// including any earlier manifest segments. Each pass repeats only the suffix.
function offlineSegmentQueue(count, startSegment) {
  const start = Math.min(Math.max(1, Math.floor(startSegment) || 1), count) - 1;
  return Array.from({ length: count - start }, (_, i) => start + i);
}

// A plain number resumes a suffix. A repair code names only holes in a
// specific transfer. Range endpoints are inclusive and one-based on screen.
function offlineSelection(text, transfer) {
  const value = text.trim();
  const count = transfer.segmentCount;
  if (/^[0-9]+$/.test(value) && +value >= 1 && +value <= count) return { start: +value };
  const code = /^R([0-9a-f]{6}):([0-9,-]+)$/i.exec(value);
  if (!code || code[1].toLowerCase() !== transfer.hex.slice(0, 6).toLowerCase()) return null;
  const indices = [];
  for (const range of code[2].split(",")) {
    const match = /^(\d+)(?:-(\d+))?$/.exec(range);
    if (!match) return null;
    const a = +match[1], b = +(match[2] || match[1]);
    if (a < 1 || b < a || b > count || a <= (indices.at(-1) ?? -1) + 1 || indices.length + b - a >= 4096) return null;
    for (let i = a; i <= b; i++) indices.push(i - 1);
  }
  return { indices };
}

// Keep the first K-1 data rows together, then revisit the segment for
// the last source row and parity. Frame-by-frame alternation can amplify
// periodic losses. Short repairs and small K still rotate every frame.
function nextLane(group, current) {
  const seg = group[current];
  const stride = seg.pass % 2 || seg.K < 6 ? 1 : seg.K - 1;
  if (seg.sent < seg.target && seg.sent % stride) return current;
  for (let step = 1; step <= group.length; step++) {
    const i = (current + step) % group.length;
    if (group[i].sent < group[i].target) return i;
  }
  return -1;
}

// A short sweep of fresh equations gives each incomplete segment another
// chance before repeating full segments. No knowledge of receiver state.
// Alternate with full passes so a late receiver or an evicted decoder can
// still reconstruct from scratch. Never change the manual resume suffix.
function offlinePassPlan(k, budget, pass, repair, rs = false, manifest = false) {
  // Protect metadata once. Keep every subsequent equation past those rows.
  const bonus = repair && rs && manifest ? 3 : 0;
  const short = repair ? (rs ? 3 : Math.min(budget, Math.max(4, Math.ceil(k / 10)))) : budget;
  const offset = Math.floor(pass / 2) * (budget + short) + (pass % 2) * budget + (pass ? bonus : 0);
  const target = pass % 2 ? short : budget + (pass ? 0 : bonus);
  return { target, seed: ((offset + 1) >>> 0) || 1 };
}

// Keep the requested average even when the display rate is not a multiple
// of it. Skip missed slots after a stall instead of replaying them in a burst.
function nextFrameTime(previous, now, fps) {
  const interval = 1000 / fps;
  if (now - previous < interval * 0.95) return previous;
  return now - previous >= 2 * interval ? now : previous + interval;
}

// Linked: only what the receiver lacks, missing manifest segments first. `missingRanges`
// is null when the receiver does not know the transfer: then everything is missing.
function linkedSegmentQueue(count, manifestIndices, missingRanges) {
  if (missingRanges === null) return Array.from({ length: count }, (_, i) => i);
  const missing = new Set();
  for (const [first, last] of missingRanges) {
    for (let i = Math.max(0, first); i <= Math.min(last, count - 1); i++) missing.add(i);
  }
  const queue = manifestIndices.filter((i) => missing.has(i));
  const manifest = new Set(manifestIndices);
  for (let i = 0; i < count; i++) if (missing.has(i) && !manifest.has(i)) queue.push(i);
  return queue;
}

// Reads, hashes and wraps one segment, ready to be cut into chunks.
async function readWrappedSegment(stream, transfer, index, digest) {
  const start = index * transfer.segmentSize;
  const end = Math.min(start + transfer.segmentSize, stream.totalSize);
  const content = await readStreamRange(stream, start, end);
  digest ??= await computeSHA256(content);
  return { index, digest, wrapped: wrapSegment(content, digest) };
}

// One batch per worker. Each frame owns its buffer, so posting the batch
// back needs no copies. Align the wrap to avoid copying a full segment.
async function prepareInlineFrames({ blob, header, index, frameSize, target, seed, magic, codec = "fountain", digest, buffers = [] }) {
  const payload = frameSize - inlinePrefixSize(header.name, codec);
  // Reserve the prefix and padding in the same Blob read. In particular a
  // 64-row group needs only one source buffer while computing parity.
  const length = SEG_WRAP_PREFIX_LEN + blob.size;
  const tail = Math.ceil(length / payload) * payload - length;
  const padded = new Blob([new Uint8Array(SEG_WRAP_PREFIX_LEN), blob, new Uint8Array(tail)]);
  const wrapped = new Uint8Array(await padded.arrayBuffer());
  digest ??= await computeSHA256(wrapped.subarray(SEG_WRAP_PREFIX_LEN, length));
  writeSegmentPrefix(wrapped, blob.size, digest);
  const { K, chunks } = segmentChunks(wrapped, payload);
  fillSegmentPadding(wrapped, length);
  if (codec !== "fountain" && (K + 1) * payload > RS_ARENA_BYTES) {
    const batch = Array.from({ length: target }, () =>
      inlineSegmentFrame(frameSize, header, index, K, magic, codec, buffers.pop()));
    const tiled = rsEncodeTiles(chunks, batch, seed);
    const frames = batch.map((entry, i) => tiled ? entry.finish(seed + i) : entry.render(chunks, seed + i));
    return { frames, digest };
  }
  const frames = [];
  for (let i = 0; i < target; i++) {
    const inline = inlineSegmentFrame(frameSize, header, index, K, magic, codec, buffers.pop());
    frames.push(inline.render(chunks, codec === "fountain" ? segmentWireSeed(K, seed) : seed));
    seed = ((seed + 1) >>> 0) || 1;
  }
  return { frames, digest };
}

// Worker creation can be blocked by browser policy. A failed batch is read
// again through the synchronous codec. A cancelled run never starts a retry.
function createFrameWorker(source) {
  let worker, pending, timeout;
  function settle(batch) {
    clearTimeout(timeout);
    if (pending) pending(batch);
    pending = null;
  }
  function stop() {
    worker?.terminate();
    worker = null;
    settle(null);
  }
  try {
    const url = URL.createObjectURL(new Blob([source], { type: "text/javascript" }));
    try { worker = new Worker(url); }
    finally { URL.revokeObjectURL(url); }
  } catch { return null; }
  worker.onmessage = event => event.data ? settle(event.data) : stop();
  worker.onerror = worker.onmessageerror = stop;
  return {
    stop,
    get active() { return !!worker; },
    prepare(job) {
      if (!worker || pending) return Promise.resolve(null);
      return new Promise(resolve => {
        pending = resolve;
        timeout = setTimeout(stop, 15000);
        try { worker.postMessage(job, job.buffers || []); } catch { stop(); }
      });
    },
  };
}

function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), s = total % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

// Full HD layouts at native and half refresh.
// Both paths use the same intermediate grids even after a fast trial passes.
function fullTuningCandidates(top) {
  const rates = top >= 50 ? [top, Math.floor(top / 2)] : [top];
  const grids = [[1, [5, 4]], [2, [5, 4, 3, 2]], [4, [4, 3, 2]],
    [6, [4, 3, 2]], [8, [3, 2, 1]]];
  const plan = [];
  for (const [block_size, depths] of grids) {
    const profile = block_size === 8 ? "balanced" : "hd" + block_size;
    for (const bpc of depths) {
      for (const fps of rates) plan.push({profile, block_size, bpc, fps});
    }
  }
  return plan;
}

function fullOfflineTrials(top) {
  const first = [];
  for (const item of fullTuningCandidates(top)) {
    if (item.block_size !== 1) {
      first.push(item);
      continue;
    }
    // Confirm both rates, including the 30 fps alternatives on a 60 Hz
    // display. A layout must survive two independent files to qualify.
    const base = {...item, confirm: true};
    first.push(base, {...base, aligned: true});
    if (item.bpc === 5) {
      first.push({...base, mixed: true}, {...base, mixed: true, aligned: true});
      if (item.fps === top) first.push({...base, aligned: true, paired: true});
    }
  }
  return first.concat(first.filter(c => c.confirm).reverse());
}

// Quick rechecks the highest-rate 1 px modes after the other grids.
function offlineTrials(candidates, compare545 = false, comparePairs = false) {
  const top = Math.max(...candidates.map(c => c.fps));
  // Each full-rate layout gets its own fresh confirmation file.
  const layouts = candidates.flatMap(c =>
    compare545 && c.bpc === 5 && c.block_size === 1 && c.fps === top
      ? [c, { ...c, mixed: true }, ...(comparePairs ? [{ ...c, paired: true }] : [])] : [c]);
  const first = layouts.map(c =>
    c.block_size === 1 && c.fps === top ? { ...c, confirm: true } : c);
  return first.concat(first.filter(c => c.confirm).reverse());
}

// Keep the requested FPS and redundancy intact. Reduce only the amount of
// test data when three seconds of frames take longer than three seconds.
function validationBudget(seconds, probeSeconds) {
  return seconds * Math.min(1, 3 / probeSeconds);
}

// Size synthetic files by frame time, not bytes. Two or more equal segments
// exercise the transition while keeping the sender's working set bounded.
function tuningPlan(payload, fps, seconds, redundancy, probe, inline = false, aligned = false) {
  const ratio = 1 + redundancy / 100;
  const maxK = Math.max(1, (aligned ? Math.floor : Math.ceil)((SEG_DEFAULT_SEGMENT_SIZE + SEG_WRAP_PREFIX_LEN) / payload));
  const frames = fps * seconds * (inline ? 1 : 1 - 1 / SEG_HEADER_INTERVAL_FRAMES);
  // Limit each dense synthetic file to three full segments (96 MiB).
  const count = probe ? 1 : Math.min(maxK <= 16 ? 3 : 8, Math.max(2, Math.ceil(frames / (ratio * maxK))));
  const chunks = Math.max(1, Math.min(maxK, Math.floor(frames / (ratio * count))));
  const segmentSize = Math.min(SEG_DEFAULT_SEGMENT_SIZE, chunks * payload - SEG_WRAP_PREFIX_LEN);
  return { count, segmentSize, chunks, inline, target: Math.ceil(chunks * ratio) };
}

// Charge every frame in the offline pass, including the redundant tail.
// An early receiver acknowledgement must never inflate the measured rate.
function tuningMeasurement(status, trial) {
  const { hex, hash, size, plan, bpc, fps, elapsedMs, payload } = trial;
  const samples = status.trial_segments;
  if (status.trial !== true || status.state !== "complete" || status.transfer_id !== hex
      || status.sha256_ok !== true || status.sha256 !== hash || status.size !== size
      || status.transfer_bpc !== bpc || !Array.isArray(samples) || samples.length !== plan.count
      || !Number.isFinite(elapsedMs) || elapsedMs <= 0) return null;
  let peak = 0, loss = 0;
  for (const { chunks, unique, last_seed: last } of samples) {
    if (chunks !== plan.chunks || !Number.isInteger(unique) || !Number.isInteger(last)
        || unique < chunks || last < unique || last > plan.target) return null;
    peak = Math.max(peak, last / chunks);
    loss = Math.max(loss, 1 - unique / last);
  }
  // Require headroom on both real samples and the full-size decoder replay.
  // Round up to five points, leaving ten points above the worst requirement.
  const large = status.trial_projection;
  const largeK = Math.ceil((SEG_DEFAULT_SEGMENT_SIZE + SEG_WRAP_PREFIX_LEN) / payload);
  if (large?.chunks !== largeK || !Number.isInteger(large.last_seed)
      || large.last_seed < largeK || large.last_seed > 2 * largeK) return null;
  peak = Math.max(peak, large.last_seed / largeK);
  const required = (peak - 1) * 100;
  // For eleven chunks send all sixteen protected frames (ceil(11 * 1.4)).
  const floor = trial.codec === "rs" || trial.codec === "zones"
    ? ({ 9: 35, 11: 30, 44: 25 })[largeK] ?? 25
    : ({ 9: 50, 11: 40, 44: 25 })[largeK] ?? 15;
  const recommended = Math.max(floor, Math.ceil((required + 10 - 1e-8) / 5) * 5);
  const headers = plan.inline ? 0 : Math.ceil(plan.target / (SEG_HEADER_INTERVAL_FRAMES - 1));
  const seconds = Math.max(elapsedMs / 1000, plan.count * (plan.target + headers) / fps,
    Number(status.duration_s) || 0);
  const kbps = Math.round(size / 1024 / seconds * 10) / 10;
  if (!(kbps > 0)) return null;
  return { kbps, recommended, sample_frames: plan.chunks, projected_frames: large.last_seed,
    loss_pct: Math.round(loss * 1000) / 10,
    seconds: Math.round(seconds * 10) / 10, segments: plan.count, bytes: size };
}
