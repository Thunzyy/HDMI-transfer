(() => {
  const STORAGE_KEY = "hdmi_transfer_history";
  const PREFS_KEY = "hdmi_transfer_history_filters";
  const DEFAULT_PREFS = {
    search: "",
    type: "all",
    status: "all",
    protocol: "all",
    origin: "all",
    range: "all",
    sort: "newest",
  };

  // Row action glyphs: each draws the action it triggers (save to disk, reveal folder, delete, remove from list).
  const svgIcon = (paths) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  const ICONS = {
    download: svgIcon('<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/>'),
    folder: svgIcon('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1"/><path d="M3 7v11a1 1 0 0 0 1 1h14.2a1.5 1.5 0 0 0 1.45-1.1L21.8 12a1 1 0 0 0-.97-1.26H7.6a1.5 1.5 0 0 0-1.44 1.08L3.4 19"/>'),
    trash: svgIcon('<path d="M4 7h16"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'),
    remove: svgIcon('<path d="M6 6l12 12"/><path d="M18 6L6 18"/>'),
  };
  const STATUS_BADGE = {
    "status-ok": "ui-badge-success",
    "status-fail": "ui-badge-danger",
    "status-missing": "ui-badge-warning",
    "status-disk": "ui-badge-accent",
  };

  const els = {
    tbody: document.getElementById("historyBody"),
    table: document.getElementById("historyTable"),
    emptyState: document.getElementById("emptyState"),
    emptyTitle: document.getElementById("emptyTitle"),
    emptySub: document.getElementById("emptySub"),
    countLabel: document.getElementById("countLabel"),
    noticeLabel: document.getElementById("noticeLabel"),
    resultsCopy: document.getElementById("resultsCopy"),
    refreshBtn: document.getElementById("refreshBtn"),
    clearBtn: document.getElementById("clearBtn"),
    clearFiltersBtn: document.getElementById("clearFiltersBtn"),
    searchInput: document.getElementById("searchInput"),
    typeFilter: document.getElementById("typeFilter"),
    statusFilter: document.getElementById("statusFilter"),
    protocolFilter: document.getElementById("protocolFilter"),
    originFilter: document.getElementById("originFilter"),
    rangeFilter: document.getElementById("rangeFilter"),
    sortSelect: document.getElementById("sortSelect"),
    statVisible: document.getElementById("statVisible"),
    statTotalLbl: document.getElementById("statTotalLbl"),
    statReceived: document.getElementById("statReceived"),
    statSent: document.getElementById("statSent"),
    selectAll: document.getElementById("selectAll"),
    bulkBar: document.getElementById("bulkBar"),
    bulkCount: document.getElementById("bulkCount"),
    bulkDownloadBtn: document.getElementById("bulkDownloadBtn"),
    bulkDeleteBtn: document.getElementById("bulkDeleteBtn"),
    filterTags: document.getElementById("filterTags"),
    confirmModal: document.getElementById("confirmModal"),
    confirmModalTitle: document.getElementById("confirmModalTitle"),
    confirmModalMessage: document.getElementById("confirmModalMessage"),
    confirmModalCancel: document.getElementById("confirmModalCancel"),
    confirmModalConfirm: document.getElementById("confirmModalConfirm"),
  };

  const tagMap = {
    search: ["tagSearch", "tagSearchText"],
    type: ["tagType", "tagTypeText"],
    status: ["tagStatus", "tagStatusText"],
    protocol: ["tagProtocol", "tagProtocolText"],
    origin: ["tagOrigin", "tagOriginText"],
    range: ["tagRange", "tagRangeText"],
  };

  let prefs = loadPrefs();
  let confirmState = null;
  let serverFiles = [];
  let serverHistory = [];
  let serverHistoryAvailable = false;
  let serverFilesRequest = null;
  let mergedItems = [];
  let viewItems = [];

  function loadPrefs() {
    try {
      return { ...DEFAULT_PREFS, ...(JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {}) };
    } catch {
      return { ...DEFAULT_PREFS };
    }
  }

  function savePrefs() {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  }

  function getHistory() {
    try {
      const items = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
      return Array.isArray(items) ? items : [];
    } catch {
      return [];
    }
  }

  function setHistory(items) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
  }

  function formatSize(bytes) {
    if (bytes == null) return "--";
    const value = Number(bytes);
    if (!Number.isFinite(value)) return "--";
    if (value < 1024) return value + " B";
    if (value < 1048576) return (value / 1024).toFixed(1) + " KB";
    if (value < 1073741824) return (value / 1048576).toFixed(2) + " MB";
    return (value / 1073741824).toFixed(2) + " GB";
  }

  function formatDuration(seconds) {
    if (seconds == null) return "--";
    const value = Number(seconds);
    if (!Number.isFinite(value)) return "--";
    if (value < 60) return value.toFixed(1) + "s";
    return Math.floor(value / 60) + "m " + Math.round(value % 60) + "s";
  }

  function formatSpeed(bytesPerSecond) {
    if (bytesPerSecond == null) return "--";
    const value = Number(bytesPerSecond);
    if (!Number.isFinite(value)) return "--";
    if (value < 1024) return value.toFixed(0) + " B/s";
    if (value < 1048576) return (value / 1024).toFixed(1) + " KB/s";
    return (value / 1048576).toFixed(2) + " MB/s";
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function setNotice(message, isError = false) {
    els.noticeLabel.textContent = message || "";
    els.noticeLabel.className = "sub" + (isError ? " error" : "");
  }

  function parseJsonSafe(response) {
    return response.json().catch(() => ({}));
  }

  function normalizeProtocol(value) {
    const normalized = String(value || "").trim().toLowerCase();
    return normalized || "unknown";
  }

  function protocolLabel(value) {
    const normalized = normalizeProtocol(value);
    if (normalized === "fountain") return "Fountain";
    if (normalized === "sequential") return "Sequential";
    if (normalized === "disk") return "Disk import";
    if (normalized === "unknown") return "Unknown";
    return normalized.charAt(0).toUpperCase() + normalized.slice(1);
  }

  function typeLabel(value) {
    return value === "sent" ? "Sent" : "Received";
  }

  function statusInfo(item) {
    if (item.type === "received" && item.fileExists === false) return { key: "missing", label: "Missing", className: "status-missing" };
    if (item.imported && item.success == null) return { key: "on_disk", label: "On disk", className: "status-disk" };
    if (item.success) return { key: "ok", label: "OK", className: "status-ok" };
    return { key: "failed", label: "Failed", className: "status-fail" };
  }

  function originKey(item) {
    return item.imported ? "disk" : "history";
  }

  function originLabel(item) {
    return originKey(item) === "disk" ? "Receiver disk" : "History log";
  }

  function locationFor(item) {
    if (item.systemPath) return item.systemPath;
    if (item.type === "sent") return "Browser-selected source file (path unavailable)";
    if (item.type === "received" && item.filename) {
      return item.fileExists === false ? "Missing from receiver output directory" : "Receiver output path unavailable";
    }
    return "--";
  }

  // The File column already names the file: the Location column shows its folder.
  function folderFor(item) {
    const path = locationFor(item);
    if (!item.systemPath || item.isFolder) return path;
    const cut = Math.max(path.lastIndexOf("\\"), path.lastIndexOf("/"));
    return cut > 0 ? path.slice(0, cut) : path;
  }

  // A badge only for the states that need attention; a normal row carries none.
  const ALERT_STATUSES = new Set(["missing", "failed"]);

  function periodCutoff(range) {
    const now = Date.now();
    if (range === "24h") return now - 24 * 60 * 60 * 1000;
    if (range === "7d") return now - 7 * 24 * 60 * 60 * 1000;
    if (range === "30d") return now - 30 * 24 * 60 * 60 * 1000;
    return null;
  }

  function inRange(item, range) {
    const cutoff = periodCutoff(range);
    return cutoff == null || Number(item.timestamp || 0) >= cutoff;
  }

  function matchesSearch(item, query) {
    if (!query) return true;
    const haystack = [
      item.filename,
      item.systemPath,
      locationFor(item),
      item.type,
      originLabel(item),
      protocolLabel(item.protocol),
      statusInfo(item).label,
    ].join(" ").toLowerCase();
    return haystack.includes(query.toLowerCase());
  }

  function sortItems(items) {
    const sorted = [...items];
    sorted.sort((left, right) => {
      const lt = Number(left.timestamp || 0);
      const rt = Number(right.timestamp || 0);
      if (prefs.sort === "oldest") return lt - rt;
      if (prefs.sort === "name_asc") return String(left.filename || "").localeCompare(String(right.filename || "")) || (rt - lt);
      if (prefs.sort === "name_desc") return String(right.filename || "").localeCompare(String(left.filename || "")) || (rt - lt);
      if (prefs.sort === "size_desc") return Number(right.size || 0) - Number(left.size || 0) || (rt - lt);
      if (prefs.sort === "speed_desc") return Number(right.speed || 0) - Number(left.speed || 0) || (rt - lt);
      if (prefs.sort === "duration_desc") return Number(right.duration || 0) - Number(left.duration || 0) || (rt - lt);
      if (prefs.sort === "status") return statusInfo(left).key.localeCompare(statusInfo(right).key) || (rt - lt);
      return rt - lt;
    });
    return sorted;
  }

  function findLocalHistoryIndex(item, items) {
    if (Number.isInteger(item.localIndex)) {
      const candidate = items[item.localIndex];
      if (candidate && candidate.timestamp === item.timestamp && candidate.filename === item.filename && candidate.type === item.type) {
        return item.localIndex;
      }
    }
    return items.findIndex((entry) => entry.timestamp === item.timestamp && entry.filename === item.filename && entry.type === item.type);
  }

  function buildItems() {
    const localItems = getHistory();
    const filesByName = new Map(serverFiles.map((file) => [file.filename, file]));
    const seenNames = new Set();
    // Receptions are recorded by the receiver in SQLite; the browser log only keeps sent entries
    // (and received ones while the receiver history is unreachable).
    const recorded = serverHistory.map((item) => {
      const disk = item.filename ? filesByName.get(item.filename) : null;
      if (disk) seenNames.add(disk.filename);
      return {
        ...item,
        imported: false,
        historyId: item.id,
        localIndex: null,
        size: item.size != null ? item.size : (disk ? disk.size : null),
        systemPath: item.systemPath || (disk ? disk.system_path : ""),
        fileExists: Boolean(disk),
        isFolder: disk ? Boolean(disk.is_dir) : Boolean(item.is_folder),
      };
    });
    const localOnly = localItems
      .map((item, localIndex) => ({ item, localIndex }))
      .filter(({ item }) => !(serverHistoryAvailable && item.type === "received"));
    const merged = recorded.concat(localOnly.map(({ item, localIndex }) => {
      const disk = item.type === "received" && item.filename ? filesByName.get(item.filename) : null;
      if (disk) seenNames.add(disk.filename);
      return {
        ...item,
        imported: false,
        localIndex,
        size: item.size != null ? item.size : (disk ? disk.size : null),
        systemPath: item.systemPath || (disk ? disk.system_path : ""),
        fileExists: item.type === "received" && item.filename ? Boolean(disk) : item.fileExists,
        isFolder: Boolean(disk && disk.is_dir),
        timestamp: item.timestamp != null ? item.timestamp : (disk ? disk.modified_ms : Date.now()),
      };
    }));

    for (const file of serverFiles) {
      if (seenNames.has(file.filename)) continue;
      merged.push({
        type: "received",
        filename: file.filename,
        size: file.size,
        duration: null,
        speed: null,
        success: null,
        timestamp: file.modified_ms,
        protocol: "disk",
        systemPath: file.system_path,
        fileExists: true,
        isFolder: Boolean(file.is_dir),
        imported: true,
        localIndex: null,
      });
    }
    return merged;
  }

  function filteredItems(items) {
    return sortItems(items.filter((item) => {
      const protocol = normalizeProtocol(item.protocol);
      const protocolGroup = (protocol === "fountain" || protocol === "sequential" || protocol === "disk") ? protocol : "other";
      if (prefs.type !== "all" && item.type !== prefs.type) return false;
      if (prefs.status !== "all" && statusInfo(item).key !== prefs.status) return false;
      if (prefs.protocol !== "all" && protocolGroup !== prefs.protocol) return false;
      if (prefs.origin !== "all" && originKey(item) !== prefs.origin) return false;
      if (!inRange(item, prefs.range)) return false;
      if (!matchesSearch(item, prefs.search.trim())) return false;
      return true;
    }));
  }

  function updateStats() {
    const filtered = viewItems.length !== mergedItems.length;
    els.statVisible.textContent = String(viewItems.length);
    els.statTotalLbl.textContent = filtered ? "of " + mergedItems.length : "total";
    els.statReceived.textContent = String(viewItems.filter((item) => item.type === "received").length);
    els.statSent.textContent = String(viewItems.filter((item) => item.type === "sent").length);
  }

  function setTag(key, value) {
    const [tagId, textId] = tagMap[key];
    const tag = document.getElementById(tagId);
    const text = document.getElementById(textId);
    if (!value) {
      tag.classList.remove("visible");
      text.textContent = "";
      return;
    }
    text.textContent = value;
    tag.classList.add("visible");
  }

  function renderFilterTags() {
    setTag("search", prefs.search.trim() ? 'Search: "' + prefs.search.trim() + '"' : "");
    setTag("type", prefs.type !== "all" ? "Type: " + typeLabel(prefs.type) : "");
    setTag("status", prefs.status !== "all" ? "Status: " + prefs.status.replace("_", " ") : "");
    setTag("protocol", prefs.protocol !== "all" ? "Protocol: " + protocolLabel(prefs.protocol) : "");
    setTag("origin", prefs.origin !== "all" ? "Source: " + (prefs.origin === "disk" ? "Receiver disk" : "History log") : "");
    setTag("range", prefs.range !== "all" ? "Period: " + els.rangeFilter.selectedOptions[0].textContent : "");
    els.clearFiltersBtn.hidden = !document.querySelector("#filterTags .filter-tag.visible");
  }

  // Only says something when filters hide items: the counters above say the rest.
  function renderResultsText() {
    els.resultsCopy.innerHTML = viewItems.length === mergedItems.length
      ? ""
      : "Showing <strong>" + viewItems.length + "</strong> of <strong>" + mergedItems.length + "</strong> items.";
  }

  function renderEmptyState() {
    if (mergedItems.length === 0) {
      els.emptyTitle.textContent = "No history yet";
      els.emptySub.textContent = "Completed transfers and receiver output files will appear here.";
      return;
    }
    els.emptyTitle.textContent = "No results for current filters";
    els.emptySub.textContent = "Change the search or the filters.";
  }

  // Selection survives re-renders and filtering; keys identify an item, not a row index.
  const selected = new Set();

  function itemKey(item) {
    if (Number.isInteger(item.historyId)) return "h" + item.historyId;
    if (Number.isInteger(item.localIndex)) return "l" + item.localIndex + ":" + (item.timestamp || 0);
    return "f" + (item.filename || "") + ":" + (item.timestamp || 0);
  }

  function canDownloadItem(item) {
    return item.type === "received" && Boolean(item.filename) && item.fileExists !== false;
  }

  // One download per file, spaced out: browsers drop clicks that arrive together
  // (Chrome asks once to allow several downloads from this page).
  async function downloadSelected() {
    // Two history rows can point to the same file on disk: fetch it once.
    const seen = new Set();
    const items = selectedItems().filter(canDownloadItem)
      .filter((item) => !seen.has(item.filename) && seen.add(item.filename));
    els.bulkDownloadBtn.disabled = true;
    for (const [i, item] of items.entries()) {
      const link = document.createElement("a");
      link.href = "/api/receive/download/" + encodeURIComponent(item.filename);
      link.download = item.filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      if (i < items.length - 1) await new Promise((resolve) => setTimeout(resolve, 400));
    }
    els.bulkDownloadBtn.disabled = false;
    setNotice(items.length + " download" + (items.length === 1 ? "" : "s") + " started.");
  }

  function selectedItems() {
    return viewItems.filter((item) => selected.has(itemKey(item)));
  }

  function renderSelection() {
    const visibleKeys = new Set(viewItems.map(itemKey));
    for (const key of [...selected]) if (!visibleKeys.has(key)) selected.delete(key);
    const count = selected.size;
    els.selectAll.checked = count > 0 && count === viewItems.length;
    els.selectAll.indeterminate = count > 0 && count < viewItems.length;
    els.selectAll.disabled = viewItems.length === 0;
    els.bulkBar.hidden = count === 0;
    els.bulkCount.innerHTML = "<strong>" + count + "</strong> selected";
    const downloads = selectedItems().filter(canDownloadItem).length;
    els.bulkDownloadBtn.disabled = downloads === 0;
    els.bulkDownloadBtn.textContent = downloads && downloads !== count ? "Download " + downloads : "Download";
    els.bulkDownloadBtn.title = downloads === count ? "" : "Only files still on the receiver disk can be downloaded";
    for (const row of els.tbody.rows) {
      const isSelected = selected.has(row.dataset.key);
      row.classList.toggle("is-selected", isSelected);
      const box = row.querySelector("input[data-select]");
      if (box) box.checked = isSelected;
    }
  }

  function renderRows() {
    els.tbody.innerHTML = "";
    for (const [index, item] of viewItems.entries()) {
      const date = new Date(Number(item.timestamp || 0));
      const dateText = Number.isFinite(date.getTime())
        ? date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })
          + " " + date.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hour12: false })
        : "--";
      const status = statusInfo(item);
      const typeClass = item.type === "sent" ? "tag-sent" : "tag-received";
      const canDeleteFile = item.type === "received" && Boolean(item.filename) && item.fileExists !== false;
      const canOpenLocation = item.type === "received" && Boolean(item.filename) && Boolean(item.systemPath);
      // A received folder can be revealed and deleted, not downloaded as one file.
      const canDownload = canDeleteFile && !item.isFolder;
      const deleteLabel = canDeleteFile ? (item.isFolder ? "Delete folder" : "Delete file") : "Delete entry";
      const downloadUrl = item.filename ? "/api/receive/download/" + encodeURIComponent(item.filename) : "";
      const fileLabel = escapeHtml(item.filename || "entry");
      const actionButtons = [];
      if (canDownload) {
        actionButtons.push(`<a class="icon-btn" href="${downloadUrl}" download data-tooltip="Download" aria-label="Download ${fileLabel}">${ICONS.download}</a>`);
      }
      if (canOpenLocation) {
        actionButtons.push(`<button class="icon-btn" data-action="open" data-index="${index}" type="button" data-tooltip="Open location" aria-label="Open location of ${fileLabel}">${ICONS.folder}</button>`);
      }
      if (item.transfer_id && Number.isInteger(item.historyId)) {
        actionButtons.push(`<button class="ui-btn" data-action="receive-again" data-index="${index}" type="button" aria-label="Receive again: ${fileLabel}">Receive again</button>`);
      }
      actionButtons.push(`<button class="icon-btn is-danger" data-action="delete" data-index="${index}" type="button" data-tooltip="${escapeHtml(deleteLabel)}" aria-label="${escapeHtml(deleteLabel)}: ${fileLabel}">${canDeleteFile ? ICONS.trash : ICONS.remove}</button>`);

      const row = document.createElement("tr");
      row.dataset.key = itemKey(item);
      row.innerHTML = `
        <td class="select-col"><input type="checkbox" data-select aria-label="Select ${fileLabel}"/></td>
        <td class="date-cell">${escapeHtml(dateText)}</td>
        <td>
          <div class="type-cell"><span class="type-dot ${typeClass}" aria-hidden="true"></span>${escapeHtml(typeLabel(item.type))}</div>
        </td>
        <td class="file-cell">
          <div class="cell-primary">${escapeHtml(item.filename || "--")}</div>
          ${normalizeProtocol(item.protocol) === "disk" ? "" : `<div class="cell-sub">${escapeHtml(protocolLabel(item.protocol))}</div>`}
        </td>
        <td class="path-cell"><div class="path-text${item.systemPath ? "" : " dim"}" title="${escapeHtml(locationFor(item))}"><span dir="ltr">${escapeHtml(folderFor(item))}</span></div></td>
        <td>${formatSize(item.size)}</td>
        <td>${formatDuration(item.duration)}</td>
        <td>${formatSpeed(item.speed)}</td>
        <td>${ALERT_STATUSES.has(status.key) ? `<span class="ui-badge ${STATUS_BADGE[status.className] || ""} ${status.className}">${escapeHtml(status.label)}</span>` : ""}</td>
        <td class="actions-col">
          <div class="row-actions">
            ${actionButtons.join("")}
          </div>
        </td>
      `;
      els.tbody.appendChild(row);
    }
  }

  function syncControls() {
    els.searchInput.value = prefs.search;
    els.typeFilter.value = prefs.type;
    els.statusFilter.value = prefs.status;
    els.protocolFilter.value = prefs.protocol;
    els.originFilter.value = prefs.origin;
    els.rangeFilter.value = prefs.range;
    els.sortSelect.value = prefs.sort;
  }

  function render() {
    mergedItems = buildItems();
    viewItems = filteredItems(mergedItems);
    updateStats();
    renderFilterTags();
    renderResultsText();
    renderEmptyState();
    els.countLabel.textContent = mergedItems.length === 0 ? "No transfers recorded yet" : "";

    if (viewItems.length === 0) {
      els.table.style.display = "none";
      els.emptyState.style.display = "";
      els.tbody.innerHTML = "";
      renderSelection();
      return;
    }

    els.table.style.display = "";
    els.emptyState.style.display = "none";
    // Columns with no value in any shown row only repeat "--": hide them.
    els.table.classList.toggle("no-duration", !viewItems.some((item) => Number.isFinite(Number(item.duration)) && item.duration != null));
    els.table.classList.toggle("no-status", !viewItems.some((item) => ALERT_STATUSES.has(statusInfo(item).key)));
    els.table.classList.toggle("no-speed", !viewItems.some((item) => Number.isFinite(Number(item.speed)) && item.speed != null));
    renderRows();
    renderSelection();
  }

  function applyControlChange() {
    prefs = {
      search: els.searchInput.value,
      type: els.typeFilter.value,
      status: els.statusFilter.value,
      protocol: els.protocolFilter.value,
      origin: els.originFilter.value,
      range: els.rangeFilter.value,
      sort: els.sortSelect.value,
    };
    savePrefs();
    render();
  }

  function clearFilters() {
    prefs = { ...DEFAULT_PREFS, sort: prefs.sort };
    savePrefs();
    syncControls();
    render();
  }

  function closeConfirmModal(confirmed) {
    if (!confirmState) return;
    const { resolve, previousFocus } = confirmState;
    confirmState = null;
    els.confirmModal.classList.add("hidden");
    els.confirmModal.setAttribute("aria-hidden", "true");
    els.confirmModalConfirm.textContent = "Confirm";
    els.confirmModalTitle.textContent = "Confirm action";
    els.confirmModalMessage.textContent = "";
    if (previousFocus && typeof previousFocus.focus === "function") previousFocus.focus();
    resolve(Boolean(confirmed));
  }

  function showConfirmModal({ title, message, confirmLabel }) {
    if (confirmState) closeConfirmModal(false);
    els.confirmModalTitle.textContent = title;
    els.confirmModalMessage.textContent = message;
    els.confirmModalConfirm.textContent = confirmLabel || "Confirm";
    els.confirmModal.classList.remove("hidden");
    els.confirmModal.setAttribute("aria-hidden", "false");
    return new Promise((resolve) => {
      confirmState = { resolve, previousFocus: document.activeElement };
      window.requestAnimationFrame(() => els.confirmModalConfirm.focus());
    });
  }

  function fetchList(url) {
    return fetch(url, { cache: "no-store" }).then(async (response) => {
      if (!response.ok) return null;
      const data = await parseJsonSafe(response);
      return Array.isArray(data) ? data : null;
    }).catch(() => null);
  }

  async function refreshServerFiles({ silent = false } = {}) {
    if (!serverFilesRequest) {
      serverFilesRequest = Promise.all([fetchList("/api/receive/files"), fetchList("/api/history")])
        .finally(() => { serverFilesRequest = null; });
    }
    const [files, history] = await serverFilesRequest;
    if (files == null && !silent) setNotice("Unable to refresh receiver files.", true);
    serverFiles = files || [];
    serverHistoryAvailable = history != null;
    serverHistory = history || [];
    render();
  }

  // One-time move of receptions logged in this browser by older versions into the receiver database.
  async function migrateLocalReceived() {
    const received = getHistory().filter((item) => item && item.type === "received");
    if (received.length === 0) return;
    try {
      const response = await fetch("/api/history/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ entries: received }),
      });
      if (!response.ok) return;
    } catch {
      return;
    }
    setHistory(getHistory().filter((item) => !(item && item.type === "received")));
  }

  // Deletes one item (file on disk, server history row, browser log entry).
  // Returns an error message, or "" when it worked. Does not refresh the list.
  async function removeItem(item) {
    const canDeleteFile = item.type === "received" && Boolean(item.filename) && item.fileExists !== false;
    if (canDeleteFile) {
      const response = await fetch("/api/receive/file/" + encodeURIComponent(item.filename), { method: "DELETE" });
      if (!response.ok && response.status !== 404) {
        const data = await parseJsonSafe(response);
        return data.error || "Unable to delete the receiver file.";
      }
    }
    if (Number.isInteger(item.historyId)) {
      const response = await fetch("/api/history/" + item.historyId, { method: "DELETE" });
      if (!response.ok && response.status !== 404) return "Unable to remove the history entry.";
    }
    if (Number.isInteger(item.localIndex)) {
      const localItems = getHistory();
      const localIndex = findLocalHistoryIndex(item, localItems);
      if (localIndex >= 0) {
        localItems.splice(localIndex, 1);
        setHistory(localItems);
      }
    }
    return "";
  }

  async function deleteSelected() {
    const items = selectedItems();
    if (!items.length) return;
    const onDisk = items.filter((item) => item.type === "received" && Boolean(item.filename) && item.fileExists !== false);
    const folders = onDisk.filter((item) => item.isFolder).length;
    const files = onDisk.length - folders;
    const entries = items.length - onDisk.length;
    const parts = [];
    if (files) parts.push(files + " file" + (files === 1 ? "" : "s") + " from the receiver disk");
    if (folders) parts.push(folders + " folder" + (folders === 1 ? "" : "s") + " and everything in them from the receiver disk");
    if (entries) parts.push(entries + " history entr" + (entries === 1 ? "y" : "ies"));
    const confirmed = await showConfirmModal({
      title: "Delete " + items.length + " item" + (items.length === 1 ? "" : "s"),
      message: "Delete " + parts.join(" and ") + "? This cannot be undone.",
      confirmLabel: "Delete " + items.length,
    });
    if (!confirmed) return;
    els.bulkDeleteBtn.disabled = true;
    // Local log entries are removed by matching, so later indexes stay valid
    // when an earlier one goes: newest local entries first keeps it simple.
    const ordered = [...items].sort((a, b) => (b.localIndex ?? -1) - (a.localIndex ?? -1));
    let failed = 0;
    let lastError = "";
    for (const item of ordered) {
      const error = await removeItem(item);
      if (error) { failed += 1; lastError = error; } else { selected.delete(itemKey(item)); }
    }
    els.bulkDeleteBtn.disabled = false;
    await refreshServerFiles({ silent: true });
    const done = items.length - failed;
    setNotice(failed
      ? done + " deleted, " + failed + " failed: " + lastError
      : done + " item" + (done === 1 ? "" : "s") + " deleted.", failed > 0);
  }

  async function deleteEntry(index) {
    const item = viewItems[index];
    if (!item) return;
    const canDeleteFile = item.type === "received" && Boolean(item.filename) && item.fileExists !== false;
    const hasLocalEntry = Number.isInteger(item.localIndex);
    const hasHistoryEntry = Number.isInteger(item.historyId);
    const label = item.filename || "this entry";
    const what = item.isFolder ? `the folder "${label}" and everything in it` : `"${label}"`;
    const confirmed = await showConfirmModal({
      title: canDeleteFile ? (item.isFolder ? "Delete receiver folder" : "Delete receiver file") : "Remove history entry",
      message: canDeleteFile
        ? (hasLocalEntry || hasHistoryEntry
          ? `Delete ${what} from disk and remove it from the history?`
          : `Delete ${what} from the receiver output directory?`)
        : `Remove "${label}" from the history list?`,
      confirmLabel: canDeleteFile ? (item.isFolder ? "Delete folder" : "Delete file") : "Remove entry",
    });
    if (!confirmed) return;

    const error = await removeItem(item);
    if (error) {
      setNotice(error, true);
      return;
    }
    selected.delete(itemKey(item));

    if (canDeleteFile) {
      await refreshServerFiles({ silent: true });
      setNotice(item.isFolder ? "Receiver folder deleted." : "Receiver file deleted.");
      return;
    }

    await refreshServerFiles({ silent: true });
    setNotice("History entry removed.");
  }

  async function openLocation(index) {
    const item = viewItems[index];
    if (!item || item.type !== "received" || !item.filename) return;
    const response = await fetch("/api/receive/file/" + encodeURIComponent(item.filename) + "/reveal", { method: "POST" });
    const data = await parseJsonSafe(response);
    if (!response.ok) {
      setNotice(data.error || "Unable to open the file location.", true);
      return;
    }
    setNotice(data.opened === "directory" ? "Output folder opened." : "File location opened.");
  }

  async function receiveAgain(index) {
    const item = viewItems[index];
    if (!item || !item.transfer_id || !Number.isInteger(item.historyId)) return;
    const response = await fetch("/api/history/" + item.historyId + "/receive-again", { method: "POST" }).catch(() => null);
    const data = response ? await parseJsonSafe(response) : {};
    if (!response || !response.ok) {
      setNotice(data.error || "Unable to prepare this transfer to be received again.", true);
      return;
    }
    await refreshServerFiles({ silent: true });
    setNotice("Ready to receive \"" + (item.filename || "this transfer") + "\" again.");
  }

  els.refreshBtn.addEventListener("click", () => {
    setNotice("Refreshing receiver files...");
    refreshServerFiles().then(() => setNotice("History refreshed."));
  });
  els.clearBtn.addEventListener("click", () => {
    showConfirmModal({
      title: "Clear history",
      message: "Clear the transfer history log? Files on disk will not be deleted.",
      confirmLabel: "Clear log",
    }).then(async (confirmed) => {
      if (!confirmed) return;
      const response = await fetch("/api/history", { method: "DELETE" }).catch(() => null);
      localStorage.removeItem(STORAGE_KEY);
      await refreshServerFiles({ silent: true });
      const ok = Boolean(response && response.ok);
      setNotice(ok ? "History cleared." : "Browser log cleared; receiver history unavailable.", !ok);
    });
  });
  els.clearFiltersBtn.addEventListener("click", clearFilters);
  [els.searchInput, els.typeFilter, els.statusFilter, els.protocolFilter, els.originFilter, els.rangeFilter, els.sortSelect]
    .forEach((control) => control.addEventListener(control === els.searchInput ? "input" : "change", applyControlChange));

  els.filterTags.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-clear]");
    if (!button) return;
    const key = button.dataset.clear;
    if (key === "search") prefs.search = "";
    if (key === "type") prefs.type = "all";
    if (key === "status") prefs.status = "all";
    if (key === "protocol") prefs.protocol = "all";
    if (key === "origin") prefs.origin = "all";
    if (key === "range") prefs.range = "all";
    savePrefs();
    syncControls();
    render();
  });

  els.tbody.addEventListener("change", (event) => {
    const box = event.target.closest("input[data-select]");
    if (!box) return;
    const key = box.closest("tr").dataset.key;
    if (box.checked) selected.add(key); else selected.delete(key);
    renderSelection();
  });
  els.selectAll.addEventListener("change", () => {
    if (els.selectAll.checked) viewItems.forEach((item) => selected.add(itemKey(item)));
    else selected.clear();
    renderSelection();
  });
  els.bulkDownloadBtn.addEventListener("click", downloadSelected);
  els.bulkDeleteBtn.addEventListener("click", deleteSelected);

  els.tbody.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const index = Number(button.dataset.index);
    if (!Number.isInteger(index)) return;
    if (button.dataset.action === "open") return void openLocation(index);
    if (button.dataset.action === "receive-again") return void receiveAgain(index);
    if (button.dataset.action === "delete") deleteEntry(index);
  });

  els.confirmModalCancel.addEventListener("click", () => closeConfirmModal(false));
  els.confirmModalConfirm.addEventListener("click", () => closeConfirmModal(true));
  els.confirmModal.addEventListener("click", (event) => {
    if (event.target === els.confirmModal) closeConfirmModal(false);
  });

  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && confirmState) {
      event.preventDefault();
      closeConfirmModal(false);
    }
  });
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === PREFS_KEY) {
      prefs = loadPrefs();
      syncControls();
      render();
    }
  });
  window.addEventListener("focus", () => {
    refreshServerFiles({ silent: true });
  });

  syncControls();
  render();
  migrateLocalReceived().finally(() => refreshServerFiles({ silent: true }));
  window.setInterval(() => {
    if (document.visibilityState !== "visible") return;
    refreshServerFiles({ silent: true });
  }, 5000);
})();
