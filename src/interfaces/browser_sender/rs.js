// Systematic Cauchy RS. The worker keeps one padded segment in Wasm memory.
// Browsers without SIMD or with a restrictive CSP use the same field in JS.
let rsModule, rsLast, rsTables;
function loadCodec() {
  try {
    const bytes = Uint8Array.from(atob(RS_WASM), c => c.charCodeAt(0));
    return new WebAssembly.Instance(new WebAssembly.Module(bytes)).exports;
  } catch { return null; }
}

// Reuse the same ImageData view on every draw. Keep the display instance
// separate so a synchronous RS fallback cannot overwrite its colour table.
function create555Surface(width, height, table) {
  try {
    const size = width * height * 15 / 8;
    if (!Number.isInteger(size) || size % 15 || size > 16 * 1024 * 1024) return null;
    const codec = loadCodec();
    if (!codec?.rgb555) return null;
    const base = codec.arena(), memory = codec.memory.buffer;
    new Uint32Array(memory, base, table.length).set(table);
    const input = new Uint8Array(memory, base + table.byteLength, size);
    let image;
    return {
      render(bytes) {
        if (bytes.length !== size) return null;
        input.set(bytes);
        const offset = codec.rgb555(size);
        if (!offset) return null;
        image ??= new ImageData(new Uint8ClampedArray(memory, base + offset, width * height * 4), width, height);
        return image;
      },
    };
  } catch { return null; }
}

function rsField() {
  const exp = new Uint8Array(510), log = new Uint16Array(256);
  for (let i = 0, x = 1; i < 255; i++) {
    log[x] = i;
    exp[i] = exp[i + 255] = x;
    x = (x << 1) ^ ((x & 128) ? 0x11d : 0);
  }
  return Array.from({ length: 256 }, (_, c) =>
    Uint8Array.from(log, (v, x) => x && c ? exp[255 - log[c] + v] : 0));
}

const RS_ARENA_BYTES = 48 * 1024 * 1024;

// Tile across bytes, keeping all K inputs for one stripe in the Wasm
// arena. Copy each input once for the entire batch of parity equations.
function rsEncodeTiles(chunks, frames, seed, tile = 128 * 1024) {
  if (rsModule === undefined) rsModule = loadCodec();
  if (!rsModule) return false;
  const k = chunks.length, width = chunks[0].length;
  const parity = [];
  for (const [i, { payload }] of frames.entries()) {
    const row = (seed - 1 + i) % 255;
    if (row < k) payload.set(chunks[row]);
    else parity.push({ row, payload });
  }
  if (!parity.length) return true;
  tile = Math.min(tile, width, Math.floor(RS_ARENA_BYTES / (k + 1)));
  const arena = new Uint8Array(rsModule.memory.buffer, rsModule.arena(), (k + 1) * tile);
  rsLast = null;
  for (let start = 0; start < width; start += tile) {
    const n = Math.min(tile, width - start);
    for (let i = 0; i < k; i++) arena.set(chunks[i].subarray(start, start + n), i * n);
    for (const { row, payload } of parity) {
      const offset = rsModule.parity(k, n, row);
      if (!offset) return false;
      payload.set(arena.subarray(offset, offset + n), start);
    }
  }
  return true;
}

function rsEncode(chunks, row, dst) {
  const k = chunks.length, n = dst.length;
  if (row < k) { dst.set(chunks[row]); return; }
  if (rsModule === undefined) rsModule = loadCodec();
  if (rsModule && (k + 1) * n > RS_ARENA_BYTES) {
    if (rsEncodeTiles(chunks, [{ payload: dst }], row + 1)) return;
  } else if (rsModule) {
    const arena = new Uint8Array(rsModule.memory.buffer, rsModule.arena(), (k + 1) * n);
    if (rsLast?.deref() !== chunks) {
      for (let i = 0; i < k; i++) arena.set(chunks[i], i * n);
      rsLast = typeof WeakRef === "function" ? new WeakRef(chunks) : null;
    }
    const offset = rsModule.parity(k, n, row);
    if (offset) { dst.set(arena.subarray(offset, offset + n)); return; }
  }
  rsTables ??= rsField();
  dst.fill(0);
  for (let i = 0; i < k; i++) {
    const table = rsTables[row ^ i], src = chunks[i];
    for (let j = 0; j < n; j++) dst[j] ^= table[src[j]];
  }
}
