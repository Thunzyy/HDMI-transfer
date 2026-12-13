// Segmented (v3) sender: stream manifest, segment reading, transfer id and frame builders.
// Byte-for-byte mirror of core/file_handling/stream_manifest.py and core/protocols/segmented.py.
// Relies on crc32, computeSHA256, createPRNG, robustSolitonCdf and sampleDegree from app.js.
// No DOM access.

const segmentsUtf8 = new TextEncoder();
const SEG_MANIFEST_VERSION = 1;
const SEG_MAX_PATH_BYTES = 1024;
const SEG_MAX_NAME_BYTES = 1024;
const SEG_FORBIDDEN_CHARS = '<>:"|?*';
const SEG_RESERVED_NAMES = new Set(["CON", "PRN", "AUX", "NUL"]);
for (let i = 1; i <= 9; i++) { SEG_RESERVED_NAMES.add(`COM${i}`); SEG_RESERVED_NAMES.add(`LPT${i}`); }

function segmentsCompareBytes(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) if (a[i] !== b[i]) return a[i] - b[i];
  return a.length - b.length;
}

function segmentsValidatePath(path) {
  if (!path) throw new Error("empty path");
  if (path[0] === "/" || path[0] === "\\") throw new Error(`absolute path: ${path}`);
  if (path.includes(":")) throw new Error(`drive or stream marker in path: ${path}`);
  if (path.includes("\\")) throw new Error(`backslash in path: ${path}`);
  if (segmentsUtf8.encode(path).length > SEG_MAX_PATH_BYTES) throw new Error("path longer than 1024 bytes");
  for (const part of path.split("/")) {
    if (part === "" || part === "." || part === "..") throw new Error(`bad path component in ${path}`);
    for (const c of part) {
      const code = c.codePointAt(0);
      if (SEG_FORBIDDEN_CHARS.includes(c) || code < 32 || code === 127) throw new Error(`forbidden character in ${path}`);
    }
    if (part.endsWith(".") || part.endsWith(" ")) throw new Error(`trailing dot or space in ${path}`);
    if (SEG_RESERVED_NAMES.has(part.split(".")[0].toUpperCase())) throw new Error(`reserved device name in ${path}`);
  }
}

function segmentsRootName(entries) {
  if (entries.length === 1 && entries[0].kind === "file" && !entries[0].path.includes("/")) return entries[0].path;
  const first = entries.map((e) => e.path.split("/")[0]);
  const shared = first.length > 0 && first.every((c) => c === first[0]);
  if (shared && (entries.length > 1 || entries.some((e) => e.path.includes("/")))) return first[0];
  return "files";
}

function buildStreamManifest(items) {
  const prepared = items.map((item) => {
    segmentsValidatePath(item.path);
    const isDir = !!item.isDir;
    const raw = segmentsUtf8.encode(item.path);
    const size = isDir ? 0 : item.file.size;
    const lastModified = Math.max(0, Math.floor(item.lastModified ?? (item.file && item.file.lastModified) ?? 0));
    return { path: item.path, raw, kind: isDir ? "dir" : "file", size, lastModified, file: isDir ? null : item.file, offset: null };
  });
  prepared.sort((a, b) => segmentsCompareBytes(a.raw, b.raw));

  const seen = new Set();
  const files = new Set();
  for (const e of prepared) {
    const key = e.path.toLowerCase();
    if (seen.has(key)) throw new Error(`duplicate path (case-insensitive): ${e.path}`);
    seen.add(key);
    if (e.kind === "file") files.add(key);
  }
  for (const e of prepared) {
    const parts = e.path.toLowerCase().split("/");
    for (let i = 1; i < parts.length; i++) {
      if (files.has(parts.slice(0, i).join("/"))) throw new Error(`${e.path} lies inside a file entry`);
    }
  }

  let manifestSize = 5;
  for (const e of prepared) manifestSize += 3 + e.raw.length + 16;
  const bytes = new Uint8Array(manifestSize);
  const view = new DataView(bytes.buffer);
  view.setUint8(0, SEG_MANIFEST_VERSION);
  view.setUint32(1, prepared.length, false);
  let pos = 5;
  for (const e of prepared) {
    view.setUint8(pos, e.kind === "file" ? 1 : 2);
    view.setUint16(pos + 1, e.raw.length, false);
    bytes.set(e.raw, pos + 3);
    pos += 3 + e.raw.length;
    view.setBigUint64(pos, BigInt(e.size), false);
    view.setBigUint64(pos + 8, BigInt(e.lastModified), false);
    pos += 16;
  }

  let offset = manifestSize;
  const entries = prepared.map((e) => {
    const entry = { path: e.path, kind: e.kind, size: e.size, lastModified: e.lastModified, file: e.file, offset: null };
    if (e.kind === "file") { entry.offset = offset; offset += e.size; }
    return entry;
  });
  return { bytes, entries, manifestSize, totalSize: offset, rootName: segmentsRootName(entries) };
}

