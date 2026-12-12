// Systematic Cauchy RS. The worker keeps one padded segment in Wasm memory.
// Browsers without SIMD or with a restrictive CSP use the same field in JS.
let rsModule, rsLast, rsTables;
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

function rsEncode(chunks, row, dst) {
  const k = chunks.length, n = dst.length;
  if (row < k) { dst.set(chunks[row]); return; }
  if (rsModule === undefined) {
    try {
      const bytes = Uint8Array.from(atob(RS_WASM), c => c.charCodeAt(0));
      rsModule = new WebAssembly.Instance(new WebAssembly.Module(bytes)).exports;
    } catch { rsModule = null; }
  }
  if (rsModule && (k + 1) * n <= 48 * 1024 * 1024) {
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
