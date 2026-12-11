// Help bubbles (.help-tip > .help-bubble) and short tips ([data-float-tip], and the
// nav links of a collapsed sidebar) are placed with fixed positioning, so a
// scrolling side panel never clips them, and they are kept inside the window.
(() => {
  const GAP = 8;
  const MARGIN = 8;
  const tip = document.createElement("div");
  tip.className = "float-tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.appendChild(tip);

  function place(box, anchor) {
    const a = anchor.getBoundingClientRect();
    const w = box.offsetWidth;
    const h = box.offsetHeight;
    let left = a.right + GAP;
    if (left + w > innerWidth - MARGIN) left = a.left - GAP - w;
    if (left < MARGIN) left = Math.min(Math.max(MARGIN, a.left + a.width / 2 - w / 2), innerWidth - MARGIN - w);
    let top = a.top + a.height / 2 - h / 2;
    top = Math.min(Math.max(MARGIN, top), innerHeight - MARGIN - h);
    box.style.left = Math.round(left) + "px";
    box.style.top = Math.round(top) + "px";
  }

  function tipText(el) {
    if (el.dataset.floatTip) return el.dataset.floatTip;
    if (el.matches(".nav a") && document.body.classList.contains("left-collapsed")) return el.textContent.trim();
    return "";
  }

  function show(el) {
    if (el.classList.contains("help-tip")) {
      const bubble = el.querySelector(".help-bubble");
      if (!bubble) return;
      el.classList.add("is-open");
      place(bubble, el);
      return;
    }
    const text = tipText(el);
    if (!text) return;
    tip.textContent = text;
    tip.hidden = false;
    place(tip, el);
  }

  function hide(el) {
    if (el.classList.contains("help-tip")) el.classList.remove("is-open");
    else tip.hidden = true;
  }

  const SELECTOR = ".help-tip, [data-float-tip], .nav a";
  for (const [on, off] of [["pointerover", "pointerout"], ["focusin", "focusout"]]) {
    document.addEventListener(on, (e) => {
      const el = e.target.closest && e.target.closest(SELECTOR);
      if (el) show(el);
    });
    document.addEventListener(off, (e) => {
      const el = e.target.closest && e.target.closest(SELECTOR);
      if (el && !(e.relatedTarget && el.contains(e.relatedTarget))) hide(el);
    });
  }
  document.addEventListener("click", (e) => {
    const el = e.target.closest && e.target.closest("[data-float-tip]");
    if (el) requestAnimationFrame(() => { if (!tip.hidden) show(el); });
  });
  addEventListener("scroll", () => {
    tip.hidden = true;
    for (const open of document.querySelectorAll(".help-tip.is-open")) open.classList.remove("is-open");
  }, true);
})();