// `limit` lowers the default 32 MiB, e.g. for tests over slow capture links.
function planSegmentSize(payloadSize, limit = SEG_DEFAULT_SEGMENT_SIZE, rows = 0, total = Infinity) {
  const standard = Math.min(limit, SEG_DEFAULT_SEGMENT_SIZE, SEG_MAX_CHUNKS * payloadSize - SEG_WRAP_PREFIX_LEN);
  // An explicit offline RS group replaces the default byte limit. Keep a
  // single small segment unchanged and never exceed 256 MiB per group.
  if (![16, 32, 64].includes(rows) || rows * payloadSize > 256 * 1024 * 1024) return standard;
  const grouped = rows * payloadSize - SEG_WRAP_PREFIX_LEN;
  if (total <= Math.min(standard, grouped)) return standard;
  return Math.min(grouped, total);
}

function segmentCount(totalSize, segmentSize) {
  return Math.max(1, Math.ceil(totalSize / segmentSize));
}

// Stream bytes [start, end): manifest prefix, then only the covered slice of each file.
function streamRangeBlob(stream, start, end) {
  const parts = [];
  if (end > start && start < stream.manifestSize) {
    const hi = Math.min(end, stream.manifestSize);
    parts.push(stream.bytes.subarray(start, hi));
  }
  for (const e of stream.entries) {
    if (e.kind !== "file" || e.size === 0) continue;
    const fileStart = e.offset, fileEnd = e.offset + e.size;
    if (fileStart >= end) break;
    const lo = Math.max(start, fileStart), hi = Math.min(end, fileEnd);
    if (lo >= hi) continue;
    const part = e.file.slice(lo - fileStart, hi - fileStart);
    if (part.size !== hi - lo) throw new Error(`short read from ${e.path}`);
    parts.push(part);
  }
  const blob = new Blob(parts);
  if (blob.size !== Math.max(0, end - start)) throw new Error("Incomplete segment");
  return blob;
}

async function readStreamRange(stream, start, end) {
  return new Uint8Array(await streamRangeBlob(stream, start, end).arrayBuffer());
}

function writeSegmentPrefix(wrapped, length, sha256) {
  new DataView(wrapped.buffer, wrapped.byteOffset).setUint32(0, length, false);
  wrapped.set(sha256, 4);
}

function wrapSegment(content, sha256, align = 1) {
  const length = SEG_WRAP_PREFIX_LEN + content.length;
  const wrapped = new Uint8Array(Math.ceil(length / align) * align);
  writeSegmentPrefix(wrapped, content.length, sha256);
  wrapped.set(content, SEG_WRAP_PREFIX_LEN);
  return wrapped;
}

// First droplet seed of a segment's pass (0-based). An offline sender loops over the
// segments; each later pass starts past the seeds already sent so the receiver gets
// new droplets that add up with the earlier ones. Pass 0 starts at 1. Seeds are u32
// and never 0.
function segmentFirstSeed(pass, target) {
  return ((pass * target + 1) % 0x100000000) || 1;
}

function segmentChunks(wrapped, payloadSize) {
  const K = Math.max(1, Math.ceil(wrapped.length / payloadSize));
  const padded = wrapped.length === K * payloadSize ? wrapped : new Uint8Array(K * payloadSize);
  if (padded !== wrapped) padded.set(wrapped);
  const chunks = new Array(K);
  for (let i = 0; i < K; i++) chunks[i] = padded.subarray(i * payloadSize, (i + 1) * payloadSize);
  return { K, chunks };
}

