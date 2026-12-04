// Segmented (v3) sending plan: transfer identity, segment order and segment reads.
// Builds on segments.js; the render loop and UI that use it live in app.js. No DOM access.

// Reads segment 0 only: the transfer id needs its SHA-256, never the whole stream.
async function planSegmentedTransfer(stream, payloadSize, segmentSizeLimit = SEG_DEFAULT_SEGMENT_SIZE) {
  const segmentSize = planSegmentSize(payloadSize, segmentSizeLimit);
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

// Offline: manifest segments, then startSegment (1-based) to the end, then the ones before it.
function offlineSegmentQueue(count, manifestIndices, startSegment) {
  const start = Math.min(Math.max(1, Math.floor(startSegment) || 1), count) - 1;
  const queue = [...manifestIndices];
  const skip = new Set(manifestIndices);
  for (let i = start; i < count; i++) if (!skip.has(i)) queue.push(i);
  for (let i = 0; i < start; i++) if (!skip.has(i)) queue.push(i);
  return queue;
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
async function readWrappedSegment(stream, transfer, index) {
  const start = index * transfer.segmentSize;
  const end = Math.min(start + transfer.segmentSize, stream.totalSize);
  const content = await readStreamRange(stream, start, end);
  return { index, wrapped: wrapSegment(content, await computeSHA256(content)) };
}

function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), s = total % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
