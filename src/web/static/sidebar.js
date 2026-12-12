(() => {
  const sidebar = document.getElementById("sidebar");
  const head = document.createElement("div");
  head.className = "sidebar-head";
  head.innerHTML = '<button class="icon-btn" id="toggleLeftPanel" type="button" aria-controls="sidebar" aria-expanded="true" data-float-tip="Hide sidebar" aria-label="Hide sidebar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/></svg></button>';
  sidebar.prepend(head);
  const button = head.querySelector("button");
  const desktop = matchMedia("(min-width: 761px)");
  const key = "hdmi_transfer_sidebar_collapsed";
  let collapsed = false;
  try {
    const saved = localStorage.getItem(key);
    collapsed = saved === null
      ? Boolean(JSON.parse(localStorage.getItem("hdmi_transfer_receive_layout"))?.leftCollapsed)
      : saved === "true";
  } catch {}

  function render() {
    const compact = desktop.matches && collapsed;
    document.body.classList.toggle("left-collapsed", compact);
    button.setAttribute("aria-expanded", String(!compact));
    button.dataset.floatTip = compact ? "Show sidebar" : "Hide sidebar";
    button.setAttribute("aria-label", button.dataset.floatTip);
    document.dispatchEvent(new Event("sidebarresize"));
  }

  button.addEventListener("click", () => {
    collapsed = !collapsed;
    try { localStorage.setItem(key, String(collapsed)); } catch {}
    render();
  });
  desktop.addEventListener("change", render);
  render();
})();