async function computeTransferId(manifestBytes, segment0Sha) {
  const input = new Uint8Array(manifestBytes.length + segment0Sha.length);
  input.set(manifestBytes, 0);
  input.set(segment0Sha, manifestBytes.length);
  const digest = await computeSHA256(input);
  let id = 0n;
  for (let i = 0; i < 8; i++) id = (id << 8n) | BigInt(digest[i]);
  return { id, hex: id.toString(16).padStart(16, "0") };
}

let segmentsCdfK = 0;
let segmentsCdf = null;
function segmentsChooseIndices(seed, K) {
  if (segmentsCdfK !== K) { segmentsCdf = robustSolitonCdf(K); segmentsCdfK = K; }
  const next = createPRNG(seed);
  const degree = Math.min(sampleDegree(segmentsCdf, next() / 0x100000000), K);
  const indices = new Set();
  while (indices.size < degree) indices.add(next() % K);
  return indices;
}

// The v3 receiver already accepts arbitrary seeds. Swap positions so a
// repeat pass never reuses any of the systematic or parity droplets.
function segmentWireSeed(k, position) {
  const seeds = k === 9 ? SEG_SEEDS_9 : k === 11 ? SEG_SEEDS_11 : k === 44 ? SEG_SEEDS_44 : null;
  if (!seeds) return position;
  if (position <= seeds.length) return seeds[position - 1];
  const index = seeds.indexOf(position);
  return index < 0 ? position : index + 1;
}

function buildSegmentedDroplet(chunks, seed, payload = new Uint8Array(chunks[0].length)) {
  // Payload offsets are not word-aligned. DataView still lets us combine
  // four bytes per XOR without changing the chunk layout on the wire.
  const out = new DataView(payload.buffer, payload.byteOffset, payload.length);
  let first = true;
  for (const idx of segmentsChooseIndices(seed, chunks.length)) {
    const chunk = chunks[idx];
    if (first) {
      payload.set(chunk);
      first = false;
      continue;
    }
    const input = new DataView(chunk.buffer, chunk.byteOffset, chunk.length);
    let i = 0;
    for (; i + 4 <= payload.length; i += 4) {
      out.setUint32(i, out.getUint32(i, true) ^ input.getUint32(i, true), true);
    }
    for (; i < payload.length; i++) payload[i] ^= chunk[i];
  }
  return payload;
}

function segmentsFrameCrc(pre, tail) {
  return crc32(tail, crc32(pre));
}

function buildSegmentedDataFrame(frameSize, meta, payload, frame = new Uint8Array(frameSize), magic = SEGMENTED_MAGIC) {
  if (SEG_DATA_HEADER_LEN + payload.length > frameSize) throw new Error("frame too small for payload");
  const view = new DataView(frame.buffer);
  view.setUint16(0, magic, false);
  view.setUint8(2, SEG_KIND_DATA);
  view.setBigUint64(3, BigInt(meta.transferId), false);
  view.setUint32(11, meta.segmentIndex, false);
  view.setUint32(15, meta.segmentCount, false);
  view.setUint32(19, meta.segmentSize, false);
  view.setUint32(23, meta.seed, false);
  view.setUint16(27, meta.K, false);
  view.setUint32(SEG_DATA_HEADER_PRE_CRC, segmentsFrameCrc(frame.subarray(0, SEG_DATA_HEADER_PRE_CRC), payload), false);
  if (frame.buffer !== payload.buffer) frame.set(payload, SEG_DATA_HEADER_LEN);
  return frame;
}

// A constant grey tail can fool the receiver's HDMI range calibration.
// Use the same full-range filler on every pass so XOR equations agree.
// Only bytes beyond the protected content length are filled.
function fillSegmentPadding(bytes, start) {
  if (start >= bytes.length) return;
  const next = createPRNG(0x5E67);
  const end = Math.min(bytes.length, start + 4096);
  for (let i = start; i < end; i++) bytes[i] = next() & 255;
  for (let i = end; i < bytes.length; i += i - start) {
    bytes.copyWithin(i, start, i);
  }
}

