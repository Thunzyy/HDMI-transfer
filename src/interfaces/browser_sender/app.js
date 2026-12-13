  // ── PRNG + Robust Soliton ─────────────
  function createPRNG(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x9e3779b9) >>> 0;
      let t = a ^ (a >>> 16); t = Math.imul(t, 0x21f0aaad) >>> 0;
      t ^= t >>> 15; t = Math.imul(t, 0x735a2d97) >>> 0; t ^= t >>> 15;
      return t >>> 0;
    };
  }
  const RSD_C = 0.1, RSD_DELTA = 0.05;
  const RSD_CDF_CACHE_MAX = 8;
  const rsdCdfCache = new Map();
  function robustSolitonCdf(K) {
    const cached = rsdCdfCache.get(K);
    if (cached) return cached;
    if (K === 1) return [0.0, 1.0];
    const rho = new Array(K+1).fill(0); rho[1] = 1.0/K;
    for (let d = 2; d <= K; d++) rho[d] = 1.0/(d*(d-1));
    const S = RSD_C * Math.log(K/RSD_DELTA) * Math.sqrt(K);
    const pivot = Math.max(1, Math.floor(K/S));
    const tau = new Array(K+1).fill(0);
    for (let d = 1; d < Math.min(pivot,K+1); d++) tau[d] = S/(K*d);
    if (pivot <= K) tau[pivot] += (S/K)*Math.log(S/RSD_DELTA);
    let Z = 0; for (let d = 1; d <= K; d++) Z += rho[d]+tau[d];
    const cdf = new Array(K+1).fill(0); let cum = 0;
    for (let d = 1; d <= K; d++) { cum += (rho[d]+tau[d])/Z; cdf[d] = cum; }
    cdf[K] = 1.0;
    if (rsdCdfCache.size >= RSD_CDF_CACHE_MAX) rsdCdfCache.clear();
    rsdCdfCache.set(K, cdf);
    return cdf;
  }
  function sampleDegree(cdf, r) {
    let lo = 1, hi = cdf.length-1;
    while (lo < hi) { const mid = (lo+hi)>>1; if (cdf[mid] < r) lo = mid+1; else hi = mid; }
    return Math.max(1, Math.min(lo, cdf.length-1));
  }

  // ── CRC32 ──────────────────────────────
  const CRC32_TABLE = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let j = 0; j < 8; j++) c = (c & 1) ? ((c >>> 1) ^ 0xEDB88320) : (c >>> 1);
    CRC32_TABLE[i] = c >>> 0;
  }
  // Slicing by eight removes the byte-at-a-time dependency on dense frames.
  const crcLanes = [CRC32_TABLE];
  for (let n = 1; n < 8; n++) {
    crcLanes.push(crcLanes[n - 1].map(c => CRC32_TABLE[c & 255] ^ (c >>> 8)));
  }
  function crc32(bytes, previous = 0) {
    let crc = previous ^ 0xFFFFFFFF;
    let i = 0;
    if (bytes.length >= 64 && bytes instanceof Uint8Array) {
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
      const [t0, t1, t2, t3, t4, t5, t6, t7] = crcLanes;
      for (; i + 8 <= bytes.length; i += 8) {
        const a = crc ^ view.getUint32(i, true), b = view.getUint32(i + 4, true);
        crc = t7[a & 255] ^ t6[(a >>> 8) & 255] ^ t5[(a >>> 16) & 255] ^ t4[a >>> 24]
            ^ t3[b & 255] ^ t2[(b >>> 8) & 255] ^ t1[(b >>> 16) & 255] ^ t0[b >>> 24];
      }
    }
    for (; i < bytes.length; i++) crc = CRC32_TABLE[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
    return (crc ^ 0xFFFFFFFF) >>> 0;
  }
  async function computeSHA256(uint8Array) {
    // crypto.subtle exists only in secure contexts. A sender page opened from
    // the receiver over the LAN (http://<receiver>:5000/sender) is not one.
    if (globalThis.crypto && crypto.subtle) {
      return new Uint8Array(await crypto.subtle.digest('SHA-256', uint8Array));
    }
    return sha256Portable(uint8Array);
  }

  // FIPS 180-4 SHA-256, used only where crypto.subtle is unavailable.
  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);

  function sha256Portable(bytes) {
    const h = new Uint32Array([
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ]);
    const w = new Uint32Array(64);
    const length = bytes.length;
    const tailLength = ((length + 9 + 63) & ~63) - (length & ~63);
    const tail = new Uint8Array(tailLength);
    tail.set(bytes.subarray(length & ~63));
    tail[length & 63] = 0x80;
    const tailView = new DataView(tail.buffer);
    tailView.setUint32(tailLength - 8, Math.floor(length / 0x20000000));
    tailView.setUint32(tailLength - 4, (length * 8) >>> 0);
    const block = (data, offset) => {
      for (let i = 0; i < 16; i++) {
        const j = offset + i * 4;
        w[i] = (data[j] << 24) | (data[j + 1] << 16) | (data[j + 2] << 8) | data[j + 3];
      }
      for (let i = 16; i < 64; i++) {
        const a = w[i - 15], b = w[i - 2];
        const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3);
        const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
      }
      let a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
      for (let i = 0; i < 64; i++) {
        const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        const t1 = (k + S1 + ((e & f) ^ (~e & g)) + SHA256_K[i] + w[i]) | 0;
        const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        const t2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        k = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
      }
      h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += k;
    };
    const fullBlocks = length & ~63;
    for (let offset = 0; offset < fullBlocks; offset += 64) block(bytes, offset);
    for (let offset = 0; offset < tailLength; offset += 64) block(tail, offset);
    const out = new Uint8Array(32);
    const outView = new DataView(out.buffer);
    for (let i = 0; i < 8; i++) outView.setUint32(i * 4, h[i]);
    return out;
  }

  // ── DOM-free worker entry ───────────────
  // The standalone HTML carries the same codec in both contexts. A worker
  // receives only a Blob spanning the next segment, never the whole stream.
  if (typeof document === "undefined") {
    self.onmessage = async ({ data }) => {
      try {
        const batch = await prepareInlineFrames(data);
        self.postMessage(batch, batch.frames.map(frame => frame.buffer));
      } catch {
        self.postMessage(null);
      }
    };
    return;
  }
  const senderSource = document.currentScript.textContent;

  // Inside the receiver web UI the page already carries the brand and shell.
  if (window.self !== window.top) document.documentElement.classList.add("embedded");

  function initSenderPanel() {
    const panel = document.getElementById("side");
    const button = document.getElementById("toggleSenderPanel");
    const desktop = matchMedia("(min-width: 761px)");
    const key = "hdmi_transfer_sender_panel_collapsed";
    let collapsed = false;
    try { collapsed = localStorage.getItem(key) === "true"; } catch {}

    // In the same-origin shell, put the control alongside the centered brand.
    const frame = window.frameElement;
    const slot = frame?.id === "sender-frame" && frame.ownerDocument.getElementById("senderPanelSlot");
    if (slot) {
      document.getElementById("senderPanelHead").remove();
      button.setAttribute("aria-controls", frame.id);
      slot.replaceChildren(button);
    }

    function render() {
      const compact = desktop.matches && collapsed;
      panel.classList.toggle("collapsed", compact);
      const label = compact ? "Show sender settings" : "Hide sender settings";
      button.setAttribute("aria-expanded", String(!compact));
      button.setAttribute("aria-label", label);
      if (slot) {
        slot.hidden = !desktop.matches;
        slot.style.width = panel.offsetWidth + "px";
        button.dataset.floatTip = label;
      } else {
        button.title = label;
      }
    }

    button.addEventListener("click", () => {
      collapsed = !collapsed;
      try { localStorage.setItem(key, String(collapsed)); } catch {}
      render();
    });
    desktop.addEventListener("change", render);
    render();
  }

  initSenderPanel();

  const BPC_LEVELS = {
    1: [0, 255],
    2: [0, 85, 170, 255],
    3: [0, 36, 73, 109, 146, 182, 219, 255],
    4: Array.from({ length: 16 }, (_, i) => i * 17),
    5: Array.from({ length: 32 }, (_, i) => Math.round(i * 255 / 31)),
  };

  const defaultGrid = PROFILES[DEFAULT_TRANSFER_PROFILE];
  const config = {
    protocol: DEFAULT_TRANSFER_MODE, bpc: DEFAULT_TRANSFER_BPC,
    profileName: DEFAULT_TRANSFER_PROFILE, width: defaultGrid.width, height: defaultGrid.height, blockSize: defaultGrid.blockSize,
    fountainRedundancy: 1.5,
    sequentialRedundancy: 1,
    fountainAutoStop: true,
    targetFps: defaultGrid.targetFps, fpsMode: "auto", manualFps: defaultGrid.targetFps, detectedHz: null,
    cols: 0, rows: 0, bitsPerFrame: 0, bytesPerFrame: 0, payloadSize: 0,
  };
  const runtimeOptions = {
    receiverApi: false,
    apiBaseUrl: "",
    debugTitle: false,
    // Optional `segmentSize` URL parameter: smaller segments make resume
    // testable over slow links. Range 64 KiB..32 MiB, else the default.
    segmentSizeLimit: SEG_DEFAULT_SEGMENT_SIZE,
    // Sender PC chosen on this page ("This PC"), when it was opened from the
    // receiver. Turns on the receiver API: Start arms the receiver itself.
    senderPc: null,
  };

  function recalcDerived() {
    config.cols = config.width / config.blockSize;
    config.rows = config.height / config.blockSize;
    config.bitsPerFrame = config.rows * config.cols * 3 * config.bpc;
    config.bytesPerFrame = config.bitsPerFrame / 8;
    const headerLen = config.protocol === "fountain" ? FOUNTAIN_HEADER_LEN : SEQ_HEADER_LEN;
    config.payloadSize = config.protocol === "sequential"
      ? Math.min(65535, config.bytesPerFrame - headerLen)
      : config.bytesPerFrame - headerLen;
  }

  function getEffectiveFps() {
    const maxHz = config.detectedHz || 60;
    let fps;
    if (config.fpsMode === "manual") fps = config.manualFps;
    else if (config.fpsMode === "profile") {
      const p = PROFILES[config.profileName];
      fps = p ? p.targetFps : 60;
    } else fps = maxHz;
    return Math.min(fps, maxHz);
  }

  function bytesPerFrameForBpc(bpc) {
    return (config.rows * config.cols * 3 * bpc) / 8;
  }

  // ── Refresh rate detection ─────────────
  function detectRefreshRate(sampleCount = 90) {
    return new Promise((resolve) => {
      const samples = []; let lastTime = 0, frameCount = 0;
      function measure(ts) {
        if (lastTime > 0) samples.push(ts - lastTime);
        lastTime = ts; frameCount++;
        if (frameCount < sampleCount) requestAnimationFrame(measure);
        else {
          const valid = samples.slice(5).sort((a, b) => a - b);
          const median = valid[Math.floor(valid.length / 2)];
          const hz = Math.round(1000 / median);
          resolve(Math.min(360, Math.max(1, hz)));
        }
      }
      requestAnimationFrame(measure);
    });
  }

  // ── DOM ────────────────────────────────
  const canvas = document.getElementById("canvas");
  const ctx = canvas.getContext("2d", { alpha: false });
  ctx.imageSmoothingEnabled = false;
  let surface555;
  let imageData = ctx.createImageData(config.width, config.height);
  let buf = new Uint32Array(imageData.data.buffer);

  const canvasWrap = document.getElementById("canvas-wrap");
  const hud = document.getElementById("hud");

  const dropZone = document.getElementById("dropZone");
  const fileInput = document.getElementById("fileInput");
  const fileInputAlt = document.getElementById("fileInputAlt");
  const folderInput = document.getElementById("folderInput");
  const folderInputAlt = document.getElementById("folderInputAlt");
  const fileNameEl = document.getElementById("fileName");
  const fileSizeEl = document.getElementById("fileSize");
  const fileChunksEl = document.getElementById("fileChunks");
  const fileCountEl = document.getElementById("fileCount");
  const segmentTotal = document.getElementById("segmentTotal");
  const startAtRow = document.getElementById("startAtRow");
  const startSegmentInput = document.getElementById("startSegment");
  const lastSentHint = document.getElementById("lastSentHint");
  const chipProfile = document.getElementById("chipProfile");
  const chipSpeed = document.getElementById("chipSpeed");
  const chipFps = document.getElementById("chipFps");

  const startBtn = document.getElementById("startBtn");
  const recalibrateBtn = document.getElementById("recalibrateBtn");

  const bpcSelect = document.getElementById("bpcSelect");
  const protocolSelect = document.getElementById("protocolSelect");
  const profileSelect = document.getElementById("profileSelect");
  const resolutionSelect = document.getElementById("resolutionSelect");
  const depthPolicy = document.getElementById("depthPolicy");
  const displaySetup = document.getElementById("displaySetup");
  const displaySummary = document.getElementById("displaySummary");
  const sweepRange = document.getElementById("sweepRange");
  if (new URLSearchParams(location.search).get("sweep") === "full") sweepRange.value = "full";
  const transferPreset = document.getElementById("transferPreset");
  const rgb545 = document.getElementById("rgb545");
  const gpuRender = document.getElementById("gpuRender");
  const rsRows = document.getElementById("rsRows");
  const interleave = document.getElementById("interleave");
  const alignSegments = document.getElementById("alignSegments");
  const codecSelect = document.getElementById("codecSelect");
  const blockSizeSelect = document.getElementById("blockSizeSelect");
  const fountainRedundancyRow = document.getElementById("fountainRedundancyRow");
  const fountainAutoStopInput = document.getElementById("fountainAutoStopInput");
  const fountainRedundancyInput = document.getElementById("fountainRedundancyInput");
  const sequentialRedundancyRow = document.getElementById("sequentialRedundancyRow");
  const sequentialRedundancyInput = document.getElementById("sequentialRedundancyInput");
  const fpsModeSelect = document.getElementById("fpsModeSelect");
  const manualFpsInput = document.getElementById("manualFpsInput");
  const manualRow = document.getElementById("manualRow");
  const detectedHzEl = document.getElementById("detectedHz");
  const statMonitor = document.getElementById("statMonitor");
  const statGrid = document.getElementById("statGrid");
  const statFrame = document.getElementById("statFrame");
  const statRate = document.getElementById("statRate");
  const statTargetRow = document.getElementById("statTargetRow");
  const statTargetLabel = document.getElementById("statTargetLabel");
  const statTarget = document.getElementById("statTarget");
  const configWarningEl = document.getElementById("configWarning");
  const modeCallout = document.getElementById("modeCallout");
  const advToggle = document.getElementById("advToggle");
  const advBody = document.getElementById("advBody");
  const senderPcOptions = document.getElementById("senderPcOptions");
  const senderPcSelect = document.getElementById("senderPcSelect");
  const senderPcInfo = document.getElementById("senderPcInfo");
  const tuneBtn = document.getElementById("tuneBtn");
  const testFileBtn = document.getElementById("testFileBtn");
  const tuneResults = document.getElementById("tuneResults");
  const tuneDetails = document.getElementById("tuneDetails");
  const newPcForm = document.getElementById("newPcForm");
  const newPcName = document.getElementById("newPcName");

  const statusLabel = document.getElementById("statusLabel");
  const headerFrames = document.getElementById("headerFrames");
  const headerK = document.getElementById("headerK");
  const headerTime = document.getElementById("headerTime");
  const headerFps = document.getElementById("headerFps");
  const hudFps = document.getElementById("hudFps");
  const hudFrames = document.getElementById("hudFrames");
  const hudK = document.getElementById("hudK");
  const hudTime = document.getElementById("hudTime");
  const segmentRow = document.getElementById("segmentRow");
  const etaRow = document.getElementById("etaRow");
  const headerSegment = document.getElementById("headerSegment");
  const headerEta = document.getElementById("headerEta");
  const hudSegment = document.getElementById("hudSegment");
  const hudEta = document.getElementById("hudEta");

  const textEncoder = new TextEncoder();
  const preflightNameBytes = textEncoder.encode(PREFLIGHT_FILENAME);
  let preflightPayloadPromise = null;
  const receiverStatusRequests = new Set();
  let lastReceiverStatus = {};
  const FOUNTAIN_RECEIVER_WAIT_POLL_MS = 300;
  // Linked, every segment already on the receiver: header frames until it has
  // finished the transfer (finalize hashes everything: about a minute for 9 GB).
  const SEG_FINALIZE_WAIT_MAX_MS = 5 * 60 * 1000;
  const FOUNTAIN_RECEIVER_WAIT_MIN_MS = 30000;
  const TRIAL_PREFLIGHT_TIMEOUT_MS = 12000;
  const TRIAL_MIN_WAIT_MS = 15000;
  const RECEIVER_OPENING_GRACE_MS = 20000;
  const SENDER_PC_KEY = "hdmi_transfer_sender_pc_id";
  const LAST_SEGMENT_KEY = "hdmi_transfer_last_segment_";

  // ── State ──────────────────────────────
  const state = {
    chunks: [], K: 0, seed: 1, frame: 0, running: false,
    runId: 0, offlineCalibrationConfirmed: false, offlineConfirmationReady: false,
    fullscreenSettleUntil: 0,
    preflightPayloads: {},
    bits: new Uint8Array(config.rows * config.cols * 3),
    vals: new Uint8Array(config.rows * config.cols * 3),
    raf: null,
    rawWrapped: null, rawBytes: null, sha256Hash: null,
    fileName: null, fileSize: 0, startTime: 0,
    lastRenderAt: 0,
    rsdCdf: null,
    fountainTargetFrames: 0,
    // Sequential state
    seqPhase: "start", // "start" | "data" | "end"
    seqDataIdx: 0, seqRepeat: 0,
    phase: "idle",
    preflightFrames: 0,
    preflightPayload: null,
    preflightPhase: "path",
    preflightRenderBpc: PREFLIGHT_BITS_PER_CHANNEL,
    preflightRequestedBpc: PREFLIGHT_BITS_PER_CHANNEL,
    preflightNegotiatedBpc: PREFLIGHT_BITS_PER_CHANNEL,
    receiverDrivenFountainStop: false,
    trial: false,
    tuning: false,
    runDone: null,
    // Segmented (v3) transfers. `selection` is what the user picked, kept so a
    // protocol change can load it again in the other mode.
    selection: null, loadToken: 0,
    stream: null, transfer: null,
    segmented: false, // the current run sends v3 frames
    segQueue: [], segPos: 0, depth: 1, group: null, pendingGroups: [],
    spareBuffers: [], manifestRows: [],
    pacing: null,
    seg: null, // { index, K, chunks, sent, target, pos, seed, pass, payloadSize, wrappedLength }
    segLinked: false, // the run asks the receiver which segments it has
    repairHashes: new Map(),
    segPasses: new Map(), // offline: segment index -> passes started, for fresh seeds
    segHeaderOnly: false, // linked: nothing missing, header frames until the receiver finishes
    frameWorkers: [],
    ahead: [], // ordered promises, at most one per worker or one normal read
  };

  // ── Config ─────────────────────────────
  function validateConfig() {
    if (config.width % config.blockSize !== 0 || config.height % config.blockSize !== 0) {
      configWarningEl.textContent = `${config.width}x${config.height} not divisible by block size ${config.blockSize}`;
      configWarningEl.style.display = "block";
      configWarningEl.className = "side-note warn";
      return false;
    }
    configWarningEl.style.display = "none";
    return true;
  }

  function applyConfig() {
    recalcDerived();
    const valid = validateConfig();
    canvas.width = config.width; canvas.height = config.height;
    surface555 = undefined;
    imageData = ctx.createImageData(config.width, config.height);
    buf = new Uint32Array(imageData.data.buffer);
    state.vals = new Uint8Array(config.rows * config.cols * 3);
    if (state.rawBytes) {
      rechunk();
      startBtn.disabled = !valid || state.K === 0;
    } else if (isSegmentedLoaded()) {
      startBtn.disabled = !valid;
      // Recompute the transfer id when the frame layout moves a boundary.
      if (state.selection && plannedSize(state.stream) !== state.transfer.segmentSize) {
        loadSelection(state.selection);
      }
    } else { startBtn.disabled = true; }
    updateDerivedStats(); updateChips(); saveSettings();
  }

  const APP_SETTINGS_KEY = "hdmi_transfer_settings";
  const STORAGE_KEY = "hdmi_transfer_sender_settings";
  function saveSettings() {
    if (state.tuning || applyingSenderPc || runtimeOptions.senderPc) return;
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify({
      settingsVersion: 2, depthPolicy: depthPolicy.value, rsRows: +rsRows.value, interleave: +interleave.value, codec: codecSelect.value, aligned: alignSegments.checked, gpu: gpuRender.checked, rgb545: rgb545.checked,
      protocol: config.protocol, bpc: config.bpc,
      profileName: config.profileName, width: config.width, height: config.height,
      blockSize: config.blockSize, fpsMode: config.fpsMode, manualFps: config.manualFps,
      fountainRedundancy: config.fountainRedundancy,
      sequentialRedundancy: config.sequentialRedundancy,
      fountainAutoStop: config.fountainAutoStop,
    })); } catch(e) {}
  }
  function applySharedAppDefaults() {
    try {
      const raw = localStorage.getItem(APP_SETTINGS_KEY);
      if (!raw) return;
      const d = JSON.parse(raw);
      if (d.defaultMode === "fountain" || d.defaultMode === "sequential") {
        config.protocol = d.defaultMode;
      }
      if (d.defaultBpc && [1, 2, 3, 4, 5].includes(Number(d.defaultBpc))) {
        config.bpc = Number(d.defaultBpc);
      }
      if (d.defaultProfile && PROFILES[d.defaultProfile]) {
        const p = PROFILES[d.defaultProfile];
        Object.assign(config, {
          profileName: d.defaultProfile,
          width: p.width,
          height: p.height,
          blockSize: p.blockSize,
          targetFps: p.targetFps,
        });
      }
    } catch (e) {}
  }

  function loadSettings() {
    applySharedAppDefaults();
    try {
      const raw = localStorage.getItem(STORAGE_KEY); if (!raw) return;
      const d = JSON.parse(raw);
      const isLegacySettings = Number(d.settingsVersion || 0) < 2;
      rsRows.value = String([16, 32, 64].includes(d.rsRows) ? d.rsRows : 0);
      alignSegments.checked = d.aligned === true;
      depthPolicy.value = d.depthPolicy === "fixed" ? "fixed" : "auto";
      gpuRender.checked = d.gpu === true;
      rgb545.checked = d.rgb545 === true;
      interleave.value = String([2, 4, 8].includes(d.interleave) ? d.interleave : 1);
      if (["rs", "zones"].includes(d.codec)) codecSelect.value = d.codec;
      if (d.protocol) config.protocol = d.protocol;
      if (d.bpc && [1,2,3,4,5].includes(d.bpc)) config.bpc = d.bpc;
      if (d.profileName && PROFILES[d.profileName]) {
        const p = PROFILES[d.profileName];
        Object.assign(config, { profileName: d.profileName, width: p.width, height: p.height, blockSize: p.blockSize, targetFps: p.targetFps });
      } else if (d.profileName === "custom") {
        config.profileName = "custom";
        if (d.width) config.width = d.width; if (d.height) config.height = d.height;
        if (d.blockSize) config.blockSize = d.blockSize;
      }
      if (isLegacySettings) config.fpsMode = "auto";
      else if (d.fpsMode) config.fpsMode = d.fpsMode;
      if (d.manualFps) config.manualFps = d.manualFps;
      if (typeof d.fountainRedundancy === "number" && Number.isFinite(d.fountainRedundancy)) {
        config.fountainRedundancy = d.fountainRedundancy >= 1 ? Math.min(5, d.fountainRedundancy) : 1.5;
      }
      if (typeof d.sequentialRedundancy === "number" && Number.isFinite(d.sequentialRedundancy)) {
        config.sequentialRedundancy = Math.max(1, Math.min(16, Math.floor(d.sequentialRedundancy)));
      } else if (isLegacySettings) {
        config.sequentialRedundancy = 1;
      }
      if (typeof d.fountainAutoStop === "boolean") config.fountainAutoStop = d.fountainAutoStop;
    } catch(e) {}
  }

  function parseBoolParam(value) {
    if (value == null || value === "") return null;
    const normalized = String(value).trim().toLowerCase();
    if (["1", "true", "yes", "on"].includes(normalized)) return true;
    if (["0", "false", "no", "off"].includes(normalized)) return false;
    return null;
  }

  function applyUrlParams() {
    const params = new URLSearchParams(window.location.search);
    const protocol = params.get("protocol");
    if (protocol === "fountain" || protocol === "sequential") {
      config.protocol = protocol;
    }

    const bpc = Number(params.get("bpc"));
    if ([1, 2, 3, 4, 5].includes(bpc)) config.bpc = bpc;

    const profileName = params.get("profile");
    if (profileName && PROFILES[profileName]) {
      const p = PROFILES[profileName];
      Object.assign(config, {
        profileName,
        width: p.width,
        height: p.height,
        blockSize: p.blockSize,
        targetFps: p.targetFps,
      });
    }

    const fpsMode = params.get("fpsMode");
    if (["auto", "profile", "manual"].includes(fpsMode)) {
      config.fpsMode = fpsMode;
    }

    const manualFps = Number(params.get("manualFps"));
    if (Number.isFinite(manualFps) && manualFps >= 1 && manualFps <= 360) {
      config.manualFps = manualFps;
      if (config.fpsMode === "manual") config.targetFps = manualFps;
    }

    const fountainRedundancyParam = params.get("fountainRedundancy");
    const fountainRedundancy = Number(fountainRedundancyParam);
    if (fountainRedundancyParam !== null && fountainRedundancyParam.trim() !== ""
        && Number.isFinite(fountainRedundancy)) {
      config.fountainRedundancy = Math.max(0, Math.min(5, fountainRedundancy));
    }

    const sequentialRedundancyParam = params.get("sequentialRepeat") || params.get("sequentialRedundancy");
    const sequentialRedundancy = Number(sequentialRedundancyParam);
    if (sequentialRedundancyParam !== null && sequentialRedundancyParam.trim() !== ""
        && Number.isFinite(sequentialRedundancy)) {
      config.sequentialRedundancy = Math.max(1, Math.min(16, Math.floor(sequentialRedundancy)));
    }

    const fountainAutoStop = parseBoolParam(params.get("fountainAutoStop"));
    if (fountainAutoStop !== null) {
      config.fountainAutoStop = fountainAutoStop;
    }
    const receiverApi = parseBoolParam(params.get("receiverApi"));
    const apiBaseUrl = params.get("apiBaseUrl");
    runtimeOptions.apiBaseUrl = apiBaseUrl ? apiBaseUrl.trim() : "";
    runtimeOptions.receiverApi = receiverApi === true || runtimeOptions.apiBaseUrl.length > 0;
    runtimeOptions.debugTitle = parseBoolParam(params.get("debugTitle")) === true;
    const segmentSizeParam = Number(params.get("segmentSize"));
    if (Number.isInteger(segmentSizeParam) && segmentSizeParam >= 65536
        && segmentSizeParam <= SEG_DEFAULT_SEGMENT_SIZE) {
      runtimeOptions.segmentSizeLimit = segmentSizeParam;
    }

    return {
      payloadUrl: params.get("payload") || params.get("payloadUrl") || "",
      payloadName: params.get("name") || params.get("payloadName") || "",
      autoStart: parseBoolParam(params.get("autostart")) === true,
      // From a sender PC's page on the receiver: select it, then tune or send one test file.
      senderPcId: params.get("pc") || "",
      senderPcAction: parseBoolParam(params.get("tune")) === true ? "tune"
        : parseBoolParam(params.get("trial")) === true ? "trial" : "",
    };
  }

  function resolveReceiverApiUrl(path) {
    return new URL(path, runtimeOptions.apiBaseUrl || window.location.origin).toString();
  }

  function isReceiverApiEnabled() {
    return runtimeOptions.receiverApi || runtimeOptions.apiBaseUrl.length > 0
      || runtimeOptions.senderPc !== null;
  }

  function updateDebugTitle() {
    if (!runtimeOptions.debugTitle) return;
    let status = "IDLE";
    if (state.running) {
      if (state.phase === "preflight") status = "PREFLIGHT";
      else if (state.phase === "wait_complete") status = "WAIT_RX";
      else status = "TX";
    }
    document.title =
      `HDMI Transfer · Sender [${status}] ` +
      `f=${state.frame} k=${state.K} ` +
      `inner=${window.innerWidth}x${window.innerHeight} ` +
      `screen=${window.screenX},${window.screenY} pf=${state.preflightFrames}`;
  }

  function fmtSize(b) {
    if (b < 1024) return b + " B";
    if (b < 1048576) return (b / 1024).toFixed(1) + " KB";
    if (b < 1073741824) return (b / 1048576).toFixed(2) + " MB";
    return (b / 1073741824).toFixed(2) + " GB";
  }

  // The monitor rate sits in the Signal rows; the note below them only
  // appears when that rate limits what the chosen settings ask for.
  function updateRefreshRateHint() {
    const detected = Number(config.detectedHz || 0);
    const target = Number(getEffectiveFps() || 0);
    statMonitor.textContent = detected > 0 ? `${detected} Hz` : "measuring…";
    let hint = "";
    if (detected > 0 && config.profileName === "speed" && detected < 120) {
      hint = `Speed needs a 120 Hz or faster output; this one runs at ${detected} Hz.`;
    } else if (detected > 0 && target > detected) {
      hint = `Frames are capped at ${detected} fps by this output.`;
    }
    detectedHzEl.textContent = hint;
    detectedHzEl.hidden = !hint;
  }

  function updateModeCallout() {
    if (!modeCallout) return;
    // With a profile, the profile block says it all; calibration is automatic.
    modeCallout.hidden = runtimeOptions.senderPc !== null;
    if (runtimeOptions.senderPc) return;
    if (isReceiverApiEnabled()) {
      modeCallout.className = "callout mode-callout warn";
      modeCallout.textContent =
        "Mode: Local 1-PC test. Receiver API is enabled for preflight and auto-stop coordination on this machine.";
      return;
    }
    modeCallout.hidden = true;
  }

  function getDisplayedThroughputKbps() {
    const fps = getEffectiveFps();
    if (config.protocol === "sequential") {
      return config.payloadSize * fps / Math.max(1, config.sequentialRedundancy) / 1024;
    }
    const segmented = isSegmentedLoaded() || !state.rawBytes;
    const payload = segmented ? segPayloadSize() : config.payloadSize;
    const dataShare = segmented && !inlineEnabled() ? 1 - 1 / SEG_HEADER_INTERVAL_FRAMES : 1;
    return payload * fps * dataShare / Math.max(1, config.fountainRedundancy) / 1024;
  }

  function updateDerivedStats() {
    const fps = getEffectiveFps();
    const kbps = getDisplayedThroughputKbps();
    statGrid.textContent = `${config.cols} × ${config.rows}`;
    statFrame.textContent = fmtSize(use545() ? segPayloadSize() : config.payloadSize);
    statRate.textContent = kbps >= 1024 ? `${(kbps / 1024).toFixed(2)} MB/s` : `${Math.round(kbps)} KB/s`;
    let targetLabel = "";
    let targetValue = "";
    if (config.protocol === "fountain" && state.K > 0) {
      targetLabel = "Droplets";
      targetValue = config.fountainAutoStop && state.fountainTargetFrames > 0
        ? `${state.fountainTargetFrames} (${config.fountainRedundancy.toFixed(2)}× K)`
        : "until stopped";
    } else if (config.protocol === "sequential" && config.sequentialRedundancy > 1) {
      targetLabel = "Repeat";
      targetValue = `${config.sequentialRedundancy}×`;
    }
    statTargetRow.hidden = !targetLabel;
    statTargetLabel.textContent = targetLabel;
    statTarget.textContent = targetValue;
    hudFps.textContent = fps;
    headerFps.textContent = fps;
    updateRefreshRateHint();
  }

  function updateChips() {
    sweepRange.hidden = !["balanced", "hd1", "hd2", "hd4", "hd6"].includes(config.profileName);
    sweepRange.querySelector('[value="dense"]').hidden = !!runtimeOptions.senderPc;
    if (runtimeOptions.senderPc && sweepRange.value === "dense") sweepRange.value = "current";
    rgb545.parentElement.hidden = !supports545(config.bpc, config.blockSize);
    gpuRender.parentElement.hidden = config.blockSize !== 1 || config.bpc < 4 || use545();
    const rs = config.protocol === "fountain" && segmentCodec() !== "fountain";
    rsRows.parentElement.hidden = !canGroupRows();
    alignSegments.parentElement.hidden = !rs || sharedRows() > 0;
    interleave.parentElement.hidden = !rs || runtimeOptions.receiverApi;
    // At most 512 MiB of source rows in one interleaved group.
    const maxDepth = sharedRows() ? Math.floor(512 * 1024 * 1024 / (sharedRows() * segmentFrameSize())) : 8;
    for (const option of interleave.options) option.disabled = +option.value > maxDepth;
    if (+interleave.value > maxDepth) interleave.value = String([8, 4, 2, 1].find(n => n <= maxDepth));
    codecSelect.parentElement.hidden = config.protocol !== "fountain" || !supportsRS(config.bpc, config.blockSize);
    const fps = getEffectiveFps();
    const kbps = getDisplayedThroughputKbps().toFixed(1);
    const names = { speed: "Speed", balanced: "Balanced", hd6: "1080p · 6 px", hd4: "1080p · 4 px", hd2: "1080p · 2 px", hd1: "1080p · 1 px", quality: "Quality", custom: "Custom" };
    const protoNames = { fountain: "Fountain", sequential: "Sequential" };
    document.getElementById("chipProtocol").textContent = protoNames[config.protocol] || config.protocol;
    chipProfile.textContent = names[config.profileName] || config.profileName;
    chipSpeed.textContent = "~" + kbps + " KB/s";
    chipFps.textContent = fps + " fps";
  }

  function setSettingsEnabled(enabled) {
    [
      bpcSelect, depthPolicy, transferPreset, sweepRange, displaySetup,
      protocolSelect,
      profileSelect,
      resolutionSelect,
      blockSizeSelect,
      codecSelect,
      alignSegments,
      rsRows,
      interleave,
      gpuRender,
      rgb545,
      fountainAutoStopInput,
      fpsModeSelect,
      manualFpsInput,
      sequentialRedundancyInput,
      startSegmentInput,
    ].forEach(el => el.disabled = !enabled);
    fountainRedundancyInput.disabled = !enabled;
    senderPcSelect.disabled = !enabled || state.tuning;
    refreshTuneButton();
  }

  function refreshProtocolControls() {
    fountainRedundancyRow.style.display = config.protocol === "fountain" ? "" : "none";
    sequentialRedundancyRow.style.display = config.protocol === "sequential" ? "" : "none";
    fountainAutoStopInput.checked = !!config.fountainAutoStop;
    document.getElementById("fountainAutoStopRow").style.display = config.protocol === "fountain" ? "" : "none";
    fountainRedundancyInput.disabled = state.running;
    sequentialRedundancyInput.disabled = state.running;
  }

  // ── Core helpers ───────────────────────
  function wrapWithMetadata(file, rawBytes, sha256Hash) {
    const nameBytes = textEncoder.encode((file && file.name) || "payload.bin");
    const total = 4 + 32 + 2 + nameBytes.length + rawBytes.length;
    const out = new Uint8Array(total); const view = new DataView(out.buffer);
    let offset = 0;
    view.setUint32(offset, rawBytes.length, false); offset += 4;
    out.set(sha256Hash, offset); offset += 32;
    view.setUint16(offset, nameBytes.length, false); offset += 2;
    out.set(nameBytes, offset); offset += nameBytes.length;
    out.set(rawBytes, offset);
    return out;
  }

  function sleep(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
  }

  async function getPreflightPayload() {
    if (!preflightPayloadPromise) {
      preflightPayloadPromise = computeSHA256(PREFLIGHT_FILE_BYTES).then((sha256Hash) => {
        const total = 4 + 32 + 2 + preflightNameBytes.length;
        const payload = new Uint8Array(total);
        const view = new DataView(payload.buffer);
        let offset = 0;
        view.setUint32(offset, PREFLIGHT_FILE_BYTES.length, false);
        offset += 4;
        payload.set(sha256Hash, offset);
        offset += 32;
        view.setUint16(offset, preflightNameBytes.length, false);
        offset += 2;
        payload.set(preflightNameBytes, offset);
        return payload;
      });
    }
    return new Uint8Array(await preflightPayloadPromise);
  }

  function applyPreflightVisualFiller(frameBytes, usedPrefixLen) {
    const start = Math.max(0, usedPrefixLen | 0);
    if (start >= frameBytes.length) return;
    const pattern = PREFLIGHT_FILLER_BYTES;
    for (let offset = start; offset < frameBytes.length; offset += pattern.length) {
      const length = Math.min(pattern.length, frameBytes.length - offset);
      frameBytes.set(pattern.subarray(0, length), offset);
    }
  }

  async function getReceiverStatus() {
    if (!isReceiverApiEnabled()) {
      throw new Error("Receiver API disabled for offline sender mode");
    }
    const controller = new AbortController();
    receiverStatusRequests.add(controller);
    const timeout = window.setTimeout(() => controller.abort(), 1500);
    try {
      const response = await fetch(resolveReceiverApiUrl("/api/receive/status"), {
        cache: "no-store", signal: controller.signal,
      });
      if (!response.ok) throw new Error(`Receiver status unavailable (${response.status})`);
      lastReceiverStatus = await response.json();
      return lastReceiverStatus;
    } finally {
      window.clearTimeout(timeout);
      receiverStatusRequests.delete(controller);
    }
  }

  async function waitForFullscreenSettle(runId, phase = "preflight") {
    while (state.running && state.runId === runId && state.phase === phase) {
      if (performance.now() >= state.fullscreenSettleUntil) return true;
      await sleep(100);
    }
    return false;
  }

  async function waitForOfflineCalibration(runId) {
    if (!await waitForFullscreenSettle(runId) || !state.running || state.runId !== runId) {
      return { ok: false, reason: "stopped" };
    }
    const reuse = calibrationMemory.confirmed(config);
    const duration = reuse ? PREFLIGHT_OFFLINE_RECHECK_MS : PREFLIGHT_OFFLINE_INITIAL_MS;
    const deadline = performance.now() + duration;
    const firstCleanFrame = state.preflightFrames;
    state.offlineCalibrationConfirmed = false;
    state.offlineConfirmationReady = false;
    while (state.running && state.runId === runId && state.phase === "preflight") {
      if (performance.now() >= deadline && state.preflightFrames - firstCleanFrame >= 3) {
        state.offlineConfirmationReady = true;
        if (reuse || state.offlineCalibrationConfirmed) {
          if (!reuse) {
            // Enter can bring the fullscreen notice back, even long after
            // fullscreen entry. Keep the pattern up until the signal clears.
            if (!state.calibrateOnly && document.fullscreenElement) {
              statusLabel.textContent = "Starting transmission";
              if (!await waitForFullscreenSettle(runId)) return { ok: false, reason: "stopped" };
            }
            calibrationMemory.remember(config);
          }
          return { ok: true, transferBpc: config.bpc };
        }
        statusLabel.textContent = "Receiver ready? Press Enter";
      }
      await sleep(100);
    }
    return { ok: false, reason: "stopped" };
  }

  async function waitForReceiverPreflight(runId) {
    if (!await waitForFullscreenSettle(runId) || !state.running || state.runId !== runId) {
      return { ok: false, reason: "stopped" };
    }
    let deadline = performance.now() + (state.trial ? TRIAL_PREFLIGHT_TIMEOUT_MS : PREFLIGHT_TIMEOUT_MS);
    // A card that never opens must still end in a timeout.
    const openingGraceUntil = performance.now() + RECEIVER_OPENING_GRACE_MS;
    let candidateDeadline = performance.now() + PREFLIGHT_TRANSFER_CANDIDATE_TIMEOUT_MS;
    let candidateBpc = config.bpc;
    while (state.running && state.runId === runId && state.phase === "preflight") {
      try {
        const status = await getReceiverStatus();
        if (!state.running || state.runId !== runId) return { ok: false, reason: "stopped" };
        // Checked before "active": a calibrate-only receiver stops right after success.
        if (status.preflight_state === "ok" && state.preflightFrames >= 3) {
          const negotiated = Number(status.transfer_bpc);
          if ([1, 2, 3, 4, 5].includes(negotiated)) return { ok: true, transferBpc: negotiated };
        }
        // A receiver that finished this very transfer when it started (every
        // segment was already on disk) has ended: that is a success.
        if (status.active === false && status.state === "complete" && stopOnReceiverVerdict(status)) {
          return { ok: false, reason: "stopped" };
        }
        if (status.active === false) return { ok: false, reason: "receiver_inactive" };
        if (status.preflight_required !== true) {
          return { ok: false, reason: "calibration_disabled" };
        }
        if (status.state === "opening" && performance.now() < openingGraceUntil) {
          // The receiver is still opening its capture card (seconds with
          // DirectShow): it sees no frame yet, so nothing can have failed.
          const now = performance.now();
          candidateDeadline = now + PREFLIGHT_TRANSFER_CANDIDATE_TIMEOUT_MS;
          deadline = Math.max(deadline, now + (state.trial ? TRIAL_PREFLIGHT_TIMEOUT_MS : PREFLIGHT_TIMEOUT_MS));
        }
      } catch {
        // Continue the calibration pattern until the bounded deadline.
      }
      if (!state.running || state.runId !== runId) return { ok: false, reason: "stopped" };
      if (performance.now() >= deadline) return { ok: false, reason: "path_timeout" };
      // A trial measures one encoding: falling back would measure another one.
      if (depthPolicy.value !== "fixed" && !state.trial && performance.now() >= candidateDeadline && candidateBpc > PREFLIGHT_BITS_PER_CHANNEL) {
        candidateBpc -= 1;
        state.preflightRenderBpc = candidateBpc;
        candidateDeadline = performance.now() + PREFLIGHT_TRANSFER_CANDIDATE_TIMEOUT_MS;
        configWarningEl.textContent = `Checking a more robust encoding (${candidateBpc} bpc)...`;
      }
      await sleep(PREFLIGHT_POLL_INTERVAL_MS);
    }
    return { ok: false, reason: "stopped" };
  }

  function applyNegotiatedTransferBpc(transferBpc) {
    if (![1, 2, 3, 4, 5].includes(transferBpc) || transferBpc === config.bpc) {
      return;
    }
    config.bpc = transferBpc;
    bpcSelect.value = String(transferBpc);
    recalcDerived();
    rechunk();
    saveSettings();
  }

  function getFountainReceiverWaitMaxMs(targetFrames = state.fountainTargetFrames) {
    const fps = Math.max(1, getEffectiveFps());
    const baseMs = targetFrames > 0
      ? Math.ceil((targetFrames / fps) * 1000)
      : 5000;
    // A trial still running after a few times its ideal duration is a failed
    // candidate: do not wait for it like for a real file.
    if (state.trial) return Math.max(TRIAL_MIN_WAIT_MS, baseMs * 6);
    return Math.max(FOUNTAIN_RECEIVER_WAIT_MIN_MS, baseMs * 20);
  }

  async function waitForReceiverCompletion(runId) {
    const deadline = performance.now() + getFountainReceiverWaitMaxMs();
    while (state.running && state.runId === runId
        && (state.phase === "wait_complete" || state.phase === "preflight")) {
      try {
        const status = await getReceiverStatus();
        if (!state.running || state.runId !== runId) return false;
        if (status.active === false) return status.state === "complete" && status.sha256_ok === true;
      } catch {
        // Keep transmitting while the receiver finishes or reconnects.
      }
      if (performance.now() >= deadline) return false;
      await sleep(FOUNTAIN_RECEIVER_WAIT_POLL_MS);
    }
    return false;
  }

  async function maybeSwitchFountainToReceiverWait() {
    if (!state.running || !state.receiverDrivenFountainStop || state.phase === "wait_complete") {
      return;
    }
    state.phase = "wait_complete";
    statusLabel.textContent = "Awaiting receiver";
    statusLabel.style.color = "var(--yellow)";
    configWarningEl.className = "side-note";
    configWarningEl.style.display = "";
    configWarningEl.textContent =
      "Receiver still active after local fountain target. Continuing droplets...";
    updateDebugTitle();

    const runId = state.runId;
    const completed = await waitForReceiverCompletion(runId);
    if (!state.running || state.runId !== runId
        || (state.phase !== "wait_complete" && state.phase !== "preflight")) return;

    if (completed) {
      stopSending({
        statusText: "Completed",
        saveHistory: true,
      });
      return;
    }

    stopSending({
      saveHistory: false,
      statusText: "Reception not confirmed",
      warningText: (
        "The receiver did not confirm an intact file. Check its result before restarting reception."
      ),
    });
  }

  function sliceIntoChunks(bytes) {
    const ps = config.payloadSize;
    const K = Math.ceil(bytes.length / ps);
    const chunks = new Array(K);
    for (let i = 0; i < K; i++) {
      const chunk = new Uint8Array(ps);
      chunk.set(bytes.subarray(i * ps, Math.min((i + 1) * ps, bytes.length)));
      chunks[i] = chunk;
    }
    return { K, chunks };
  }

  function chooseIndices(seed, K) {
    const next = createPRNG(seed);
    const cdf = (
      state.rsdCdf && state.rsdCdf.length === K + 1
        ? state.rsdCdf
        : robustSolitonCdf(K)
    );
    let degree = Math.min(sampleDegree(cdf, next()/0x100000000), K);
    const indices = new Set();
    while (indices.size < degree) indices.add(next() % K);
    return Array.from(indices);
  }
  function buildDroplet(seed) {
    const ps = config.payloadSize;
    const idxs = chooseIndices(seed, state.K);
    const payload = new Uint8Array(ps);
    for (const idx of idxs) { const chunk = state.chunks[idx]; for (let i = 0; i < ps; i++) payload[i] ^= chunk[i]; }
    return payload;
  }

  // ── Sequential frame builders ──────────
  function buildSeqFrame(frameType, frameIndex, totalFrames, payload, bytesPerFrame = config.bytesPerFrame) {
    const frameBytes = new Uint8Array(bytesPerFrame);
    const view = new DataView(frameBytes.buffer);
    // Pre-CRC header (13 bytes)
    view.setUint16(0, SEQ_MAGIC, false);
    view.setUint8(2, frameType);
    view.setUint32(3, frameIndex, false);
    view.setUint32(7, totalFrames, false);
    view.setUint16(11, payload.length, false);
    // CRC32 over pre-CRC header + payload
    const crcInput = new Uint8Array(SEQ_HEADER_PRE_CRC + payload.length);
    crcInput.set(frameBytes.subarray(0, SEQ_HEADER_PRE_CRC));
    crcInput.set(payload, SEQ_HEADER_PRE_CRC);
    view.setUint32(13, crc32(crcInput), false);
    // Payload
    frameBytes.set(payload, SEQ_HEADER_LEN);
    return frameBytes;
  }

  function buildSeqStartPayload() {
    const nameBytes = textEncoder.encode(state.fileName || "payload.bin");
    const meta = new Uint8Array(4 + 32 + 2 + nameBytes.length);
    const mv = new DataView(meta.buffer);
    mv.setUint32(0, state.fileSize, false);
    meta.set(state.sha256Hash, 4);
    mv.setUint16(36, nameBytes.length, false);
    meta.set(nameBytes, 38);
    return meta;
  }

  function sliceSeqChunks(rawBytes) {
    const ps = config.payloadSize;
    const K = Math.ceil(rawBytes.length / ps);
    const chunks = new Array(K);
    for (let i = 0; i < K; i++) {
      chunks[i] = rawBytes.slice(i * ps, Math.min((i + 1) * ps, rawBytes.length));
    }
    return { K, chunks };
  }

  // ── Encoding ───────────────────────────
  // Two RGB444 pixels fit in three bytes. Expand nibbles directly into
  // canvas colours without a 6 MiB intermediate buffer at 1 px.
  const rgb444 = Uint32Array.from({ length: 4096 }, (_, rgb) =>
    0xff000000 | ((rgb & 15) * 17 << 16) | (((rgb >> 4) & 15) * 17 << 8) | ((rgb >> 8) * 17));

  // Eight 15-bit pixels span exactly fifteen bytes. The overlapping
  // reads stay inside each group, even on an unaligned typed-array view.
  const rgb555 = Uint32Array.from({ length: 32768 }, (_, rgb) =>
    0xff000000 | (BPC_LEVELS[5][rgb & 31] << 16) |
    (BPC_LEVELS[5][(rgb >> 5) & 31] << 8) | BPC_LEVELS[5][rgb >> 10]);

  const mixedPixels = Uint32Array.from({ length: 16384 }, (_, rgb) =>
    0xff000000 | (BPC_LEVELS[5][rgb & 31] << 16) |
    (BPC_LEVELS[4][(rgb >> 5) & 15] << 8) | BPC_LEVELS[5][rgb >> 9]);

  // Four RGB545 pixels fill seven bytes. The two reads overlap at byte 3.
  function pack545(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    for (let i = 0, dst = 0; i < bytes.length; i += 7, dst += 4) {
      const a = view.getUint32(i), b = view.getUint32(i + 3);
      buf[dst]     = mixedPixels[a >>> 18];
      buf[dst + 1] = mixedPixels[(a >>> 4) & 16383];
      buf[dst + 2] = mixedPixels[(b >>> 14) & 16383];
      buf[dst + 3] = mixedPixels[b & 16383];
    }
  }

  function pack555(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    for (let i = 0, dst = 0; i < bytes.length; i += 15, dst += 8) {
      const a = view.getUint32(i), b = view.getUint32(i + 4);
      const c = view.getUint32(i + 8), d = view.getUint32(i + 11);
      buf[dst]     = rgb555[a >>> 17];
      buf[dst + 1] = rgb555[(a >>> 2) & 32767];
      buf[dst + 2] = rgb555[((a & 3) << 13) | (b >>> 19)];
      buf[dst + 3] = rgb555[(b >>> 4) & 32767];
      buf[dst + 4] = rgb555[((b & 15) << 11) | (c >>> 21)];
      buf[dst + 5] = rgb555[(c >>> 6) & 32767];
      buf[dst + 6] = rgb555[(d >>> 15) & 32767];
      buf[dst + 7] = rgb555[d & 32767];
    }
  }

  function draw555(bytes) {
    if (surface555 === undefined) surface555 = create555Surface(config.width, config.height, rgb555);
    if (surface555) {
      try {
        const image = surface555.render(bytes);
        if (image) {
          ctx.putImageData(image, 0, 0);
          if (state.pacing) state.pacing.wasm555++;
          return;
        }
      } catch { surface555 = null; }
    }
    pack555(bytes);
    ctx.putImageData(imageData, 0, 0);
  }

  let gpuCanvas, renderDense;
  function showCpuCanvas() {
    if (gpuCanvas && gpuCanvas.style.display !== "none") gpuCanvas.style.display = "none";
  }

  function drawBytes(bytes, bpc) {
    if (bpc === 5 && config.blockSize === 1 && bytes.length * 4 === config.rows * config.cols * 7) {
      showCpuCanvas();
      pack545(bytes);
      ctx.putImageData(imageData, 0, 0);
      return;
    }
    if (gpuRender.checked && config.blockSize === 1 && (bpc === 4 || bpc === 5)) {
      try {
        if (!gpuCanvas) {
          gpuCanvas = document.createElement("canvas");
          gpuCanvas.style.cssText = "position:absolute;inset:0;display:none";
          canvas.after(gpuCanvas);
          renderDense = createDenseRenderer(gpuCanvas);
        }
        if (renderDense?.(bytes, bpc, config.width, config.height)) {
          if (gpuCanvas.style.display === "none") gpuCanvas.style.display = "block";
          return;
        }
      } catch { renderDense = null; }
    }
    showCpuCanvas();
    if (bpc === 5 && config.blockSize === 1 && bytes.length % 15 === 0) {
      draw555(bytes);
      return;
    }
    if (bpc !== 4 || config.cols % 2 !== 0) {
      bytesToValues(bytes, bpc);
      drawValues(state.vals, bpc);
      return;
    }
    const block = config.blockSize, width = config.width;
    if (block === 1) {
      // Three big-endian words contain eight consecutive RGB444 pixels.
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      let i = 0, dst = 0;
      for (; i + 12 <= bytes.length; i += 12, dst += 8) {
        const a = view.getUint32(i), b = view.getUint32(i + 4), c = view.getUint32(i + 8);
        buf[dst]     = rgb444[a >>> 20];
        buf[dst + 1] = rgb444[(a >>> 8) & 4095];
        buf[dst + 2] = rgb444[((a & 255) << 4) | (b >>> 28)];
        buf[dst + 3] = rgb444[(b >>> 16) & 4095];
        buf[dst + 4] = rgb444[(b >>> 4) & 4095];
        buf[dst + 5] = rgb444[((b & 15) << 8) | (c >>> 24)];
        buf[dst + 6] = rgb444[(c >>> 12) & 4095];
        buf[dst + 7] = rgb444[c & 4095];
      }
      for (; i + 3 <= bytes.length; i += 3, dst += 2) {
        buf[dst] = rgb444[view.getUint16(i) >>> 4];
        buf[dst + 1] = rgb444[view.getUint16(i + 1) & 4095];
      }
      ctx.putImageData(imageData, 0, 0);
      return;
    }
    let pos = 0;
    for (let row = 0; row < config.rows; row++) {
      const start = row * block * width;
      for (let dst = start; dst < start + width; dst += 2 * block) {
        const a = bytes[pos++], b = bytes[pos++], c = bytes[pos++];
        const left = rgb444[(a << 4) | (b >> 4)];
        const right = rgb444[((b & 15) << 8) | c];
        if (block === 2) {
          buf[dst] = buf[dst + 1] = left;
          buf[dst + 2] = buf[dst + 3] = right;
        } else {
          buf.fill(left, dst, dst + block);
          buf.fill(right, dst + block, Math.min(dst + 2 * block, start + width));
        }
      }
      for (let y = 1; y < block; y++) buf.copyWithin(start + y * width, start, start + width);
    }
    ctx.putImageData(imageData, 0, 0);
  }

  function bytesToValues(bytes, bpc = config.bpc) {
    let p = 0;
    if (bpc === 1) {
      for (let i = 0; i < bytes.length; i++) {
        const b = bytes[i];
        state.vals[p++]=(b>>7)&1; state.vals[p++]=(b>>6)&1; state.vals[p++]=(b>>5)&1; state.vals[p++]=(b>>4)&1;
        state.vals[p++]=(b>>3)&1; state.vals[p++]=(b>>2)&1; state.vals[p++]=(b>>1)&1; state.vals[p++]=b&1;
      }
    } else {
      // Extract bpc-bit groups from byte stream using a bit buffer.
      // Important: outer loop must NOT check byteIdx — after reading the
      // last byte there are still bits in the buffer to extract.
      let bitBuf = 0, bitsLeft = 0;
      const mask = (1 << bpc) - 1;
      const totalVals = config.rows * config.cols * 3;
      let byteIdx = 0;
      while (p < totalVals) {
        while (bitsLeft < bpc && byteIdx < bytes.length) {
          bitBuf = (bitBuf << 8) | bytes[byteIdx++];
          bitsLeft += 8;
        }
        if (bitsLeft >= bpc) {
          bitsLeft -= bpc;
          state.vals[p++] = (bitBuf >> bitsLeft) & mask;
        } else {
          break; // no more bits available
        }
      }
    }
  }
  function drawValues(vals, bpc = config.bpc) {
    showCpuCanvas();
    const W = config.width, BS = config.blockSize, R = config.rows, C = config.cols;
    const levels = BPC_LEVELS[bpc];
    let vi = 0;
    for (let r = 0; r < R; r++) { const line = r * BS * W;
      for (let c = 0; c < C; c++) {
        const rV = levels[vals[vi++]], gV = levels[vals[vi++]], bV = levels[vals[vi++]];
        const color = 0xFF000000|(bV<<16)|(gV<<8)|rV;
        const start = line + c * BS;
        buf.fill(color, start, start + BS);
      }
      for (let y = 1; y < BS; y++) {
        buf.copyWithin(line + y * W, line, line + W);
      }
    }
    ctx.putImageData(imageData, 0, 0);
  }

  // ── Render loop ────────────────────────
  let lastFrameTime = 0;

  function renderFountainFrame() {
    const seed = state.seed >>> 0;
    const payload = buildDroplet(seed);
    const expectedDroplets = (state.fountainTargetFrames > 0)
      ? state.fountainTargetFrames >>> 0
      : 0;
    const frameBytes = new Uint8Array(config.bytesPerFrame);
    const view = new DataView(frameBytes.buffer);
    view.setUint16(0, FOUNTAIN_MAGIC, false);
    view.setUint32(2, seed, false);
    view.setUint16(6, state.K, false);
    view.setUint32(8, expectedDroplets, false);
    frameBytes.set(payload, FOUNTAIN_HEADER_LEN);
    const crcData = new Uint8Array(FOUNTAIN_HEADER_PRE_CRC + payload.length);
    crcData.set(frameBytes.subarray(0, FOUNTAIN_HEADER_PRE_CRC));
    crcData.set(payload, FOUNTAIN_HEADER_PRE_CRC);
    view.setUint32(FOUNTAIN_HEADER_PRE_CRC, crc32(crcData), false);
    drawBytes(frameBytes, config.bpc);
    state.seed = (state.seed + 1) >>> 0; if (state.seed === 0) state.seed = 1;
  }

  function renderSeqFrame() {
    let frameBytes;
    const seqRedundancy = Math.max(1, config.sequentialRedundancy | 0);
    if (state.seqPhase === "start") {
      const meta = buildSeqStartPayload();
      frameBytes = buildSeqFrame(FRAME_TYPE_START, 0, state.K, meta);
      state.seqRepeat++;
      if (state.seqRepeat >= seqRedundancy) {
        state.seqPhase = "data"; state.seqDataIdx = 0; state.seqRepeat = 0;
      }
    } else if (state.seqPhase === "data") {
      const chunk = state.chunks[state.seqDataIdx];
      frameBytes = buildSeqFrame(FRAME_TYPE_DATA, state.seqDataIdx, state.K, chunk);
      state.seqRepeat++;
      if (state.seqRepeat >= seqRedundancy) {
        state.seqRepeat = 0; state.seqDataIdx++;
        if (state.seqDataIdx >= state.K) { state.seqPhase = "end"; }
      }
    } else {
      frameBytes = buildSeqFrame(FRAME_TYPE_END, state.K, state.K, new Uint8Array([0]));
      state.seqRepeat++;
      if (state.seqRepeat >= seqRedundancy) {
        // Loop: restart transmission
        state.seqPhase = "start"; state.seqRepeat = 0;
      }
    }
    drawBytes(frameBytes, config.bpc);
  }

  function renderPreflightFrame() {
    if (!state.preflightPayload) return;
    const preflightBpc = Math.max(
      PREFLIGHT_BITS_PER_CHANNEL,
      Math.min(5, state.preflightRenderBpc | 0),
    );
    const preflightBytesPerFrame = bytesPerFrameForBpc(preflightBpc);
    if (!state.preflightPayloads[preflightBpc]) {
      const size = Math.min(65535, preflightBytesPerFrame - SEQ_HEADER_LEN);
      const payload = new Uint8Array(size);
      payload.set(state.preflightPayload);
      applyPreflightVisualFiller(payload, state.preflightPayload.length);
      state.preflightPayloads[preflightBpc] = payload;
    }
    const payload = state.preflightPayloads[preflightBpc];
    const frameBytes = buildSeqFrame(
      FRAME_TYPE_START,
      state.preflightFrames,
      PREFLIGHT_TOTAL_FRAMES,
      payload,
      preflightBytesPerFrame,
    );
    applyPreflightVisualFiller(
      frameBytes,
      SEQ_HEADER_LEN + payload.length,
    );
    drawBytes(frameBytes, preflightBpc);
  }

  // ── Segmented (v3) sending ─────────────
  // Keep the original framing for standard grids and older receivers.
  function inlineEnabled(bpc = config.bpc, block = config.blockSize) {
    return bpc >= 4 || block <= 2;
  }

  function supportsRS(bpc, block) {
    return block <= 2 && bpc >= 4;
  }

  function segmentCodec(bpc = config.bpc, block = config.blockSize) {
    return supportsRS(bpc, block) ? codecSelect.value : "fountain";
  }

  function supports545(bpc, block) {
    return config.protocol === "fountain" && bpc === 5 && block === 1 && segmentCodec(bpc, block) !== "fountain";
  }

  function use545(bpc = config.bpc, block = config.blockSize) {
    return rgb545.checked && supports545(bpc, block);
  }

  // Preflight and unsegmented frames always keep the full negotiated bpc.
  function segmentFrameSize(bpc = config.bpc, mixed = use545(bpc)) {
    return mixed ? config.rows * config.cols * 7 / 4 : bytesPerFrameForBpc(bpc);
  }

  function canGroupRows() {
    return config.protocol === "fountain" && segmentCodec() !== "fountain"
      && !runtimeOptions.receiverApi && runtimeOptions.segmentSizeLimit === SEG_DEFAULT_SEGMENT_SIZE
      && config.width * config.height <= 1920 * 1080;
  }

  function sharedRows() {
    return canGroupRows() ? +rsRows.value : 0;
  }

  function plannedSize(stream) {
    const payload = segPayloadSize(stream.rootName);
    return planSegmentSize(payload, segmentLimit(payload), sharedRows(), stream.totalSize);
  }

  function segmentLimit(payload) {
    const limit = runtimeOptions.segmentSizeLimit;
    if (!alignSegments.checked || segmentCodec() === "fountain") return limit;
    const k = Math.floor((limit + SEG_WRAP_PREFIX_LEN) / payload);
    return k > 0 ? k * payload - SEG_WRAP_PREFIX_LEN : limit;
  }

  function segPayloadSize(name = state.transfer?.header.name || "") {
    return segmentFrameSize() - (inlineEnabled() ? inlinePrefixSize(name, segmentCodec()) : SEG_DATA_HEADER_LEN);
  }

  function isSegmentedLoaded() {
    return config.protocol === "fountain" && !!state.stream && !!state.transfer;
  }

  function hasPayload() {
    return state.chunks.length > 0 || isSegmentedLoaded();
  }

  function streamFileCount() {
    return state.stream ? state.stream.entries.filter((e) => e.kind === "file").length : 0;
  }

  function plural(n, word) {
    return `${n} ${word}${n === 1 ? "" : "s"}`;
  }

  function updateStartSegmentUi() {
    const loaded = isSegmentedLoaded();
    const show = loaded && !runtimeOptions.receiverApi;
    const repair = show && /^R/i.test(startSegmentInput.value.trim());
    startSegmentInput.classList.toggle("repair", repair);
    startSegmentInput.setCustomValidity(show && !offlineSelection(startSegmentInput.value, state.transfer)
      ? "Enter a segment number or a repair code for this transfer." : "");
    startBtn.textContent = repair ? "Repair transfer" : show && Number(startSegmentInput.value) > 1
      ? "Resume transmission" : "Start transmission";
    startAtRow.hidden = !show;
    if (!show) return;
    startSegmentInput.setAttribute("max", String(state.transfer.segmentCount));
    segmentTotal.textContent = "of " + state.transfer.segmentCount;
    let last = null;
    try { last = localStorage.getItem(LAST_SEGMENT_KEY + state.transfer.hex); } catch {}
    lastSentHint.hidden = !last;
    lastSentHint.textContent = last ? `Last sent: segment ${last}` : "";
  }

  function segmentTarget(K) {
    return Math.max(1, Math.ceil(K * config.fountainRedundancy));
  }

  function coversManifest(index) {
    return index * state.transfer.segmentSize < state.transfer.header.manifestSize;
  }

  // Cuts a wrapped segment into chunks for the current frame size; called again
  // if a renegotiated encoding changes the payload size during the segment.
  function chunkSegment(index, wrapped, pass) {
    const payloadSize = segPayloadSize();
    const { K, chunks } = segmentChunks(wrapped, payloadSize);
    const inline = inlineEnabled() ? inlineSegmentFrame(segmentFrameSize(), state.transfer.header, index, K, undefined, segmentCodec()) : null;
    const frame = inline ? inline.frame : new Uint8Array(segmentFrameSize());
    const repair = !!inline && !state.segLinked && state.segQueue.length > 1;
    const { target, seed } = offlinePassPlan(K, segmentTarget(K), pass, repair, segmentCodec() !== "fountain", coversManifest(index));
    // The wrap length and SHA-256 exclude the unused tail. Fill it
    // even on the last, often nearly empty, systematic frame.
    if (inline) fillSegmentPadding(chunks[K - 1], wrapped.length - (K - 1) * payloadSize);
    return {
      inline, frame, payload: inline ? inline.payload : frame.subarray(SEG_DATA_HEADER_LEN),
      index, K, chunks, payloadSize, wrappedLength: wrapped.length,
      sent: 0, target, pos: 0, pass, seed,
    };
  }

  // Offline passes over a segment: 0 the first time, then 1, 2... Linked runs
  // never come back to a segment, so they always start at pass 0.
  function startSegmentPass(index) {
    if (state.segLinked) return 0;
    const pass = state.segPasses.get(index) || 0;
    state.segPasses.set(index, pass + 1);
    return pass;
  }

  function segmentHeaderFrame() {
    const t = state.transfer;
    if (!t.headerFrame || t.headerFrame.length !== segmentFrameSize()) {
      t.headerFrame = buildSegmentedHeaderFrame(segmentFrameSize(), t.header);
      // The standalone v3 header CRC ends after the name. Unused pixels
      // (including the manual resume lead) need not be black.
      fillSegmentPadding(t.headerFrame, SEG_HEADER_FRAME_PRE_CRC + segmentsUtf8.encode(t.header.name).length + 4);
    }
    return t.headerFrame;
  }

  function showSegmentStatus(text) {
    headerSegment.textContent = text;
    hudSegment.textContent = text;
  }

  // Frames left in this pass: the rest of the current segment, then full segments.
  function segmentedRemainingFrames() {
    const perSegment = (target) => inlineEnabled() ? target
      : target + Math.ceil(target / (SEG_HEADER_INTERVAL_FRAMES - 1));
    const fullK = Math.ceil((state.transfer.segmentSize + SEG_WRAP_PREFIX_LEN) / segPayloadSize());
    const active = state.group || (state.seg ? [state.seg] : []);
    const current = active.reduce((n, seg) => n + perSegment(Math.max(0, seg.target - seg.sent)), 0);
    const after = Math.max(0, state.segQueue.length - state.segPos - active.length);
    const plan = offlinePassPlan(fullK, segmentTarget(fullK), state.seg?.pass || 0,
      inlineEnabled() && !state.segLinked && state.segQueue.length > 1, segmentCodec() !== "fountain");
    return state.manifestRows.length + current + after * perSegment(plan.target);
  }

  function updateSegmentHud() {
    if (!state.segmented || !state.seg) return; // "Reading segment N…" stays up
    showSegmentStatus(`Segment ${state.seg.index + 1} / ${state.transfer.segmentCount}`);
    headerK.textContent = state.seg.K;
    hudK.textContent = state.seg.K;
    const eta = fmtDuration(segmentedRemainingFrames() / Math.max(1, getEffectiveFps()));
    headerEta.textContent = eta;
    hudEta.textContent = eta;
  }

  function frameWorkersFor(count, block, fps) {
    if (count < 2 || block > 2) return [];
    const parallel = count > 2 && block === 1 && fps > 30
      && navigator.hardwareConcurrency >= 4 && (navigator.deviceMemory || 4) >= 4;
    const workers = [];
    for (let i = 0; i < (parallel ? 2 : 1); i++) {
      const worker = createFrameWorker(senderSource);
      if (worker) workers.push(worker);
    }
    return workers;
  }

  function prepareBatch(worker, stream, header, index, frameSize, target, seed, { magic, codec, digest }) {
    const maxMiB = magic === undefined && sharedRows() ? 448 : 64;
    if (!worker?.active || target * frameSize > maxMiB * 1024 * 1024) return null;
    const start = index * header.segmentSize;
    const end = Math.min(start + header.segmentSize, stream.totalSize);
    const blob = streamRangeBlob(stream, start, end);
    const buffers = [];
    // Transfer ownership only after drawBytes has consumed the preceding frame.
    if (magic === undefined && codec !== "fountain") {
      while (state.spareBuffers.length && buffers.length < target) {
        const buffer = state.spareBuffers.pop();
        if (buffer.byteLength === frameSize) buffers.push(buffer);
      }
      state.pacing.reused += buffers.length;
    }
    return worker.prepare({ blob, header, index, frameSize, target, seed, magic, codec, digest, buffers });
  }

  // Same immutable file selection and segment boundaries for one offline run.
  // Cache only the 32-byte wrap digest from a full pass until its short repair.
  // Cap the entry count even for very large folders. A miss just hashes again.
  const MAX_REPAIR_HASHES = 16384;

  // Linked runs can renegotiate their grid mid-segment. Single-segment
  // loops reuse their chunks. Only a fixed, dense offline pass is batched.
  async function readForPass(index, runId, frameWorker) {
    const { transfer, stream } = state;
    const pass = startSegmentPass(index);
    const codec = segmentCodec();
    const cache = !state.segLinked && codec !== "fountain" && state.segQueue.length > 1
      ? state.repairHashes : null;
    const digest = pass % 2 ? cache?.get(index) : undefined;
    cache?.delete(index);
    const remember = hash => {
      if (cache && pass % 2 === 0 && cache.size < MAX_REPAIR_HASHES) cache.set(index, hash);
    };
    if (frameWorker?.active) {
      const start = index * transfer.segmentSize;
      const end = Math.min(start + transfer.segmentSize, stream.totalSize);
      const payloadSize = segPayloadSize(), frameSize = segmentFrameSize();
      const K = Math.ceil((end - start + SEG_WRAP_PREFIX_LEN) / payloadSize);
      const { target, seed } = offlinePassPlan(K, segmentTarget(K), pass, true, codec !== "fountain", coversManifest(index));
      const batch = await prepareBatch(frameWorker, stream, transfer.header, index, frameSize, target, seed, { codec, digest });
      if (state.runId !== runId) return null;
      if (batch && payloadSize === segPayloadSize()) {
        remember(batch.digest);
        return { frames: batch.frames, inline: true, index, K, payloadSize, target, seed, pass, sent: 0, pos: 0 };
      }
    }
    const part = await readWrappedSegment(stream, transfer, index, digest);
    if (state.runId !== runId) return null;
    remember(part.digest);
    return chunkSegment(index, part.wrapped, pass);
  }

  // A worker accepts one job at a time. Keep batches in wire order and
  // serialize each lane's reads, even when workers finish out of order.
  async function prepareGroup(pos, runId) {
    const indices = state.segQueue.slice(pos, pos + state.depth);
    const group = new Array(indices.length);
    const workers = state.frameWorkers.length ? state.frameWorkers : [null];
    await Promise.all(workers.map(async (worker, lane) => {
      for (let i = lane; i < indices.length; i += workers.length) {
        if (!state.running || runId !== state.runId) return;
        group[i] = await readForPass(indices[i], runId, worker);
      }
    }));
    return group;
  }

  function activateGroup(runId) {
    const read = state.pendingGroups.shift()?.batch || prepareGroup(state.segPos, runId);
    state.seg = state.group = null;
    read.then(group => {
      if (!state.running || runId !== state.runId) return;
      state.group = group;
      state.seg = group[0];
      updateSegmentHud();
      // Two lightweight pairs can wait in FIFO order on larger machines.
      // Chain reads so a worker never has two jobs and a short tail wraps once.
      const count = state.segQueue.length;
      const pairs = !sharedRows() && state.depth === 2 && state.frameWorkers.length === 2
        && navigator.deviceMemory >= 8 && navigator.hardwareConcurrency >= 6;
      const limit = Math.min(pairs ? 2 : 1, Math.ceil(count / state.depth) - 1);
      while (state.pendingGroups.length < limit) {
        const previous = state.pendingGroups.at(-1);
        const pos = previous ? previous.nextPos : (state.segPos + group.length) % count;
        const batch = previous ? previous.batch.then(() => prepareGroup(pos, runId)) : prepareGroup(pos, runId);
        const nextPos = Math.min(pos + state.depth, count) % count;
        batch.catch(() => {}); // reported when activated
        state.pendingGroups.push({ batch, nextPos });
      }
    }).catch(error => {
      if (state.running && state.runId === runId) {
        stopSending({ saveHistory: false, statusText: "Read failed", warningText: error.message });
      }
    });
  }

  // A fixed FIFO preserves wire order even if the second worker wins.
  // Never queue a second copy of the active segment or wrap a linked run.
  function activateSegment(runId) {
    if (state.depth > 1) return activateGroup(runId);
    const index = state.segQueue[state.segPos];
    const read = state.ahead.shift() || readForPass(index, runId, state.frameWorkers[0]);
    state.seg = null;
    showSegmentStatus(`Reading segment ${index + 1}…`);
    read.then(seg => {
      if (!state.running || state.runId !== runId) return;
      state.seg = seg;
      updateSegmentHud();
      const count = state.segQueue.length;
      const limit = Math.min(count - 1, sharedRows() ? 1 : state.frameWorkers.length || 1);
      while (state.ahead.length < limit) {
        const pos = state.segPos + state.ahead.length + 1;
        if (state.segLinked && pos >= count) break;
        const worker = state.frameWorkers.shift();
        if (worker?.active) state.frameWorkers.push(worker);
        const promise = readForPass(state.segQueue[pos % count], runId, worker);
        promise.catch(() => {}); // a failure surfaces when the segment is activated
        state.ahead.push(promise);
      }
    }).catch((error) => {
      if (!state.running || state.runId !== runId) return;
      stopSending({ saveHistory: false, statusText: "Read failed",
        warningText: `Cannot read segment ${index + 1}: ${error.message || error}` });
    });
  }

  function advanceSegment() {
    state.segPos += 1;
    if (state.segPos >= state.segQueue.length) state.segPos = 0;
    if (state.seg && state.seg.index === state.segQueue[state.segPos]) {
      // A single-segment queue: send the segment again without reading it again.
      state.seg.sent = 0;
      state.seg.pos = 0;
      state.seg.pass = startSegmentPass(state.seg.index);
      state.seg.seed = segmentFirstSeed(state.seg.pass, state.seg.target);
      updateSegmentHud();
      return;
    }
    activateSegment(state.runId);
  }

  function onSegmentTargetReached(seg) {
    if (state.trial) {
      // Exactly one pass. No HTTP retries, extra seeds or resume hints.
      if (state.segPos + 1 < state.segQueue.length) advanceSegment();
      else {
        state.seg = null;
        state.phase = "wait_complete";
        void finishSegmentTrial(state.runId, state.transfer.hex);
      }
      return;
    }
    try { localStorage.setItem(LAST_SEGMENT_KEY + state.transfer.hex, String(seg.index + 1)); } catch {}
    if (state.segLinked) void confirmSegment(state.runId, state.segPos, seg);
    else advanceSegment();
  }

  // Linked: the receiver's final word on this transfer (finished, already received,
  // or an error it will not retry). Stops the run and returns true when there is one.
  function stopOnReceiverVerdict(status) {
    if (!state.segmented || !state.transfer || status.transfer_id !== state.transfer.hex) return false;
    if (status.state === "complete") {
      stopSending({ statusText: "Completed", saveHistory: true });
      return true;
    }
    if (status.state === "already_received") {
      stopSending({ saveHistory: false, statusText: "Already received",
        warningText: `${status.message || "The receiver already has this transfer."} `
          + "To receive it again, use \"Receive again\" on it in the receiver's History, then start again." });
      return true;
    }
    if (status.state === "error" && status.retrying !== true) {
      stopSending({ saveHistory: false, statusText: "Receiver error",
        warningText: status.message || "The receiver stopped this transfer with an error." });
      return true;
    }
    return false;
  }

  // Linked: droplets of this segment keep going until the receiver has decoded it.
  async function confirmSegment(runId, pos, seg) {
    const hex = state.transfer.hex;
    const last = pos >= state.segQueue.length - 1;
    const deadline = performance.now() + getFountainReceiverWaitMaxMs(seg.target);
    const current = () => state.running && state.runId === runId && state.segPos === pos;
    while (current()) {
      try {
        const status = await getReceiverStatus();
        if (!current()) return;
        const ours = status.transfer_id === hex;
        if (stopOnReceiverVerdict(status)) return;
        if (status.active === false) break;
        if (!last && ours && Array.isArray(status.decoded_indices)
            && status.decoded_indices.includes(seg.index)) {
          advanceSegment();
          return;
        }
      } catch {
        // Keep transmitting while the receiver finishes or reconnects.
      }
      if (performance.now() >= deadline) break;
      await sleep(FOUNTAIN_RECEIVER_WAIT_POLL_MS);
    }
    if (!current()) return;
    stopSending({ saveHistory: false, statusText: "Reception not confirmed",
      warningText: `The receiver did not confirm segment ${seg.index + 1}. Start again: segments it already has are skipped.` });
  }

  // Linked, nothing missing: the receiver has every segment but has not finished
  // the transfer (it stopped before finalizing). Header frames make it finish.
  async function awaitReceiverFinalize(runId) {
    const deadline = performance.now() + SEG_FINALIZE_WAIT_MAX_MS;
    const current = () => state.running && state.runId === runId;
    while (current()) {
      try {
        const status = await getReceiverStatus();
        if (!current()) return;
        if (stopOnReceiverVerdict(status)) return;
      } catch {
        // Keep sending headers while the receiver finishes or reconnects.
      }
      if (performance.now() >= deadline) break;
      await sleep(FOUNTAIN_RECEIVER_WAIT_POLL_MS);
    }
    if (!current()) return;
    stopSending({ saveHistory: false, statusText: "Receiver did not finish",
      warningText: "The receiver has every segment of this transfer but did not finish it. "
        + "Check the receiver (disk, errors), then start again." });
  }

  // Repeat the transfer header after fullscreen settles. A browser overlay can
  // obscure these frames without costing a single droplet of the chosen segment.
  const RESUME_LEAD_FRAMES = 12;

  function recycleFrame(bytes) {
    if ((state.spareBuffers.length + 1) * bytes.byteLength <= 64 * 1024 * 1024) {
      state.spareBuffers.push(bytes.buffer);
    }
  }

  // Inline droplets also carry the transfer header. Legacy grids keep
  // periodic headers. Hold the previous frame while reading ahead.
  function renderSegmentedFrame() {
    const leading = !state.segLinked && (state.segQueue[0] > 0 || state.segQueue.length < state.transfer.segmentCount) && state.frame < RESUME_LEAD_FRAMES;
    if (leading || state.segHeaderOnly) {
      drawBytes(segmentHeaderFrame(), config.bpc);
      return true;
    }
    let seg = state.seg;
    // Space out the last two manifest equations. Use an otherwise idle
    // refresh if reads stall and drain them before the first repair pass.
    const extra = state.manifestRows[0];
    if (extra && (!seg || seg.pass > 0 || state.frame >= extra.due)) {
      state.manifestRows.shift();
      drawBytes(extra.bytes, config.bpc);
      recycleFrame(extra.bytes);
      state.pacing.delayedManifest++;
      return true;
    }
    if (!seg) return false;
    if (!seg.frames && seg.payloadSize !== segPayloadSize()) {
      seg = state.seg = chunkSegment(seg.index, new Uint8Array(seg.chunks[0].buffer, 0, seg.wrappedLength), seg.pass);
    }
    const t = state.transfer;
    let frameBytes;
    let droplet = false;
    if (!seg.inline && seg.pos % SEG_HEADER_INTERVAL_FRAMES === 0) {
      frameBytes = segmentHeaderFrame();
    } else {
      droplet = true;
      if (seg.frames) {
        frameBytes = seg.frames[seg.sent];
        seg.frames[seg.sent] = null;
      } else {
        const seed = segmentCodec() === "fountain" ? segmentWireSeed(seg.K, seg.seed) : seg.seed;
        frameBytes = seg.inline ? seg.inline.render(seg.chunks, seed) : buildSegmentedDataFrame(segmentFrameSize(), {
          transferId: t.id, segmentIndex: seg.index, segmentCount: t.segmentCount,
          segmentSize: t.segmentSize, seed, K: seg.K,
        }, buildSegmentedDroplet(seg.chunks, seed, seg.payload), seg.frame);
      }
      seg.seed = ((seg.seed + 1) >>> 0) || 1;
      seg.sent += 1;
    }
    seg.pos += 1;
    drawBytes(frameBytes, config.bpc);
    if (seg.frames && segmentCodec() !== "fountain") {
      recycleFrame(frameBytes);
      if (seg.index === 0 && seg.pass === 0 && state.segQueue.length > 1
          && coversManifest(0) && seg.sent === seg.target - 2 && !state.manifestRows.length) {
        // Only worker batches own independent buffers. The synchronous
        // fallback sends all three extra rows immediately, with identical seeds.
        for (const [i, bytes] of seg.frames.splice(seg.sent).entries()) {
          const delay = Math.ceil(getEffectiveFps() * (i ? 0.75 : 0.25));
          state.manifestRows.push({ bytes, due: state.frame + delay });
        }
        seg.target = seg.sent;
      }
    }
    if (state.group) {
      const next = nextLane(state.group, state.group.indexOf(seg));
      if (next >= 0) {
        state.seg = state.group[next];
      } else {
        const end = state.segPos + state.group.length;
        try { localStorage.setItem(LAST_SEGMENT_KEY + t.hex, String(state.segQueue[end - 1] + 1)); } catch {}
        state.segPos = end % state.segQueue.length;
        activateGroup(state.runId);
      }
    } else if (droplet && seg.sent === seg.target) onSegmentTargetReached(seg);
    return true;
  }

  // Missing ranges for the transfer, or null when the receiver does not know it.
  async function getReceiverMissingSegments(hex) {
    const controller = new AbortController();
    receiverStatusRequests.add(controller);
    const timeout = window.setTimeout(() => controller.abort(), 3000);
    try {
      const response = await fetch(resolveReceiverApiUrl(`/api/receive/transfers/${hex}`), {
        cache: "no-store", signal: controller.signal,
      });
      if (response.status === 404) return null;
      if (!response.ok) throw new Error(`Receiver transfer lookup failed (${response.status})`);
      const body = await response.json();
      return Array.isArray(body.missing_segments) ? body.missing_segments : null;
    } finally {
      window.clearTimeout(timeout);
      receiverStatusRequests.delete(controller);
    }
  }

  async function planSegmentQueue(linked) {
    const t = state.transfer;
    if (!linked) {
      const selection = offlineSelection(startSegmentInput.value, t);
      if (!selection) throw new Error("Check the segment number or repair code.");
      return selection.indices || offlineSegmentQueue(t.segmentCount, selection.start);
    }
    const manifest = manifestSegmentIndices(state.stream.manifestSize, t.segmentSize);
    let missing = null;
    try {
      missing = await getReceiverMissingSegments(t.hex);
    } catch {
      missing = null; // Unknown: send everything, the receiver drops what it has.
    }
    return linkedSegmentQueue(t.segmentCount, manifest, missing);
  }

  function renderFrame() {
    if (state.phase === "idle") return;
    if (state.phase === "preflight") {
      renderPreflightFrame();
      state.preflightFrames += 1;
      state.lastRenderAt = performance.now();
      if (state.preflightFrames % 20 === 0) {
        hudFrames.textContent = state.preflightFrames;
        headerFrames.textContent = state.preflightFrames;
        const elapsed = (performance.now() - state.startTime) / 1000;
        const m = Math.floor(elapsed / 60), s = Math.floor(elapsed % 60);
        const t = `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
        hudTime.textContent = t;
        headerTime.textContent = t;
        updateDebugTitle();
      }
      return;
    }
    if (state.segmented) {
      const gap = performance.now() - state.lastRenderAt;
      if (state.frame && gap > 1500 / getEffectiveFps()) state.pacing.late++;
      state.pacing.maxGapMs = Math.max(state.pacing.maxGapMs, gap);
      if (!renderSegmentedFrame()) {
        state.pacing.held++;
        state.lastRenderAt = performance.now(); // holding the last frame is not a stall
        return;
      }
    } else if (config.protocol === "fountain") renderFountainFrame();
    else renderSeqFrame();
    state.frame += 1;
    state.lastRenderAt = performance.now();
    if (
      !state.segmented
      && config.protocol === "fountain"
      && config.fountainAutoStop
      && state.fountainTargetFrames > 0
      && state.frame >= state.fountainTargetFrames
    ) {
      if (state.receiverDrivenFountainStop) {
        void maybeSwitchFountainToReceiverWait();
        return;
      }
      stopSending();
      return;
    }
    if (state.frame % 20 === 0) {
      hudFrames.textContent = state.frame;
      headerFrames.textContent = state.frame;
      const elapsed = (performance.now() - state.startTime) / 1000;
      const m = Math.floor(elapsed / 60), s = Math.floor(elapsed % 60);
      const t = `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
      hudTime.textContent = t;
      headerTime.textContent = t;
      updateSegmentHud();
      updateDebugTitle();
    }
  }
  function renderLoop(timestamp) {
    if (!state.running) return;
    try {
      const eFps = getEffectiveFps(), mHz = config.detectedHz || 60;
      if (eFps >= mHz) renderFrame();
      else {
        const next = nextFrameTime(lastFrameTime, timestamp, eFps);
        if (next !== lastFrameTime) {
          renderFrame();
          lastFrameTime = next;
        }
      }
    } catch (err) {
      console.error("Sender render loop failed", err);
      configWarningEl.className = "side-note warn";
      configWarningEl.style.display = "";
      configWarningEl.textContent = "Render stall detected. Recovering loop...";
    } finally {
      if (state.running) state.raf = requestAnimationFrame(renderLoop);
    }
  }

  function checkViewportGeometry() {
    const scale = window.devicePixelRatio || 1;
    const vw = Math.round((canvasWrap.clientWidth || window.innerWidth) * scale);
    const vh = Math.round((canvasWrap.clientHeight || window.innerHeight) * scale);
    if (vw === config.width && vh === config.height) {
      if (!state.running) {
        configWarningEl.style.display = "none";
      }
      return;
    }
    configWarningEl.className = "side-note warn";
    configWarningEl.style.display = "";
    configWarningEl.textContent =
      `Viewport mismatch: ${vw}x${vh} (expected ${config.width}x${config.height}). ` +
      "Receiver auto-align may be required.";
  }

  // ── Start / Stop ───────────────────────
  function hasFullscreenViewport() {
    if (document.fullscreenElement) return true;
    // F11 is browser fullscreen, so document.fullscreenElement stays null.
    // A second DOM request would bring back the file:// exit notification.
    const { width, height, availWidth, availHeight } = window.screen;
    const browserFullscreen = window.matchMedia("(display-mode: fullscreen)").matches;
    return width > 0 && height > 0 && (browserFullscreen || (availWidth === width && availHeight === height))
      && Math.abs(window.innerWidth - width) <= 2
      && Math.abs(window.innerHeight - height) <= 2;
  }

  // options.calibrateOnly: show the calibration pattern without a file and
  // stop once the receiver has validated it (Calibrate button).
  async function startSending(options = {}) {
    const calibrateOnly = options.calibrateOnly === true;
    if ((!calibrateOnly && !hasPayload()) || !validateConfig() || state.running) {
      return { started: false };
    }
    if (!calibrateOnly && !options.trial) updateStartSegmentUi();
    if (!calibrateOnly && !options.trial && !startAtRow.hidden && !startSegmentInput.reportValidity()) {
      return { started: false };
    }
    state.running = true; state.seed = 1; state.frame = 0;
    state.calibrateOnly = calibrateOnly;
    state.trial = options.trial === true;
    state.segmented = !calibrateOnly && isSegmentedLoaded();
    // A saved PC profile alone must never enable network feedback for file resume.
    state.segLinked = state.trial || (state.segmented ? runtimeOptions.receiverApi : isReceiverApiEnabled());
    state.segQueue = []; state.segPos = 0; state.seg = null; state.ahead = [];
    state.depth = 1;
    state.group = null;
    state.pendingGroups = [];
    state.manifestRows = [];
    state.spareBuffers = [];
    state.segPasses = new Map();
    state.pacing = { wasm555: 0, held: 0, reused: 0, late: 0, maxGapMs: 0, delayedManifest: 0 };
    state.repairHashes.clear();
    state.segHeaderOnly = false;
    segmentRow.hidden = !state.segmented;
    etaRow.hidden = !state.segmented;
    showSegmentStatus("--");
    headerEta.textContent = "--"; hudEta.textContent = "--";
    const runDone = new Promise((resolve) => { state.runDone = resolve; });
    const runId = ++state.runId;
    state.fullscreenSettleUntil = 0;
    recalibrateBtn.disabled = true;
    state.seqPhase = "start"; state.seqDataIdx = 0; state.seqRepeat = 0;
      state.phase = "idle";
      state.preflightFrames = 0;
      state.preflightPayload = null;
      state.preflightPhase = "path";
      state.preflightRenderBpc = PREFLIGHT_BITS_PER_CHANNEL;
      state.preflightRequestedBpc = config.bpc;
      state.preflightNegotiatedBpc = config.bpc;
      state.receiverDrivenFountainStop = false;
    startBtn.disabled = true;
    setSettingsEnabled(false);
    statusLabel.textContent = "Starting";
    statusLabel.classList.remove("dim");
    statusLabel.style.color = "var(--yellow)";
    // Never hold a frame from the preceding transfer during fullscreen entry.
    showCpuCanvas();
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    canvasWrap.classList.add("active");
    hud.classList.add("active");
    updateDebugTitle();
    const begin = async () => {
      if (!state.running || state.runId !== runId) return;
      checkViewportGeometry();
      state.startTime = performance.now();
      state.lastRenderAt = state.startTime;
      lastFrameTime = 0;
      const receiverConnected = state.segLinked;
      let direct = false;
      let directBpc = config.bpc;
      if (receiverConnected) {
        try {
          let initialStatus = await getReceiverStatus();
          if (!state.running || state.runId !== runId) return;
          if (runtimeOptions.senderPc
              && (state.trial || calibrateOnly || !receiverReadyForNewTransfer(initialStatus))) {
            statusLabel.textContent = "Arming receiver";
            initialStatus = await armReceiver(runId, { trial: state.trial, calibrateOnly });
            if (!state.running || state.runId !== runId) return;
          }
          direct = runtimeOptions.senderPc !== null && !calibrateOnly && receiverDirectReady(initialStatus);
          if (!initialStatus.active || initialStatus.preflight_required !== true
              || (initialStatus.preflight_state === "ok" && !direct)) {
            if (runtimeOptions.senderPc) {
              stopSending({ saveHistory: false, statusText: "Receiver not ready",
                warningText: "The receiver did not start for this PC. Check that it runs and that its capture card is connected." });
              return;
            }
            stopSending({ saveHistory: false, statusText: "Start reception first",
              warningText: "Start or restart reception before sending this file, so calibration belongs to a fresh transfer." });
            return;
          }
        } catch (error) {
          if (state.running && state.runId === runId) {
            stopSending({ saveHistory: false, statusText: "Receiver unavailable",
              warningText: runtimeOptions.senderPc && error && error.message
                ? `The receiver did not start: ${error.message}`
                : "The receiver did not respond. Check its address and start reception before retrying." });
          }
          return;
        }
      }
      state.preflightPayload = await getPreflightPayload();
      if (!state.running || state.runId !== runId) return;
      state.preflightPayloads = {};
      // Keep direct sends idle until the payload is ready. Otherwise the
      // render watchdog could start a pattern during the fullscreen delay.
      if (!direct) state.phase = "preflight";
      state.preflightFrames = 0;
      state.preflightPhase = "transfer";
      state.preflightRenderBpc = config.bpc;
      state.preflightRequestedBpc = config.bpc;
      if (direct) directBpc = Number(lastReceiverStatus.transfer_bpc) || config.bpc;
      statusLabel.textContent = direct ? "Starting" : receiverConnected ? "Calibrating" : "Calibration pattern";
      configWarningEl.className = "side-note";
      configWarningEl.style.display = "";
      configWarningEl.textContent = receiverConnected
        ? "Checking the signal and saved calibration on the receiver..."
        : calibrateOnly
        ? "Calibrating. When the receiver shows Calibrated, press Enter here."
        : "When the receiver confirms calibration, press Enter to send. No receiver confirmation is available over HDMI alone.";
      // Direct sends skip the pattern, but the fullscreen notice can still
      // cover the first data frames, including a manually resumed segment.
      if (direct) {
        if (!await waitForFullscreenSettle(runId, "idle")) return;
      } else {
        renderLoop(0);
      }
      const preflight = direct
        ? { ok: true, transferBpc: directBpc }
        : receiverConnected
        ? await waitForReceiverPreflight(runId)
        : await waitForOfflineCalibration(runId);
      if (!state.running || state.runId !== runId) return;
      if (preflight.ok && depthPolicy.value === "fixed" && preflight.transferBpc !== config.bpc) {
        stopSending({ saveHistory: false, statusText: "Calibration failed",
          warningText: "The receiver could not confirm the selected color depth." });
        return;
      }
      if (!preflight.ok) {
        stopSending({ saveHistory: false, statusText: "Calibration failed",
          warningText: "Start the receiver with calibration enabled, check the HDMI display, then retry." });
        return;
      }
      state.preflightNegotiatedBpc = preflight.transferBpc;
      applyNegotiatedTransferBpc(preflight.transferBpc);
      if (calibrateOnly) {
        calibrationMemory.remember(config);
        stopSending({ saveHistory: false, statusText: `Calibrated (${config.bpc} bpc)` });
        return;
      }
      if (!direct) await sleep(PREFLIGHT_SETTLE_MS);
      if (!state.running || state.runId !== runId) return;
      if (state.segmented) {
        // Linked: ask the receiver what it already has, after calibration so the
        // negotiated encoding is the one in use.
        const queue = state.trial ? offlineSegmentQueue(state.transfer.segmentCount, 1)
          : await planSegmentQueue(receiverConnected);
        if (!state.running || state.runId !== runId) return;
        // An empty linked queue: the receiver knows the transfer and has every
        // segment, but has not finished it yet. Send header frames until it does.
        state.segHeaderOnly = queue.length === 0;
        state.segQueue = queue;
        state.segPos = 0;
        if (!state.segLinked) {
          state.frameWorkers = frameWorkersFor(queue.length, config.blockSize, getEffectiveFps());
          if (inlineEnabled() && segmentCodec() !== "fountain" && queue.length > 1) {
            state.depth = Math.min(+interleave.value || 1, queue.length);
          }
        }
      }
      state.receiverDrivenFountainStop = !state.segmented && receiverConnected
        && config.protocol === "fountain" && config.fountainAutoStop;
      configWarningEl.style.display = "none";
      state.phase = "transmitting";
      state.frame = 0;
      state.startTime = performance.now();
      state.lastRenderAt = state.startTime;
      headerFrames.textContent = "0";
      hudFrames.textContent = "0";
      statusLabel.textContent = "Transmitting";
      statusLabel.style.color = "var(--green)";
      if (configWarningEl.textContent === "Validating HDMI path on receiver...") {
        configWarningEl.style.display = "none";
        configWarningEl.textContent = "";
      }
      if (state.segHeaderOnly) {
        showSegmentStatus("Finishing on the receiver");
        void awaitReceiverFinalize(runId);
      } else if (state.segmented) activateSegment(runId);
      if (!state.raf) renderLoop(0);
      if (receiverConnected && !state.trial) watchReceiverCalibration(runId);
    };
    const enterFullscreen = !hasFullscreenViewport()
      && typeof document.documentElement.requestFullscreen === "function";
    const fsReq = enterFullscreen
      ? document.documentElement.requestFullscreen()
      : Promise.resolve();
    Promise.resolve(fsReq).then(() => {
      if (!state.running || state.runId !== runId) return;
      if (enterFullscreen && document.fullscreenElement) {
        state.fullscreenSettleUntil = performance.now() + PREFLIGHT_FULLSCREEN_SETTLE_MS;
      }
    }).catch(() => {}).finally(() => {
      if (state.running && state.runId === runId) setTimeout(begin, 120);
    });
    return runDone;
  }

  // A receiver on a saved calibration is ready without any pattern.
  function receiverDirectReady(status) {
    return status.direct_ready === true && status.preflight_state === "ok"
      && !(Number(status.percent) > 0);
  }

  async function watchReceiverCalibration(runId) {
    while (state.running && state.runId === runId) {
      await sleep(1000);
      if (!state.running || state.runId !== runId) return;
      if (state.phase !== "transmitting" && state.phase !== "wait_complete") continue;
      let status;
      try { status = await getReceiverStatus(); } catch { continue; }
      if (!state.running || state.runId !== runId) return;
      if (stopOnReceiverVerdict(status)) return;
      if (status.active !== true || status.preflight_state !== "waiting") continue;
      const resumePhase = state.phase;
      state.phase = "preflight";
      state.preflightFrames = 0;
      state.preflightRenderBpc = config.bpc;
      statusLabel.textContent = "Calibrating";
      statusLabel.style.color = "var(--yellow)";
      const preflight = await waitForReceiverPreflight(runId);
      if (!state.running || state.runId !== runId) return;
      if (preflight.ok && depthPolicy.value === "fixed" && preflight.transferBpc !== config.bpc) {
        stopSending({ saveHistory: false, statusText: "Calibration failed",
          warningText: "The receiver could not confirm the selected color depth." });
        return;
      }
      if (!preflight.ok) {
        stopSending({ saveHistory: false, statusText: "Calibration failed",
          warningText: "The receiver asked to calibrate again and did not lock on the pattern." });
        return;
      }
      applyNegotiatedTransferBpc(preflight.transferBpc);
      state.phase = resumePhase;
      statusLabel.textContent = resumePhase === "wait_complete" ? "Awaiting receiver" : "Transmitting";
      statusLabel.style.color = resumePhase === "wait_complete" ? "var(--yellow)" : "var(--green)";
    }
  }

  function receiverReadyForNewTransfer(status) {
    return status.active === true && status.preflight_required === true
      && (status.preflight_state !== "ok" || receiverDirectReady(status))
      && Number(status.sender_profile_id) === Number(runtimeOptions.senderPc.id);
  }

  // Start (or restart) reception on the receiver for this sender PC, then wait
  // until its worker runs and waits for the calibration pattern.
  async function armReceiver(runId, { trial = false, calibrateOnly = false } = {}) {
    const response = await fetch(resolveReceiverApiUrl("/api/receive/start"), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        profile_id: runtimeOptions.senderPc.id,
        profile: PROFILES[config.profileName] ? config.profileName : runtimeOptions.senderPc.profile,
        mode: config.protocol, bpc: config.bpc, preflight: true,
        trial, calibrate_only: calibrateOnly,
        trial_transfer_id: trial && state.segmented ? state.transfer.hex : undefined,
      }),
    });
    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try { message = (await response.json()).error || message; } catch {}
      throw new Error(message);
    }
    const deadline = performance.now() + 10000;
    while (state.running && state.runId === runId && performance.now() < deadline) {
      const status = await getReceiverStatus();
      if (status.active && status.preflight_required === true
          && (status.preflight_state !== "ok" || receiverDirectReady(status))) {
        return status;
      }
      await sleep(150);
    }
    return getReceiverStatus();
  }

  function stopSending(options = {}) {
    const {
      saveHistory: shouldSaveHistory = state.phase !== "preflight" && state.frame > 0 && !!state.fileName,
      statusText = "Stopped",
      warningText = "",
    } = options;
    const finalFrames = state.phase === "preflight" ? state.preflightFrames : state.frame;
    state.running = false;
    state.runId += 1;
    for (const worker of state.frameWorkers) worker.stop();
    state.frameWorkers = [];
    state.repairHashes.clear();
    for (const request of receiverStatusRequests) request.abort();
    receiverStatusRequests.clear();
    state.offlineConfirmationReady = false;
    recalibrateBtn.disabled = false;
    if (state.raf) cancelAnimationFrame(state.raf);
    state.raf = null;
    // Tuning runs several trials in a row: stay fullscreen between them.
    if (document.fullscreenElement && !state.tuning) document.exitFullscreen();
    drawValues(new Uint8Array(config.rows * config.cols * 3));
    canvasWrap.classList.remove("active");
    hud.classList.remove("active");
    startBtn.disabled = !hasPayload();
    setSettingsEnabled(true);
    surface555 = undefined;
    state.segmented = false;
    state.segHeaderOnly = false;
    state.seg = null;
    state.group = null;
    state.pendingGroups = [];
    state.manifestRows = [];
    state.spareBuffers = [];
    state.ahead = [];
    updateStartSegmentUi();
    state.phase = "idle";
    state.preflightFrames = 0;
    state.preflightPayload = null;
    state.preflightPhase = "path";
    state.preflightRenderBpc = PREFLIGHT_BITS_PER_CHANNEL;
    state.preflightRequestedBpc = config.bpc;
    state.preflightNegotiatedBpc = config.bpc;
    state.receiverDrivenFountainStop = false;
    statusLabel.textContent = statusText;
    statusLabel.classList.add("dim");
    statusLabel.style.color = "";
    headerFrames.textContent = finalFrames;
    const elapsed = (performance.now() - state.startTime) / 1000;
    if (warningText) {
      configWarningEl.className = "side-note warn";
      configWarningEl.style.display = "";
      configWarningEl.textContent = warningText;
    } else if (
      configWarningEl.textContent === "Validating HDMI path on receiver..."
      || configWarningEl.textContent === "Receiver still active after local fountain target. Continuing droplets..."
    ) {
      configWarningEl.style.display = "none";
      configWarningEl.textContent = "";
    }
    updateDebugTitle();
    const runDone = state.runDone;
    state.runDone = null;
    state.trial = false;
    if (runDone) runDone({ started: true, statusText, warningText, measurement: options.measurement });
    if (shouldSaveHistory && !state.tuning) {
      saveHistory({
        type: "sent", filename: state.fileName, size: state.fileSize,
        duration: elapsed, speed: elapsed > 0 ? state.fileSize / elapsed : 0,
        success: true, timestamp: Date.now(),
        protocol: config.protocol,
        systemPath: "",
      });
    }
  }

  function saveHistory(entry) {
    try {
      const key = "hdmi_transfer_history";
      const items = JSON.parse(localStorage.getItem(key) || "[]");
      items.push(entry);
      if (items.length > 200) items.splice(0, items.length - 200);
      localStorage.setItem(key, JSON.stringify(items));
    } catch {}
  }

  // ── File handling ──────────────────────
  function resetPayloadState() {
    state.rawBytes = null; state.sha256Hash = null; state.rawWrapped = null;
    state.chunks = []; state.K = 0; state.fountainTargetFrames = 0;
    state.stream = null; state.transfer = null;
    updateStartSegmentUi();
  }

  function showLoadError(err) {
    reportFileError(err.message || String(err));
  }

  async function applyLoadedBytes(raw, fileName, token = state.loadToken) {
    const sha256Hash = await computeSHA256(raw);
    if (token !== state.loadToken) return;
    state.stream = null; state.transfer = null;
    state.rawBytes = raw;
    state.sha256Hash = sha256Hash;
    state.fileName = fileName;
    state.fileSize = raw.length;
    rechunk();
    startBtn.disabled = state.K === 0;

    fileNameEl.textContent = fileName;
    fileSizeEl.textContent = fmtSize(raw.length);
    fileCountEl.hidden = true;
    dropZone.classList.add("loaded");
    updateStartSegmentUi();
    if (runtimeOptions.debugTitle) window.__senderPayload = () => ({ name: state.fileName, bytes: state.rawBytes });
  }

  // The file metadata stores the size as a 32-bit integer and fountain
  // frames store the chunk count K as a 16-bit integer.
  const MAX_PAYLOAD_BYTES = 0xFFFFFFFF;
  const MAX_FOUNTAIN_CHUNKS = 0xFFFF;

  function payloadLimitError(size, fileName) {
    const label = `${fileName} (${fmtSize(size)})`;
    if (size > MAX_PAYLOAD_BYTES) {
      return `${label} is too large: the transfer format is limited to 4 GB per file. `
        + "Split it into smaller parts (for example a split 7-Zip archive) and send them one by one.";
    }
    if (config.protocol === "fountain" && config.payloadSize > 0) {
      const wrappedSize = 4 + 32 + 2 + textEncoder.encode(fileName).length + size;
      const chunks = Math.ceil(wrappedSize / config.payloadSize);
      if (chunks > MAX_FOUNTAIN_CHUNKS) {
        const maxSize = MAX_FOUNTAIN_CHUNKS * config.payloadSize;
        return `${label} needs ${chunks} chunks, Fountain mode is limited to `
          + `${MAX_FOUNTAIN_CHUNKS} (${fmtSize(maxSize)} with these settings). `
          + "Switch to Sequential mode, or use a larger frame (higher bpc or smaller block size).";
      }
    }
    return "";
  }

  // Shown in the drop zone itself: the config warning sits in the collapsed
  // Advanced panel, where a load failure would go unseen.
  const fileStatusEl = document.getElementById("fileStatus");

  function setFileStatus(message, { error = false } = {}) {
    fileStatusEl.textContent = message;
    fileStatusEl.classList.toggle("error", error);
    fileStatusEl.hidden = !message;
  }

  function clearFileError() {
    setFileStatus("");
  }

  function reportFileError(message) {
    setFileStatus(message, { error: true });
    startBtn.disabled = true;
  }

  // Sequential: the whole file is read and sent as one payload.
  function readWholeFile(file, token) {
    const limitError = payloadLimitError(file.size, file.name);
    if (limitError) {
      reportFileError(limitError);
      return;
    }
    setFileStatus(`Reading ${file.name} (${fmtSize(file.size)})...`);
    const reader = new FileReader();
    reader.onload = async () => {
      if (token !== state.loadToken) return;
      try {
        await applyLoadedBytes(new Uint8Array(reader.result), file.name);
      } catch (err) {
        reportFileError(`Unable to load ${file.name} (${fmtSize(file.size)}): ${err.message || err}`);
      }
    };
    reader.onerror = () => {
      if (token !== state.loadToken) return;
      const reason = (reader.error && reader.error.message) || "read failed";
      reportFileError(
        `Unable to read ${file.name} (${fmtSize(file.size)}): ${reason}. `
        + "The browser may not have enough memory for a file this large.",
      );
    };
    reader.readAsArrayBuffer(file);
  }

  // Sequential: folders and multi-file selections are zipped before sending.
  async function handleZipEntries(entries, archiveName, token) {
    if (!entries.length) return;
    setFileStatus(`Zipping ${archiveName}...`);
    try {
      const zipped = await zipArchive.build(entries);
      if (token !== state.loadToken) return;
      await applyLoadedBytes(zipped, archiveName);
    } catch (err) {
      if (token !== state.loadToken) return;
      reportFileError(`Unable to zip ${archiveName}: ${err.message || err}`);
    }
  }

  // Fountain: the selection is sent as a segmented stream read on demand. Only
  // segment 0 is read now, for the transfer id; no size limit applies.
  async function loadSegmentedSelection(selection, token) {
    if (!selection.entries.length) return;
    resetPayloadState();
    startBtn.disabled = true;
    fileNameEl.textContent = "Reading...";
    try {
      // Zip entry lists mark empty folders with a trailing "/".
      const items = selection.entries.map((e) => (e.path.endsWith("/")
        ? { path: e.path.slice(0, -1), isDir: true, lastModified: e.lastModified }
        : e));
      const stream = buildStreamManifest(items);
      setFileStatus(`Preparing ${stream.rootName}...`);
      const width = segPayloadSize(stream.rootName);
      const transfer = await planSegmentedTransfer(stream, width, segmentLimit(width), sharedRows());
      if (token !== state.loadToken) return;
      // A settings change can race the first large segment read.
      if (plannedSize(stream) !== transfer.segmentSize) return loadSelection(selection);
      clearFileError();
      applySegmentedStream(stream, transfer, !selection.single);
    } catch (err) {
      if (token !== state.loadToken) return;
      fileNameEl.textContent = "--";
      showLoadError(err);
    }
  }

  function applySegmentedStream(stream, transfer, isFolder) {
    state.stream = stream;
    state.transfer = transfer;
    state.fileName = stream.rootName;
    state.fileSize = stream.totalSize;
    state.seed = 1; state.frame = 0;
    fileNameEl.textContent = stream.rootName;
    fileSizeEl.textContent = fmtSize(stream.totalSize);
    fileCountEl.hidden = !isFolder;
    fileCountEl.textContent = plural(streamFileCount(), "file");
    fileChunksEl.textContent = plural(transfer.segmentCount, "segment");
    headerK.textContent = "--"; hudK.textContent = "--";
    startSegmentInput.value = "1";
    dropZone.classList.add("loaded");
    startBtn.disabled = !validateConfig();
    updateStartSegmentUi();
    updateChips();
    updateDerivedStats();
  }

  // selection: { single: File | null, entries: [{ path, file?, lastModified }], zipName }
  function loadSelection(selection) {
    // The render loop reads the loaded stream: never swap it under a running transfer.
    if (state.running) stopSending({ saveHistory: false });
    state.selection = selection;
    const token = ++state.loadToken;
    clearFileError();
    if (config.protocol === "fountain") return loadSegmentedSelection(selection, token);
    if (selection.single) return readWholeFile(selection.single, token);
    return handleZipEntries(selection.entries, selection.zipName, token);
  }

  function handleFile(file) {
    if (!file) return;
    return loadSelection({
      single: file, entries: [{ path: file.name, file, lastModified: file.lastModified }], zipName: null,
    });
  }

  function handleFileList(files) {
    if (!files || !files.length) return;
    if (files.length === 1 && !files[0].webkitRelativePath) return handleFile(files[0]);
    const root = (files[0].webkitRelativePath || "").split("/")[0];
    return loadSelection({
      single: null, entries: zipArchive.fromFileList(files), zipName: root ? `${root}.zip` : "files.zip",
    });
  }

  async function handleDrop(dataTransfer) {
    const fsEntries = Array.from(dataTransfer.items || [])
      .map((item) => item.webkitGetAsEntry && item.webkitGetAsEntry())
      .filter(Boolean);
    if (!fsEntries.length) return handleFileList(dataTransfer.files);
    if (fsEntries.length === 1 && fsEntries[0].isFile) return handleFile(dataTransfer.files[0]);
    const label = fsEntries.length === 1 ? fsEntries[0].name : "files";
    const token = ++state.loadToken;
    if (state.running) stopSending({ saveHistory: false });
    clearLoadedFile();
    setFileStatus(`Scanning ${label}...`);
    let count = 0;
    let lastUpdate = 0;
    try {
      const entries = await zipArchive.collectDropped(fsEntries, () => {
        if (token !== state.loadToken) throw new Error("Selection replaced");
        count++;
        const now = performance.now();
        if (count === 1 || now - lastUpdate >= 250) {
          setFileStatus(`Scanning ${label} · ${plural(count, "file")}`);
          lastUpdate = now;
        }
      });
      if (token !== state.loadToken) return;
      if (!entries.length) throw new Error("No readable entries");
      return loadSelection({ single: null, entries, zipName: `${label}.zip` });
    } catch (err) {
      if (token === state.loadToken) reportFileError(`Unable to read ${label}: ${err.message || err}`);
    }
  }

  async function loadPayloadFromUrl(url, suggestedName = "") {
    state.selection = null;
    state.loadToken += 1;
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`Unable to fetch payload (${res.status})`);
    const raw = new Uint8Array(await res.arrayBuffer());
    let fileName = suggestedName;
    if (!fileName) {
      try {
        const parsed = new URL(url, window.location.href);
        fileName = parsed.pathname.split("/").filter(Boolean).pop() || "payload.bin";
      } catch {
        fileName = "payload.bin";
      }
    }
    await applyLoadedBytes(raw, fileName);
  }

  function rechunk() {
    if (!state.rawBytes) return;
    const limitError = payloadLimitError(state.rawBytes.length, state.fileName);
    if (limitError) {
      state.chunks = []; state.K = 0;
      reportFileError(limitError);
      return;
    }
    clearFileError();
    if (config.protocol === "fountain") {
      const wrapped = wrapWithMetadata({ name: state.fileName }, state.rawBytes, state.sha256Hash);
      state.rawWrapped = wrapped;
      const { K, chunks } = sliceIntoChunks(wrapped);
      state.chunks = chunks; state.K = K;
      state.rsdCdf = robustSolitonCdf(K);
      state.fountainTargetFrames = (config.fountainAutoStop && config.fountainRedundancy > 0)
        ? Math.ceil(state.K * config.fountainRedundancy)
        : 0;
    } else {
      const { K, chunks } = sliceSeqChunks(state.rawBytes);
      state.chunks = chunks; state.K = K;
      state.rsdCdf = null;
      state.fountainTargetFrames = 0;
    }
    state.seed = 1; state.frame = 0;
    fileChunksEl.textContent = state.K + " chunks";
    headerK.textContent = state.K; hudK.textContent = state.K;
    updateChips();
    updateDerivedStats();
  }

  fileInput.addEventListener("change", (e) => handleFileList(e.target.files));
  fileInputAlt.addEventListener("change", (e) => handleFileList(e.target.files));
  folderInput.addEventListener("change", (e) => handleFileList(e.target.files));
  folderInputAlt.addEventListener("change", (e) => handleFileList(e.target.files));

  dropZone.addEventListener("dragover", (e) => { e.preventDefault(); dropZone.classList.add("dragover"); });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
  dropZone.addEventListener("drop", (e) => {
    e.preventDefault(); dropZone.classList.remove("dragover");
    handleDrop(e.dataTransfer);
  });

  startBtn.addEventListener("click", startSending);
  for (const event of ["input", "change"]) {
    startSegmentInput.addEventListener(event, updateStartSegmentUi);
  }
  recalibrateBtn.addEventListener("click", () => {
    calibrationMemory.forget();
    startSending({ calibrateOnly: true });
  });

  advToggle.addEventListener("click", () => {
    advToggle.classList.toggle("open");
    advBody.classList.toggle("open");
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && state.running && state.phase === "preflight"
        && !state.segLinked && state.offlineConfirmationReady) {
      e.preventDefault();
      state.offlineCalibrationConfirmed = true;
      if (document.fullscreenElement) {
        state.fullscreenSettleUntil = performance.now() + PREFLIGHT_FULLSCREEN_SETTLE_MS;
      }
    } else if (state.tuning && (e.key === "Escape" || e.key === " ")) {
      e.preventDefault();
      cancelTuning();
    } else if (e.key === "Escape") { e.preventDefault(); if (state.running) stopSending(); }
    else if (e.key === " " && e.target === document.body) {
      e.preventDefault();
      if (state.running) stopSending();
      else if (hasPayload()) startSending();
    }
  });

  document.addEventListener("fullscreenchange", () => {
    if (state.tuning && !document.fullscreenElement) {
      cancelTuning();
      return;
    }
    if (!state.running) return;
    if (document.fullscreenElement) return;
    // Keep streaming if fullscreen is lost (focus changes can trigger this).
    checkViewportGeometry();
    configWarningEl.className = "side-note warn";
    configWarningEl.style.display = "";
    configWarningEl.textContent =
      "Fullscreen exited. Transmission continues in windowed mode.";
  });

  setInterval(() => {
    if (!state.running || state.phase === "idle") return;
    const dt = performance.now() - state.lastRenderAt;
    if (dt <= 2500) return;
    if (state.raf) cancelAnimationFrame(state.raf);
    state.raf = requestAnimationFrame(renderLoop);
    configWarningEl.className = "side-note warn";
    configWarningEl.style.display = "";
    configWarningEl.textContent =
      "Sender loop stalled briefly. Auto-restarting render loop...";
  }, 1000);

  // ── Settings events ────────────────────
  depthPolicy.addEventListener("change", saveSettings);
  bpcSelect.addEventListener("change", () => {
    config.bpc = Number(bpcSelect.value);
    applyConfig();
  });
  protocolSelect.addEventListener("change", () => {
    config.protocol = protocolSelect.value;
    refreshProtocolControls();
    // The picked files load again for the new mode: Fountain streams them,
    // Sequential reads (and zips) them.
    if (state.selection) resetPayloadState();
    applyConfig();
    if (state.selection) loadSelection(state.selection);
  });
  profileSelect.addEventListener("change", () => {
    const name = profileSelect.value; if (name === "custom") return;
    const p = PROFILES[name];
    Object.assign(config, { profileName: name, width: p.width, height: p.height, blockSize: p.blockSize, targetFps: p.targetFps });
    resolutionSelect.value = `${p.width}x${p.height}`;
    blockSizeSelect.value = String(p.blockSize);
    if (config.fpsMode === "profile") { config.manualFps = p.targetFps; manualFpsInput.value = p.targetFps; }
    applyConfig();
  });
  function matchGridProfile() {
    // Keep the receiver's preset and the advanced block control in sync.
    const name = config.width === 1920 && config.height === 1080
      ? ({ 1: "hd1", 2: "hd2", 4: "hd4", 6: "hd6", 8: "balanced" })[config.blockSize]
      : config.width === 3840 && config.height === 2160 && config.blockSize === 8 ? "quality" : null;
    profileSelect.value = config.profileName = name || "custom";
    if (name) config.targetFps = PROFILES[name].targetFps;
    applyConfig();
  }
  resolutionSelect.addEventListener("change", () => {
    const [w, h] = resolutionSelect.value.split("x").map(Number);
    config.width = w; config.height = h;
    matchGridProfile();
  });
  codecSelect.addEventListener("change", applyConfig);
  rsRows.addEventListener("change", applyConfig);
  interleave.addEventListener("change", saveSettings);
  alignSegments.addEventListener("change", applyConfig);
  gpuRender.addEventListener("change", saveSettings);
  rgb545.addEventListener("change", applyConfig);
  blockSizeSelect.addEventListener("change", () => {
    config.blockSize = Number(blockSizeSelect.value);
    matchGridProfile();
  });
  fpsModeSelect.addEventListener("change", () => {
    config.fpsMode = fpsModeSelect.value;
    manualRow.style.display = config.fpsMode === "manual" ? "" : "none";
    if (config.fpsMode === "auto") config.targetFps = config.detectedHz || 60;
    else if (config.fpsMode === "profile") { const p = PROFILES[config.profileName]; config.targetFps = p ? p.targetFps : 60; }
    updateDerivedStats(); updateChips(); saveSettings();
  });
  manualFpsInput.addEventListener("change", () => {
    const val = Math.max(1, Math.min(360, Number(manualFpsInput.value)));
    config.manualFps = val; config.targetFps = val; manualFpsInput.value = val;
    updateDerivedStats(); updateChips(); saveSettings();
  });
  sequentialRedundancyInput.addEventListener("change", () => {
    const val = Math.max(1, Math.min(16, Math.floor(Number(sequentialRedundancyInput.value))));
    config.sequentialRedundancy = Number.isFinite(val) ? val : 1;
    sequentialRedundancyInput.value = String(config.sequentialRedundancy);
    updateDerivedStats();
    updateChips();
    saveSettings();
  });
  fountainRedundancyInput.addEventListener("change", () => {
    const percent = fountainRedundancyInput.valueAsNumber;
    config.fountainRedundancy = Number.isFinite(percent)
      ? (100 + Math.max(0, Math.min(400, Math.round(percent)))) / 100 : 1.5;
    fountainRedundancyInput.value = Math.max(0, Math.round(config.fountainRedundancy * 100) - 100);
    if (state.rawBytes && config.protocol === "fountain") rechunk();
    updateDerivedStats();
    updateChips();
    saveSettings();
  });
  fountainAutoStopInput.addEventListener("change", () => {
    config.fountainAutoStop = !!fountainAutoStopInput.checked;
    if (state.rawBytes && config.protocol === "fountain") rechunk();
    refreshProtocolControls();
    updateDerivedStats();
    saveSettings();
  });


  // ── Sender PC ("This PC") and tuning ───
  // Only when this page was opened from the receiver (same origin): the
  // receiver keeps one settings set per sender PC, and the HTTP link is the
  // feedback channel HDMI lacks, so tuning can measure each candidate.
  let senderPcs = [];
  let applyingSenderPc = false;
  let senderPcSaveTimer = null;

  // The browser sees the desktop raster and animation cadence, not the
  // capture card. Never add these estimates to verified tuning results.
  const displayCacheKey = "hdmi_transfer_display_v1";
  function readLocal(key) {
    try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
  }
  function displayModeKey() {
    return displayCacheKey + ":" + (runtimeOptions.senderPc?.id || "offline");
  }
  function displayInfo() {
    const scale = window.devicePixelRatio || 1;
    const width = Math.round(screen.width * scale);
    const height = Math.round(screen.height * scale);
    const depth = screen.colorDepth || 24;
    const key = [width, height, scale, depth, screen.availLeft || 0, screen.availTop || 0].join("/");
    return { width, height, depth, key };
  }
  function displayPlan(info, hz) {
    const nativeHD = Math.abs(info.width - 1920) <= 1 && Math.abs(info.height - 1080) <= 1;
    const dense = nativeHD && info.depth >= 24;
    const fps = Math.min(60, hz);
    const paired = dense && fps >= 50;
    return {
      profile: dense ? "hd1" : "balanced", mode: "fountain", bpc: dense ? 5 : 2, fps,
      redundancy_pct: dense ? (paired ? 40 : 35) : 50, codec: dense ? "zones" : "fountain",
      align_segments: paired, interleave: paired ? 2 : 1, rs_rows: 0, rgb545: false, gpu: false,
    };
  }
  let currentDisplay = "";
  let measuringDisplay = false;
  let lastDisplayCheck = 0;
  function updateDisplayMode(automatic, remember = false) {
    displaySetup.value = automatic ? "auto" : "manual";
    displaySummary.hidden = !automatic;
    if (remember) {
      try { localStorage.setItem(displayModeKey(), JSON.stringify(automatic)); } catch {}
    }
  }
  function useManualSettings() {
    updateDisplayMode(false, true);
    saveSettings();
  }
  function applyDisplayPlan(info, hz, measured) {
    if (displaySetup.value !== "auto" || state.running || state.tuning) return;
    const settings = displayPlan(info, hz);
    const pc = runtimeOptions.senderPc;
    if (measured) {
      // Recompute from the cached cadence instead of trusting arbitrary
      // localStorage values as transport options.
      const saved = readLocal(displayCacheKey);
      if (saved?.[0]?.key !== info.key || saved[0].hz !== hz) {
        const entries = Array.isArray(saved) ? saved.filter(e => e?.key !== info.key) : [];
        try {
          localStorage.setItem(displayCacheKey, JSON.stringify([{key: info.key, hz, settings}, ...entries.slice(0, 7)]));
        } catch {}
      }
    }
    if (config.profileName !== settings.profile || config.bpc !== settings.bpc ||
        config.fpsMode !== "manual" || config.manualFps !== settings.fps ||
        config.protocol !== settings.mode || codecSelect.value !== settings.codec ||
        redundancyPercent() !== settings.redundancy_pct || +interleave.value !== settings.interleave ||
        alignSegments.checked !== settings.align_segments || rgb545.checked || gpuRender.checked || +rsRows.value) {
      applySenderPcSettings(settings);
      transferPreset.value = "";
    }
    const grid = settings.profile === "hd1" ? "1 px" : "Balanced · 8 px";
    const rate = measured ? hz + " Hz" : "measuring…";
    displaySummary.textContent = `${info.width}×${info.height} · ${rate} · ${grid} · ${settings.bpc} bpc · ${settings.fps} fps`;
    if (pc && measured) {
      if (Object.entries(settings).some(([k, v]) => pc[k] !== v)) queueProfileSave(pc);
      else rememberAutomaticProfile(pc);
    }
  }
  function rememberAutomaticProfile(pc) {
    // A PC edited on Receive after this save must win on the next launch.
    try { localStorage.setItem(displayModeKey(), JSON.stringify({updated: pc.updated_at})); } catch {}
  }
  function refreshDisplay(force = false, apply = false) {
    if (state.running || state.tuning || document.hidden) return;
    const info = displayInfo();
    const changed = info.key !== currentDisplay;
    if (!force && !changed) return;
    if (changed) {
      currentDisplay = info.key;
      const saved = readLocal(displayCacheKey);
      const hz = Array.isArray(saved) && saved.find(e => e?.key === info.key)?.hz;
      config.detectedHz = Number.isInteger(hz) && hz > 0 && hz <= 360 ? hz : null;
    }
    if (changed || apply) applyDisplayPlan(info, config.detectedHz || 60, !!config.detectedHz);
    if (measuringDisplay) return;
    measuringDisplay = true;
    detectRefreshRate(30).then(hz => {
      measuringDisplay = false;
      if (state.running || state.tuning || document.hidden) return;
      if (info.key !== displayInfo().key) { refreshDisplay(true, true); return; }
      if (!Number.isFinite(hz) || hz < 10) return;
      lastDisplayCheck = Date.now();
      if (config.detectedHz !== hz) {
        config.detectedHz = hz;
        applyDisplayPlan(info, hz, true);
      }
      if (config.fpsMode === "auto") config.targetFps = hz;
      updateDerivedStats(); updateChips();
    });
  }
  function restoreDisplayMode() {
    const pc = runtimeOptions.senderPc;
    const saved = readLocal(displayModeKey());
    const shared = readLocal(APP_SETTINGS_KEY);
    const explicit = new URLSearchParams(location.search);
    const overrides = ["profile", "bpc", "protocol", "fpsMode", "manualFps", "fountainRedundancy",
      "sequentialRepeat", "sequentialRedundancy"].some(key => explicit.has(key));
    const fresh = !readLocal(STORAGE_KEY) && !shared?.defaultProfile && !shared?.defaultBpc && !shared?.defaultMode;
    const enabled = typeof saved === "boolean" ? saved
      : pc ? !!saved && saved.updated === pc.updated_at : (shared?.autoDisplay ?? fresh);
    updateDisplayMode(enabled && !overrides);
    refreshDisplay(true, true);
  }
  displaySetup.addEventListener("change", () => {
    if (state.running || state.tuning) return;
    if (displaySetup.value === "manual") { useManualSettings(); return; }
    updateDisplayMode(true, true);
    refreshDisplay(true, true);
  });
  // Monitor changes can occur without a viewport resize.
  window.addEventListener("resize", () => refreshDisplay());
  document.addEventListener("visibilitychange", () => refreshDisplay(true));
  window.setInterval(() => {
    if (displaySetup.value === "auto") refreshDisplay(Date.now() - lastDisplayCheck > 30000);
  }, 2000);

  function senderPcById(id) {
    return senderPcs.find((pc) => String(pc.id) === String(id)) || null;
  }

  function fmtRate(kbps) {
    if (!Number.isFinite(kbps) || kbps <= 0) return "--";
    return kbps >= 1024 ? `${(kbps / 1024).toFixed(2)} MB/s` : `${Math.round(kbps)} KB/s`;
  }

  function describeSenderPc(pc) {
    if (!pc) return "";
    const fps = pc.fps ? `${pc.fps} fps` : "profile rate";
    if (pc.presets?.length) {
      const match = pc.presets.find(p => Object.entries(p.settings).every(([k, v]) => pc[k] === v));
      return match ? match.code + " · " + fmtRate(match.kbps) : `${pc.bpc} bpc · ${fps} · Custom`;
    }
    if (!pc.tuned_at) return `${pc.bpc} bpc · ${fps} · not measured yet`;
    const extra = Number.isInteger(pc.redundancy_pct) ? ` · ${pc.redundancy_pct}%` : "";
    return `${pc.bpc} bpc · ${fps}${extra} · ${fmtRate(pc.tuned_kbps)}`;
  }

  function renderTuneResults(results, bestKey) {
    tuneResults.innerHTML = "";
    (results || []).forEach((r) => {
      const li = document.createElement("li");
      const key = tuneKey(r);
      li.className = r.ok ? (!r.probe && key === bestKey ? "best" : "") : "fail";
      const name = document.createElement("span");
      const extra = Number.isInteger(r.redundancy_pct) ? ` · ${r.redundancy_pct}%` : "";
      name.textContent = `${r.mixed ? "14-bit RGB" : r.bpc + " bpc"} · ${r.fps} fps${extra}` + (r.block_size ? ` · ${r.block_size} px` : "");
      const value = document.createElement("span");
      value.textContent = r.ok ? (r.probe ? "Probe · " : "") + fmtRate(r.kbps) : (r.skipped ? "skipped" : (r.reason || "failed"));
      li.append(name, value);
      tuneResults.appendChild(li);
    });
  }

  // Standalone senders have no return channel. Keep the last five distinct
  // codes entered from Receive, without claiming they were measured here.
  const codeKey = "hdmi_transfer_receiver_codes";
  let codes = [];
  try {
    const saved = JSON.parse(localStorage.getItem(codeKey));
    if (Array.isArray(saved)) codes = saved.filter(c => typeof c === "string").slice(0, 5);
  } catch {}
  function renderPresets(pc) {
    const entries = pc ? pc.presets || [] : codes;
    transferPreset.hidden = !entries.length;
    transferPreset.replaceChildren(new Option(pc ? "Top settings" : "Recent receiver codes", ""));
    entries.forEach((entry, i) => {
      const settings = pc ? entry.settings : parseReceiverCode(entry);
      const match = pc ? Object.entries(settings).every(([key, value]) => pc[key] === value)
        : settings && config.protocol === "fountain" && config.fpsMode === "manual" &&
          tuneKey(settings) === tuneKey({
            profile: config.profileName, bpc: config.bpc, fps: config.manualFps,
            redundancy_pct: redundancyPercent(), codec: segmentCodec(), mixed: use545(),
            aligned: alignSegments.checked, interleave: +interleave.value, rs_rows: +rsRows.value,
          });
      const label = pc ? `#${i + 1} · ${entry.code} · ${fmtRate(entry.kbps)}` : entry;
      transferPreset.add(new Option(label, i, false, !!match));
    });
  }
  transferPreset.addEventListener("change", () => {
    if (state.running || state.tuning || transferPreset.value === "") return;
    const pc = runtimeOptions.senderPc;
    if (!pc) {
      codeInput.value = codes[transferPreset.value];
      codeForm.requestSubmit();
      return;
    }
    const preset = pc.presets[transferPreset.value];
    applySenderPcSettings(preset.settings);
    scheduleSenderPcSave();
  });

  function refreshSenderPcUi() {
    const pc = runtimeOptions.senderPc;
    renderPresets(pc);
    updateChips();
    senderPcInfo.textContent = describeSenderPc(pc);
    if (!state.tuning) {
      const results = pc && Array.isArray(pc.tuning_json) ? pc.tuning_json : [];
      const best = pc && pc.tuned_at ? tuneKey(results.find(r => r.selected) || pc) : "";
      renderTuneResults(results, best);
      tuneDetails.hidden = results.length === 0;
    }
    document.getElementById("offlineTune").hidden = !!pc;
    testFileBtn.hidden = !pc;
    refreshTuneButton();
    updateModeCallout();
    updateStartSegmentUi();
  }

  function refreshTuneButton() {
    if (!tuneBtn) return;
    tuneBtn.textContent = state.tuning ? "Stop tuning" : "Find best settings";
    sweepRange.disabled = state.tuning || state.running;
    tuneBtn.disabled = !state.tuning && state.running;
    testFileBtn.disabled = state.tuning || !runtimeOptions.senderPc || state.running;
  }

  function setControl(el, value) {
    if (el.value === String(value)) return;
    el.value = String(value);
    el.dispatchEvent(new Event("change"));
  }

  function applySenderPcSettings(pc, overrides = {}) {
    const settings = { ...pc, ...overrides };
    const previous = [codecSelect.value, alignSegments.checked, rgb545.checked, rsRows.value, interleave.value, gpuRender.checked];
    applyingSenderPc = true;
    try {
      if (PROFILES[settings.profile]) setControl(profileSelect, settings.profile);
      if (settings.codec) codecSelect.value = settings.codec;
      if ([0, 16, 32, 64].includes(settings.rs_rows)) rsRows.value = String(settings.rs_rows);
      if ([1, 2, 4, 8].includes(settings.interleave)) interleave.value = String(settings.interleave);
      if (typeof settings.align_segments === "boolean") alignSegments.checked = settings.align_segments;
      if (typeof settings.gpu === "boolean") gpuRender.checked = settings.gpu;
      if (typeof settings.rgb545 === "boolean") rgb545.checked = settings.rgb545;
      setControl(protocolSelect, settings.mode === "sequential" ? "sequential" : "fountain");
      setControl(bpcSelect, settings.bpc);
      if (Number.isInteger(settings.redundancy_pct)) {
        setControl(fountainRedundancyInput, settings.redundancy_pct);
      }
      if (settings.fps) {
        setControl(fpsModeSelect, "manual");
        setControl(manualFpsInput, settings.fps);
      } else {
        setControl(fpsModeSelect, "auto");
      }
      if (previous[0] !== codecSelect.value || previous[1] !== alignSegments.checked || previous[2] !== rgb545.checked || previous[3] !== rsRows.value || previous[4] !== interleave.value || previous[5] !== gpuRender.checked) {
        applyConfig();
      }
    } finally {
      applyingSenderPc = false;
    }
  }

  function selectSenderPc(pc) {
    if (state.running || state.tuning) return;
    runtimeOptions.senderPc = pc;
    try { localStorage.setItem(SENDER_PC_KEY, pc ? String(pc.id) : ""); } catch {}
    senderPcSelect.value = pc ? String(pc.id) : "";
    if (pc) applySenderPcSettings(pc);
    refreshSenderPcUi();
    restoreDisplayMode();
  }

  async function senderPcRequest(path, options = {}) {
    const response = await fetch(resolveReceiverApiUrl(path), {
      cache: "no-store", headers: { "Content-Type": "application/json" }, ...options,
    });
    let body = {};
    try { body = await response.json(); } catch {}
    if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
    return body;
  }

  function fillSenderPcOptions() {
    senderPcSelect.innerHTML = "";
    senderPcs.forEach((pc) => senderPcSelect.add(new Option(pc.name, String(pc.id))));
    senderPcSelect.add(new Option("New sender PC…", "__new"));
    senderPcSelect.add(new Option("No sender PC", ""));
  }

  async function loadSenderPcs(requested = {}) {
    if (!/^https?:$/.test(window.location.protocol) && !runtimeOptions.apiBaseUrl) return;
    let body;
    try {
      body = await senderPcRequest("/api/sender-profiles");
    } catch {
      return; // Not served by a receiver: the page stays an offline sender.
    }
    if (!Array.isArray(body.profiles)) return;
    senderPcs = body.profiles;
    fillSenderPcOptions();
    senderPcOptions.hidden = false;
    const requestedPc = requested.senderPcId ? senderPcById(requested.senderPcId) : null;
    if (requestedPc) {
      selectSenderPc(requestedPc);
      // Ready, not started: fullscreen needs the user's click, and a reload
      // of this URL must not take the receiver again.
      const button = { tune: tuneBtn, trial: testFileBtn }[requested.senderPcAction];
      if (button) {
        button.classList.add("primary");
        button.focus();
      }
      return;
    }
    let savedId = null;
    try { savedId = localStorage.getItem(SENDER_PC_KEY); } catch {}
    if (savedId === "") {
      selectSenderPc(null); // Offline was chosen explicitly on this PC.
      return;
    }
    selectSenderPc(senderPcById(savedId) || senderPcById(body.active_profile_id) || senderPcs[0] || null);
  }

  function openNewPcForm() {
    newPcForm.hidden = false;
    senderPcSelect.disabled = true;
    newPcName.value = "";
    newPcName.focus();
  }

  function closeNewPcForm() {
    newPcForm.hidden = true;
    senderPcSelect.disabled = state.running || state.tuning;
    senderPcSelect.value = runtimeOptions.senderPc ? String(runtimeOptions.senderPc.id) : "";
  }

  async function addThisPc(name) {
    try {
      // The receiver's capture card that sees this PC: the first one that is a
      // capture card, or the card of the receiver's current sender PC.
      const devices = await senderPcRequest("/api/devices?cached_only=1").catch(() => []);
      const card = (Array.isArray(devices) ? devices : []).find((d) => d.prefer_dshow)
        || (Array.isArray(devices) ? devices[0] : null);
      const created = await senderPcRequest("/api/sender-profiles", {
        method: "POST",
        body: JSON.stringify({
          codec: codecSelect.value, rs_rows: +rsRows.value, interleave: +interleave.value,
          align_segments: alignSegments.checked, gpu: gpuRender.checked, rgb545: rgb545.checked,
          name, device_name: card ? card.name : null, device_index: card ? card.index : null,
          profile: PROFILES[config.profileName] ? config.profileName : "balanced",
          fps: config.fpsMode === "manual" ? config.manualFps : null,
          mode: config.protocol, bpc: config.bpc, redundancy_pct: redundancyPercent(),
        }),
      });
      senderPcs.push(created);
      fillSenderPcOptions();
      newPcForm.hidden = true;
      senderPcSelect.disabled = false;
      if (displaySetup.value === "auto") {
        try { localStorage.setItem(displayCacheKey + ":" + created.id, "true"); } catch {}
      }
      selectSenderPc(created);
    } catch (error) {
      senderPcInfo.textContent = `Could not add the profile: ${error.message}`;
    }
  }

  // Manual changes on this page are this PC's new settings on the receiver.
  function scheduleSenderPcSave() {
    const pc = runtimeOptions.senderPc;
    if (applyingSenderPc || state.tuning || state.running) return;
    useManualSettings();
    transferPreset.value = "";
    if (!pc) return;
    queueProfileSave(pc);
  }

  function queueProfileSave(pc) {
    window.clearTimeout(senderPcSaveTimer);
    const changes = {
      codec: codecSelect.value, rs_rows: +rsRows.value, interleave: +interleave.value, align_segments: alignSegments.checked, gpu: gpuRender.checked, rgb545: rgb545.checked,
      mode: config.protocol, bpc: config.bpc, redundancy_pct: redundancyPercent(),
      fps: config.fpsMode === "manual" ? config.manualFps : null,
    };
    if (PROFILES[config.profileName]) changes.profile = config.profileName;
    senderPcSaveTimer = window.setTimeout(async () => {
      try {
        const updated = await senderPcRequest(`/api/sender-profiles/${pc.id}`, {
          method: "PUT", body: JSON.stringify(changes),
        });
        senderPcs = senderPcs.map((item) => (item.id === updated.id ? updated : item));
        if (runtimeOptions.senderPc && runtimeOptions.senderPc.id === updated.id) {
          runtimeOptions.senderPc = updated;
          if (displaySetup.value === "auto") rememberAutomaticProfile(updated);
          refreshSenderPcUi();
        }
      } catch (error) {
        if (runtimeOptions.senderPc?.id === pc.id) senderPcInfo.textContent = "Could not save settings. " + error.message;
      }
    }, 400);
  }

  // The highest rate worth trying: the display's refresh rate, capped by the profile.
  function topTuningFps(name = config.profileName) {
    const profile = PROFILES[name] || PROFILES.balanced;
    return Math.min(config.detectedHz || 60, profile.targetFps);
  }

  function tuningCandidates(maxBpc = config.bpc) {
    const top = topTuningFps();
    const width = Math.round(window.screen.width * window.devicePixelRatio);
    const height = Math.round(window.screen.height * window.devicePixelRatio);
    const hd = width >= 1920 && height >= 1080 && top >= 30;
    const profile = ["hd1", "hd2", "hd4", "hd6"].includes(config.profileName) ? "balanced" : config.profileName;
    const candidates = [];
    function add(bpc, fps, name = profile) {
      const { width, height, blockSize } = PROFILES[name];
      const bytes = width * height * 3 * bpc / (8 * blockSize ** 2);
      candidates.push({ bpc, fps, profile: name, block_size: blockSize, ceilingKbps: bytes * fps / 1024 });
    }
    const density = hd && profile === "balanced";
    if (density && (maxBpc >= 4 || ["hd1", "hd2"].includes(config.profileName))) {
      // Opt in to pixel-accurate trials while retaining a robust fallback.
      for (const fps of top >= 50 ? [top, Math.floor(top / 2)] : [top]) {
        add(4, fps, "hd1");
        add(4, fps, "hd2");
        if (maxBpc === 5) add(5, fps, "hd1");
        else add(3, fps, "hd4");
        add(2, fps);
      }
      add(4, top, "hd4");
      if (top < 50) {
        add(4, top, "hd6");
        add(2, top, "hd4");
      }
      return candidates.sort((a, b) => b.ceilingKbps - a.ceilingKbps);
    }
    if (density) {
      add(3, top, "hd4");
      add(2, top, "hd4");
      add(3, top, "hd6");
      if (top < 50) add(2, top, "hd6");
    }
    add(3, top);
    add(2, top);
    if (!hd) add(1, top);
    if (top >= 50) {
      // A 60 Hz desktop can still be mirrored onto a 30 fps capture device.
      const half = Math.floor(top / 2);
      if (density) {
        add(3, half, "hd4");
        add(3, half, "hd6");
      }
      if (hd) add(3, half);
      add(2, half);
    }
    return candidates.sort((a, b) => b.ceilingKbps - a.ceilingKbps);
  }

  function randomPayload(size) {
    const bytes = new Uint8Array(size);
    for (let offset = 0; offset < size; offset += 65536) {
      crypto.getRandomValues(bytes.subarray(offset, Math.min(size, offset + 65536)));
    }
    return bytes;
  }

  function clearLoadedFile() {
    resetPayloadState();
    state.selection = null; state.fileName = null; state.fileSize = 0;
    fileNameEl.textContent = "--"; fileSizeEl.textContent = "--"; fileChunksEl.textContent = "--";
    fileCountEl.hidden = true;
    dropZone.classList.remove("loaded");
    startBtn.disabled = true;
    updateStartSegmentUi();
  }

  async function runTrial(candidate) {
    applySenderPcSettings(runtimeOptions.senderPc, { mode: "fountain", bpc: candidate.bpc, fps: candidate.fps });
    // The separate "Send a test file" action remains a short compatibility check.
    const size = Math.max(256 * 1024, Math.min(4 * 1024 * 1024,
      Math.round(bytesPerFrameForBpc(candidate.bpc) * candidate.fps * 3)));
    await applyLoadedBytes(randomPayload(size), `tuning-${candidate.bpc}bpc-${candidate.fps}fps.bin`);
    const outcome = await startSending({ trial: true });
    if (!state.tuning) return { ...candidate, ok: false, reason: "stopped" };
    let status = {};
    try { status = await getReceiverStatus(); } catch {}
    const negotiated = Number(status.transfer_bpc);
    if (status.state === "complete" && status.sha256_ok === true && status.trial === true) {
      if (Number.isFinite(negotiated) && negotiated !== candidate.bpc) {
        return { ...candidate, ok: false, reason: `ran at ${negotiated} bpc` };
      }
      return { ...candidate, ok: true, kbps: Math.round(Number(status.speed_kbps) * 10) / 10 };
    }
    const reason = outcome && outcome.statusText === "Calibration failed" ? "no signal lock" : "not decoded";
    return { ...candidate, ok: false, reason };
  }

  // Trials run fullscreen and send their own test payloads; the user's files
  // come back afterwards. Returns whether the run was stopped, and any error.
  async function trialSession(work) {
    state.tuning = true;
    const previousSelection = state.selection;
    const previousSegment = startSegmentInput.value;
    const loaded = isSegmentedLoaded() ? { stream: state.stream, transfer: state.transfer } : null;
    const previous = !previousSelection && state.rawBytes ? { raw: state.rawBytes, name: state.fileName } : null;
    state.selection = null;
    state.loadToken += 1;
    const previousAutoStop = config.fountainAutoStop;
    config.fountainAutoStop = true;
    refreshTuneButton();
    senderPcSelect.disabled = true;
    let error = null;
    try {
      if (!hasFullscreenViewport() && document.documentElement.requestFullscreen) {
        if (runtimeOptions.senderPc) senderPcInfo.textContent = "Entering fullscreen...";
        await document.documentElement.requestFullscreen().catch(() => {});
        // Let the browser's fullscreen notice clear before the first pattern.
        if (document.fullscreenElement) await sleep(PREFLIGHT_FULLSCREEN_SETTLE_MS);
      }
      if (state.tuning) await work();
    } catch (caught) {
      if (state.tuning) console.error("Sender PC trial failed", caught);
      error = caught;
    }
    const cancelled = !state.tuning;
    state.tuning = false;
    config.fountainAutoStop = previousAutoStop;
    resetPayloadState();
    if (runtimeOptions.senderPc) applySenderPcSettings(runtimeOptions.senderPc);
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    if (loaded && previousSelection && config.protocol === "fountain"
        && plannedSize(loaded.stream) === loaded.transfer.segmentSize) {
      state.selection = previousSelection;
      applySegmentedStream(loaded.stream, loaded.transfer, !previousSelection.single);
      startSegmentInput.value = previousSegment;
      updateStartSegmentUi();
    } else if (previousSelection) await loadSelection(previousSelection);
    else if (previous) await applyLoadedBytes(previous.raw, previous.name);
    else clearLoadedFile();
    return { cancelled, error };
  }

  function redundancyPercent() {
    return Math.max(0, Math.round(config.fountainRedundancy * 100) - 100);
  }

  function tuneKey(r) {
    return [r.profile || "balanced", r.bpc, r.fps, r.redundancy_pct ?? "", r.codec || "fountain",
      !!(r.mixed || r.rgb545), !!(r.aligned || r.align_segments), r.interleave || 1, r.rs_rows || 0].join("/");
  }

  function cancelTuning() {
    state.tuning = false;
    if (state.running) stopSending({ saveHistory: false, statusText: "Tuning stopped" });
  }

  // Hold the final image for at least one display interval. Only the exact
  // trial may confirm it. Never send more droplets to make a budget pass.
  async function finishSegmentTrial(runId, hex) {
    const elapsedMs = performance.now() - state.startTime + 1000 / getEffectiveFps();
    const until = performance.now() + 1800;
    await sleep(Math.ceil(1000 / getEffectiveFps()));
    while (state.running && state.runId === runId) {
      let status;
      try { status = await getReceiverStatus(); } catch {}
      if (!state.running || state.runId !== runId) return;
      if (status?.state === "complete" && status.transfer_id === hex) {
        stopSending({ saveHistory: false, statusText: "Measured", measurement: { status, elapsedMs } });
        return;
      }
      if (performance.now() >= until || status?.active === false) {
        stopSending({ saveHistory: false, statusText: "Incomplete pass" });
        return;
      }
      await sleep(120);
    }
  }

  async function makeTrialFile(payload, plan) {
    const path = "tuning.bin";
    const manifestSize = buildStreamManifest([{ path, file: new Blob() }]).manifestSize;
    const size = plan.count * plan.segmentSize - manifestSize;
    const bytes = randomPayload(size);
    const hash = Array.from(await computeSHA256(bytes), (v) => v.toString(16).padStart(2, "0")).join("");
    const stream = buildStreamManifest([{ path, file: new File([bytes], path) }]);
    const transfer = await planSegmentedTransfer(stream, payload, plan.segmentSize);
    return { stream, transfer, hash, size };
  }

  async function measurePass(candidate, seconds, probe, deadline) {
    const { bpc, fps, redundancy_pct: extra } = candidate;
    const result = { ...candidate, probe, ok: false };
    resetPayloadState();
    applySenderPcSettings(runtimeOptions.senderPc, { profile: candidate.profile, mode: "fountain", bpc, fps, redundancy_pct: extra });
    const payload = segPayloadSize("tuning.bin");
    const codec = segmentCodec();
    if (codec !== "fountain") Object.assign(result, { codec, mixed: use545() });
    result.gpu = gpuRender.checked && config.blockSize === 1 && !use545();
    const plan = tuningPlan(payload, fps, seconds, extra, probe, inlineEnabled());
    const { stream, transfer, hash, size } = await makeTrialFile(payload, plan);
    const hex = transfer.hex;
    if (!state.tuning || performance.now() >= deadline) return { ...result, reason: "stopped" };
    applySegmentedStream(stream, transfer, false);
    const timer = setTimeout(() => {
      if (state.trial && state.transfer === transfer) {
        stopSending({ saveHistory: false, statusText: "Timed out" });
      }
    }, Math.max(0, deadline - performance.now()));
    try {
      const outcome = await startSending({ trial: true });
      const { status, elapsedMs } = outcome.measurement || {};
      const sample = status && tuningMeasurement(status, { hex, hash, size, plan, bpc, fps, elapsedMs, payload, codec });
      if (!sample) return { ...result, reason: outcome.measurement ? "unverified" : outcome.statusText || "failed" };
      return { ...result, ...sample, ok: true };
    } finally {
      clearTimeout(timer);
      // A late request may release only this exact trial, never a normal run.
      await senderPcRequest("/api/receive/trial/end", {
        method: "POST", body: JSON.stringify({ trial_transfer_id: hex }),
        signal: AbortSignal.timeout(1200),
      }).catch(() => {});
    }
  }

  // One-way sweep. Repeated binary control headers carry the test plan
  // even when a denser encoding fails. Neither tag is a normal file frame.
  const TUNE_CONTROL = 0x4843, TUNE_DATA = 0x4854;
  const offlineStatus = document.getElementById("offlineTuneStatus");
  const codeDetails = document.getElementById("tuningCodeDetails");
  const codeForm = document.getElementById("tuningCodeForm");
  const codeInput = document.getElementById("tuningCode");

  async function sendOfflineSweep(deadline, full) {
    config.detectedHz = await detectRefreshRate(24);
    const dense = full || (!sweepRange.hidden && (sweepRange.value === "dense" ||
      (displaySetup.value === "auto" && config.profileName === "hd1")));
    const candidates = full ? fullOfflineTrials(topTuningFps()) : offlineTrials(tuningCandidates(dense ? 5 : config.bpc),
      dense || supports545(5, 1), dense || !alignSegments.checked);
    const count = candidates.length;
    const originalBlock = config.blockSize;
    const controlBlock = ["hd1", "hd2", "hd4", "hd6"].includes(config.profileName) ? 8 : originalBlock;
    function setSweepGrid(block) {
      if (block === config.blockSize) return;
      config.blockSize = block;
      recalcDerived();
      state.vals = new Uint8Array(config.rows * config.cols * 3);
    }
    const run = Array.from(randomPayload(8), b => b.toString(16).padStart(2, "0")).join("");
    const elapsed = [];
    let last = 0;
    async function tick(fps) {
      let now;
      do {
        now = await new Promise(requestAnimationFrame);
        if (!state.tuning) throw new Error("Stopped");
        if (performance.now() > deadline) throw new Error("Display too slow. Try a lower profile.");
      } while (now - last < 950 / fps);
      last = now;
    }
    const show = drawBytes;
    let sweepWorkers = [];
    async function marker(header, index, info) {
      setSweepGrid(controlBlock);
      const name = JSON.stringify({ run, index, count, ...info });
      const raw = buildSegmentedHeaderFrame(bytesPerFrameForBpc(1), { ...header, name }, TUNE_CONTROL);
      const until = performance.now() + (index === count ? 1600 : 850);
      do {
        await tick(config.detectedHz);
        show(raw, 1);
      } while (performance.now() < until);
    }

    async function transmit() {
      state.preflightPayload = await getPreflightPayload();
      state.preflightPayloads = {};
      state.preflightFrames = 0;
      state.preflightRenderBpc = 1;
      setSweepGrid(controlBlock);
      const ready = performance.now() + 3000;
      while (performance.now() < ready) {
        await tick(config.detectedHz);
        renderPreflightFrame();
        state.preflightFrames++;
      }
      let header, pace = 1;
      for (const [index, candidate] of candidates.entries()) {
        const { bpc, fps, profile, block_size: block, confirm, mixed = false, paired = false } = candidate;
        setSweepGrid(block);
        // Preserve time for every control marker and the final result.
        // On slower displays trim the next synthetic file, never its FPS
        // or parity budget. The actual elapsed time still determines rank.
        const available = ((deadline - performance.now()) / 1000 - 3) / (count - index) - 1.1;
        if (available < (count > 13 ? 2 : 2.5)) throw new Error("Display too slow. Try a lower profile.");
        const seconds = Math.min(full ? 2.6 : 38 / count, 19, available) * pace;
        const frameSize = segmentFrameSize(bpc, mixed);
        const inline = inlineEnabled(bpc, block);
        const codec = dense && supportsRS(bpc, block) ? "zones" : segmentCodec(bpc, block);
        const payload = frameSize - (inline ? inlinePrefixSize("tuning.bin", codec) : SEG_DATA_HEADER_LEN);
        const aligned = codec !== "fountain" && (paired || !!candidate.aligned || (!dense && alignSegments.checked));
        const plan = tuningPlan(payload, fps, seconds, 65, false, inline, aligned);
        const { stream, transfer, hash } = await makeTrialFile(payload, plan);
        header = transfer.header;
        const frame = new Uint8Array(frameSize);
        const scratch = frame.subarray(SEG_DATA_HEADER_LEN);
        const signature = buildSegmentedHeaderFrame(frameSize, header, TUNE_DATA);
        sweepWorkers = frameWorkersFor(plan.count, block, fps);
        const pending = [];
        function queuePart(part) {
          const worker = sweepWorkers[part % (sweepWorkers.length || 1)];
          const batch = prepareBatch(worker, stream, header, part, frameSize, plan.target, 1, { magic: TUNE_DATA, codec });
          const read = batch ? batch.then(result => result?.frames) : readWrappedSegment(stream, transfer, part);
          read.catch(() => {}); // reported when this part is displayed
          pending.push(read);
        }
        queuePart(0);
        // Keep a final sequential segment so both interleaved tails are
        // observable before the receiver completes its synthetic file.
        const pair = paired && plan.count >= 3;
        if (pair) queuePart(1);
        await marker(header, index, { bpc, fps, profile, hash, inline, confirm, codec, aligned, mixed,
          interleave: pair ? 2 : 1 });
        setSweepGrid(block);
        const start = performance.now();
        for (let part = 0; part < plan.count; part++) {
          const ready = await pending.shift();
          if (pair && part === 0) {
            const lanes = [ready, await pending.shift()];
            const rows = await Promise.all(lanes.map(async (batch, i) => {
              if (Array.isArray(batch)) return n => batch[n];
              const { wrapped } = batch || await readWrappedSegment(stream, transfer, i);
              const { K, chunks } = segmentChunks(wrapped, payload);
              const frame = inlineSegmentFrame(frameSize, header, i, K, TUNE_DATA, codec);
              return n => frame.render(chunks, n + 1);
            }));
            queuePart(2);
            const group = rows.map(() => ({ K: plan.chunks, sent: 0, target: plan.target, pass: 0 }));
            for (let lane = 0; lane >= 0; lane = nextLane(group, lane)) {
              await tick(fps);
              show(rows[lane](group[lane].sent++), bpc);
            }
            part++;
            continue;
          }
          while (pending.length < (sweepWorkers.length || 1) && part + pending.length + 1 < plan.count) {
            queuePart(part + pending.length + 1);
          }
          if (Array.isArray(ready)) {
            for (const bytes of ready) {
              await tick(fps);
              show(bytes, bpc);
            }
            continue;
          }
          const { wrapped } = ready || await readWrappedSegment(stream, transfer, part);
          const { K, chunks } = segmentChunks(wrapped, payload);
          const combined = inline ? inlineSegmentFrame(frameSize, header, part, K, TUNE_DATA, codec) : null;
          const meta = { ...header, segmentIndex: part, K, seed: 1 };
          let position = 1;
          for (let pos = 0; position <= plan.target; pos++) {
            await tick(fps);
            if (combined) show(combined.render(chunks, codec === "fountain" ? segmentWireSeed(K, position++) : position++), bpc);
            else if (pos % SEG_HEADER_INTERVAL_FRAMES === 0) show(signature, bpc);
            else {
              meta.seed = segmentWireSeed(K, position++);
              const data = buildSegmentedDroplet(chunks, meta.seed, scratch);
              show(buildSegmentedDataFrame(frameSize, meta, data, frame, TUNE_DATA), bpc);
            }
          }
        }
        const duration = Math.round(performance.now() - start + 1000 / fps);
        elapsed.push(duration);
        const headers = inline ? 0 : Math.ceil(plan.target / (SEG_HEADER_INTERVAL_FRAMES - 1));
        const plannedMs = plan.count * (plan.target + headers) * 1000 / fps;
        pace = Math.min(1, plannedMs / duration);
        for (const worker of sweepWorkers) worker.stop();
        sweepWorkers = [];
      }
      await marker(header, count, { elapsed });
    }
    try {
      await transmit();
    } finally {
      for (const worker of sweepWorkers) worker.stop();
      setSweepGrid(originalBlock);
    }
  }

  async function findOfflineSettings() {
    if (state.running || state.tuning) return;
    if (!PROFILES[config.profileName]) {
      offlineStatus.textContent = "Choose the same preset as the receiver.";
      return;
    }
    codeDetails.open = false;
    codeInput.value = "";
    offlineStatus.textContent = "Measuring HDMI signal…";
    const { error, cancelled } = await trialSession(async () => {
      setSettingsEnabled(false);
      startBtn.disabled = recalibrateBtn.disabled = true;
      canvasWrap.classList.add("active");
      try {
        // Exclude the fullscreen notice from the measurement budget.
        const full = !sweepRange.hidden && sweepRange.value === "full";
        await sendOfflineSweep(performance.now() + (full ? 210000 : 59000), full);
      } finally {
        canvasWrap.classList.remove("active");
        state.preflightPayload = null;
        state.preflightFrames = 0;
        recalibrateBtn.disabled = false;
      }
    });
    setSettingsEnabled(true);
    offlineStatus.textContent = cancelled ? "Measurement stopped." : error ? error.message
      : "Enter the code shown on the receiver.";
    if (!cancelled && !error) {
      codeDetails.open = true;
      codeInput.focus();
    }
  }

  function parseReceiverCode(code) {
    const match = /^([12345])-(\d{1,3})-(\d{1,2})(?:-([12468])(?:-([rz])(a)?(m)?(?:i([248]))?(?:g(16|32|64))?)?)?$/i.exec(code);
    const block = Number(match?.[4] || 8);
    const useBalanced = match?.[4] || ["hd1", "hd2", "hd4", "hd6"].includes(config.profileName);
    const profile = block !== 8 ? `hd${block}` : (useBalanced ? "balanced" : config.profileName);
    if (!match || (match[7] && (match[1] !== "5" || block !== 1)) || ((match[8] || match[9]) && !supportsRS(+match[1], block)) || +match[2] < 1 || +match[2] > topTuningFps(profile) || +match[3] < 15 || +match[3] > 65) return null;
    return {
      profile, mode: "fountain", bpc: +match[1], fps: +match[2], redundancy_pct: +match[3],
      codec: ({ r: "rs", z: "zones" })[match[5]?.toLowerCase()] || "fountain",
      align_segments: !!match[6], rgb545: !!match[7], interleave: +(match[8] || 1), rs_rows: +(match[9] || 0),
    };
  }

  codeForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (state.tuning || state.running || runtimeOptions.senderPc) return;
    const code = codeInput.value.trim().toLowerCase();
    const settings = parseReceiverCode(code);
    if (!settings) {
      offlineStatus.textContent = "Check the code and display refresh rate.";
      renderPresets(null);
      return;
    }
    applySenderPcSettings(settings);
    useManualSettings();
    codes = [code, ...codes.filter(c => c !== code)].slice(0, 5);
    try { localStorage.setItem(codeKey, JSON.stringify(codes)); } catch {}
    renderPresets(null);
    codeDetails.open = false;
    offlineStatus.textContent = `${rgb545.checked ? "14-bit RGB" : settings.bpc + " bpc"} · ${settings.fps} fps · ${settings.redundancy_pct}% · ${config.blockSize} px`;
  });

  async function findBestSettings() {
    const pc = runtimeOptions.senderPc;
    if (!pc || state.running || state.tuning) return;
    if (!Number.isInteger(pc.redundancy_pct)) {
      senderPcInfo.textContent = "Restart the updated receiver and reload Send to measure redundancy.";
      return;
    }
    const results = [];
    let best = null;
    const start = performance.now();
    const full = !sweepRange.hidden && sweepRange.value === "full";
    const deadline = start + (full ? 235000 : 58000);
    const { cancelled, error } = await trialSession(async () => {
      const remaining = () => (deadline - performance.now()) / 1000;
      // Measure on the fullscreen display, which may have changed since load.
      config.detectedHz = await detectRefreshRate(24);
      const shortlist = [];
      const measure = async (item, seconds, probe, until) => {
        senderPcInfo.textContent = `${probe ? "Measuring" : "Verifying"} ${item.bpc} bpc · ${item.fps} fps · ${item.redundancy_pct}%`;
        tuneDetails.hidden = false;
        tuneDetails.open = true;
        const result = await measurePass(item, seconds, probe, until);
        results.push(result);
        renderTuneResults(results, best ? tuneKey(best) : "");
        return result;
      };

      // Full probes every grid within budget, even after a fast pass.
      // Keep time for real validation files. Probes alone can never win.
      const candidates = full ? fullTuningCandidates(topTuningFps()) : tuningCandidates();
      const probeDeadline = start + (full ? 165000 : 25500);
      for (const { ceilingKbps, ...candidate } of candidates) {
        if (!state.tuning) return;
        const skip = full ? performance.now() + 3500 >= probeDeadline
          : remaining() < 36 || (shortlist.length && ceilingKbps <= shortlist[0].estimate);
        if (skip) {
          results.push({ ...candidate, ok: false, skipped: true });
          continue;
        }
        const probe = await measure({ ...candidate, redundancy_pct: 75 }, 3, true,
          Math.min(probeDeadline, performance.now() + 10500));
        if (!probe.ok) continue;
        // One missed image on a short probe can move the estimated loss
        // by several points. Reserve two more frame slots until a longer
        // pass confirms the lower budget.
        const uncertainty = 200 / probe.sample_frames;
        const extra = Math.max(probe.recommended,
          5 * Math.ceil((10 + probe.loss_pct + uncertainty) / 5));
        if (full && extra > 65) continue;
        const estimate = probe.kbps * 175 / (100 + extra);
        // A 3 s probe can take longer when drawing or capture falls behind
        // the display clock. Size the sustained trial at the observed pace.
        shortlist.push({ ...candidate, redundancy_pct: extra, estimate, probeSeconds: probe.seconds });
        shortlist.sort((a, b) => b.estimate - a.estimate);
      }

      if (!shortlist.length || !state.tuning) return;
      // Use two sustained passes when two paths are competitive. Otherwise
      // give the leader a longer run and reserve time to refine its margin.
      const leader = shortlist[0];
      const rival = shortlist[1];
      const close = rival && rival.estimate >= leader.estimate * 0.9;
      const validate = async ({ probeSeconds, ...setup }, seconds) => {
        const sample = await measure(setup, validationBudget(seconds, probeSeconds), false, deadline);
        if (sample.ok && sample.recommended > sample.redundancy_pct) {
          Object.assign(sample, { ok: false, reason: "low margin" });
        }
        if (sample.ok && (!best || sample.kbps > best.kbps)) best = sample;
        return sample;
      };
      if (full) {
        let verified = 0;
        for (const setup of shortlist) {
          if (!state.tuning || remaining() < 10 || verified === 5) break;
          const seconds = Math.min(20, (remaining() - 3) / Math.min(5 - verified, shortlist.length));
          const result = await validate(setup, Math.max(6, seconds));
          if (result.ok) verified++;
        }
        if (best) best.selected = true;
        return;
      }
      const firstSeconds = close ? (remaining() - 7) / 2 : Math.min(32, remaining() - 17);
      const first = await validate(leader, Math.max(10, firstSeconds));
      if (!state.tuning) return;
      if (remaining() >= 12) {
        let next;
        if (!first.ok) {
          // A shorter retry uses smaller matrices with more variable
          // overhead. Do not retry right at the previous measured limit.
          const extra = Math.max((first.recommended || 45) + 5, leader.redundancy_pct + 15);
          const safer = { ...leader, redundancy_pct: extra };
          const estimate = leader.estimate * (100 + leader.redundancy_pct) / (100 + extra);
          next = rival && rival.estimate > estimate ? rival : safer;
        } else if (rival && (close || rival.estimate > first.kbps)) {
          next = rival;
        } else if (first.recommended < leader.redundancy_pct) {
          next = { ...leader, redundancy_pct: first.recommended };
        } else if (performance.now() - start < 30000) {
          next = leader;
        }
        if (next) {
          const second = await validate(next, remaining() - 4);
          if (next === leader && !second.ok) best = null;
        }
      }
      if (performance.now() - start < 30000) best = null;
      if (best) best.selected = true;
    });
    await finishTuning(pc, results, best, cancelled, error);
  }

  // One trial with the sender PC's saved encoding and rate. Saves nothing.
  async function runTestFile() {
    const pc = runtimeOptions.senderPc;
    if (!pc || state.running || state.tuning) return;
    const candidate = { bpc: pc.bpc, fps: pc.fps || topTuningFps() };
    let result = null;
    const { cancelled, error } = await trialSession(async () => {
      senderPcInfo.textContent = `Testing ${candidate.bpc} bpc at ${candidate.fps} fps...`;
      result = await runTrial(candidate);
    });
    applySenderPcSettings(runtimeOptions.senderPc || pc);
    refreshSenderPcUi();
    senderPcInfo.textContent = error ? `Test file failed: ${error.message || error}`
      : cancelled || !result ? "Test file stopped"
      : result.ok ? `Test file: ${fmtRate(result.kbps)} at ${candidate.bpc} bpc · ${candidate.fps} fps`
      : `Test file failed: ${result.reason}`;
    setSettingsEnabled(true);
  }

  async function finishTuning(pc, results, best, cancelled, error = null) {
    if (cancelled || error || !best) {
      applySenderPcSettings(runtimeOptions.senderPc || pc);
      refreshSenderPcUi();
      renderTuneResults(results, "");
      senderPcInfo.textContent = error
        ? `Tuning failed: ${error.message || error}. The saved settings did not change.`
        : cancelled
        ? "Tuning stopped. The saved settings did not change."
        : "No reliable setting confirmed. Check the HDMI signal and try again.";
      setSettingsEnabled(true);
      return;
    }
    try {
      const updated = await senderPcRequest(`/api/sender-profiles/${pc.id}`, {
        method: "PUT",
        body: JSON.stringify({
          profile: best.profile, mode: "fountain", bpc: best.bpc, fps: best.fps, redundancy_pct: best.redundancy_pct,
          codec: best.codec || "fountain", rgb545: !!best.mixed, gpu: !!best.gpu,
          interleave: 1, rs_rows: 0, align_segments: false,
          tuned_at: Date.now() / 1000, tuned_kbps: best.kbps, tuning_json: results,
        }),
      });
      senderPcs = senderPcs.map((item) => (item.id === updated.id ? updated : item));
      runtimeOptions.senderPc = updated;
      applySenderPcSettings(updated);
      useManualSettings();
      refreshSenderPcUi();
    } catch (error) {
      senderPcInfo.textContent = `Best: ${best.bpc} bpc at ${best.fps} fps, but saving failed: ${error.message}`;
    }
    setSettingsEnabled(true);
  }

  senderPcSelect.addEventListener("change", () => {
    if (senderPcSelect.value === "__new") { openNewPcForm(); return; }
    selectSenderPc(senderPcById(senderPcSelect.value));
  });
  newPcForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = newPcName.value.trim();
    if (name) addThisPc(name);
  });
  document.getElementById("newPcCancel").addEventListener("click", closeNewPcForm);
  newPcForm.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.stopPropagation(); closeNewPcForm(); }
  });
  testFileBtn.addEventListener("click", () => {
    testFileBtn.classList.remove("primary");
    runTestFile();
  });
  tuneBtn.addEventListener("click", () => {
    tuneBtn.classList.remove("primary");
    if (state.tuning) {
      cancelTuning();
      return;
    }
    if (runtimeOptions.senderPc) findBestSettings();
    else findOfflineSettings();
  });
  [bpcSelect, protocolSelect, profileSelect, resolutionSelect, blockSizeSelect, codecSelect, alignSegments, rsRows, interleave, gpuRender, rgb545,
    fpsModeSelect, manualFpsInput, fountainRedundancyInput]
    .forEach((el) => el.addEventListener("change", scheduleSenderPcSave));

  // ── Init ───────────────────────────────
  loadSettings();
  const urlOptions = applyUrlParams();
  renderPresets(null);
  updateModeCallout();
  recalcDerived();
  bpcSelect.value = String(config.bpc);
  protocolSelect.value = config.protocol;
  profileSelect.value = config.profileName;
  resolutionSelect.value = `${config.width}x${config.height}`;
  blockSizeSelect.value = String(config.blockSize);
  fountainRedundancyInput.value = Math.max(0, Math.round(config.fountainRedundancy * 100) - 100);
  sequentialRedundancyInput.value = String(config.sequentialRedundancy);
  fpsModeSelect.value = config.fpsMode;
  manualFpsInput.value = config.manualFps;
  manualRow.style.display = config.fpsMode === "manual" ? "" : "none";
  refreshProtocolControls();
  canvas.width = config.width; canvas.height = config.height;
  imageData = ctx.createImageData(config.width, config.height);
  buf = new Uint32Array(imageData.data.buffer);
  state.vals = new Uint8Array(config.rows * config.cols * 3);
  validateConfig();
  updateDerivedStats(); updateChips();
  updateDebugTitle();
  if (runtimeOptions.debugTitle) {
    window.__senderDebug = () => ({
      segQueue: state.segQueue.slice(),
      interleave: state.depth,
      segHeaderOnly: state.segHeaderOnly,
      pacing: state.pacing && { ...state.pacing },
      pipeline: { workers: state.frameWorkers.filter(w => w.active).length, prepared: !!state.seg?.frames },
      seg: state.seg && {
        index: state.seg.index, seed: state.seg.seed, sent: state.seg.sent,
        target: state.seg.target, pass: state.seg.pass,
      },
      frame: state.frame,
      transfer: state.transfer && {
        hex: state.transfer.hex, segmentCount: state.transfer.segmentCount,
        segmentSize: state.transfer.segmentSize,
      },
      stream: state.stream && {
        totalSize: state.stream.totalSize, rootName: state.stream.rootName, fileCount: streamFileCount(),
      },
    });
  }

  restoreDisplayMode();
  loadSenderPcs(urlOptions);

  if (urlOptions.payloadUrl) {
    loadPayloadFromUrl(urlOptions.payloadUrl, urlOptions.payloadName)
      .then(() => {
        if (!urlOptions.autoStart) return;
        window.setTimeout(() => {
          if (!state.running && state.chunks.length) startSending();
        }, 300);
      })
      .catch((err) => {
        console.error("Auto payload load failed", err);
        configWarningEl.className = "side-note warn";
        configWarningEl.style.display = "";
        configWarningEl.textContent = `Auto payload load failed: ${err.message || err}`;
      });
  }