// Inline format: a compact copy of the transfer metadata in each droplet.
// Allocate and encode the static fields once per segment. CRC covers both
// the metadata and the payload, including any last-chunk padding.
function inlinePrefixSize(name, codec = "fountain") {
  return SEG_INLINE_FIXED + segmentsUtf8.encode(name).length + (codec === "zones" ? 4 * SEG_ZONE_COUNT : 0);
}

function inlineSegmentFrame(frameSize, h, index, K, magic = SEGMENTED_MAGIC, codec = "fountain", buffer) {
  const rs = codec !== "fountain", zones = codec === "zones";
  if (rs && K > SEG_RS_MAX_K) throw new Error("Too many RS rows");
  const name = segmentsUtf8.encode(h.name);
  const end = SEG_INLINE_FIXED + name.length;
  if (name.length > SEG_MAX_NAME_BYTES || end >= frameSize) throw new Error("Invalid inline header size");
  // Every byte (header, optional CRC table, payload) is overwritten below.
  const frame = new Uint8Array(buffer?.byteLength === frameSize ? buffer : frameSize);
  const view = new DataView(frame.buffer);
  view.setUint16(0, magic, false);
  view.setUint8(2, zones ? SEG_KIND_ZONED : rs ? SEG_KIND_RS : SEG_KIND_INLINE);
  view.setBigUint64(3, BigInt(h.transferId), false);
  view.setBigUint64(11, BigInt(h.totalSize), false);
  view.setUint32(19, h.manifestSize, false);
  view.setUint32(23, h.segmentSize, false);
  view.setUint32(27, h.segmentCount, false);
  view.setUint16(31, name.length, false);
  view.setUint32(33, index, false);
  view.setUint16(41, K, false);
  frame.set(name, SEG_INLINE_FIXED - 4);
  const table = frame.subarray(end, end + (zones ? 4 * SEG_ZONE_COUNT : 0));
  const pre = frame.subarray(0, end - 4), payload = frame.subarray(end + table.length);
  function finish(seed) {
    if (rs) seed = (seed - 1) % 255 + 1;
    view.setUint32(37, seed, false);
    if (zones) {
      for (let z = 0; z < SEG_ZONE_COUNT; z++) {
        const part = payload.subarray(payload.length * z / SEG_ZONE_COUNT, payload.length * (z + 1) / SEG_ZONE_COUNT);
        view.setUint32(end + 4 * z, crc32(part), false);
      }
    }
    view.setUint32(end - 4, segmentsFrameCrc(pre, zones ? table : payload), false);
    return frame;
  }
  return { frame, payload, finish, render(chunks, seed) {
    if (rs) rsEncode(chunks, (seed - 1) % 255, payload);
    else buildSegmentedDroplet(chunks, seed, payload);
    return finish(seed);
  } };
}

function buildSegmentedHeaderFrame(frameSize, h, magic = SEGMENTED_MAGIC) {
  const name = segmentsUtf8.encode(h.name);
  if (name.length > SEG_MAX_NAME_BYTES) throw new Error("transfer name exceeds 1024 UTF-8 bytes");
  if (SEG_HEADER_FRAME_PRE_CRC + name.length + 4 > frameSize) throw new Error("frame too small for header");
  const frame = new Uint8Array(frameSize);
  const view = new DataView(frame.buffer);
  view.setUint16(0, magic, false);
  view.setUint8(2, SEG_KIND_HEADER);
  view.setBigUint64(3, BigInt(h.transferId), false);
  view.setBigUint64(11, BigInt(h.totalSize), false);
  view.setUint32(19, h.manifestSize, false);
  view.setUint32(23, h.segmentSize, false);
  view.setUint32(27, h.segmentCount, false);
  view.setUint16(31, name.length, false);
  frame.set(name, SEG_HEADER_FRAME_PRE_CRC);
  const crc = segmentsFrameCrc(frame.subarray(0, SEG_HEADER_FRAME_PRE_CRC), name);
  view.setUint32(SEG_HEADER_FRAME_PRE_CRC + name.length, crc, false);
  return frame;
}
