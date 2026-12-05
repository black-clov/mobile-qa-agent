/* Behaviour of the Qalion-style mqa UI: no framework, progressive (every action is a link or a form). */
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const html = document.documentElement;

  // ── Toasts ──────────────────────────────────────────────────────────────────────────
  const toasts = $("#qa-toasts");
  function autohide(el, ms = 4200) {
    setTimeout(() => { el.style.transition = "opacity .2s"; el.style.opacity = "0"; setTimeout(() => el.remove(), 220); }, ms);
  }
  $$("[data-autohide]", toasts).forEach((el) => autohide(el));
  toasts?.addEventListener("click", (e) => { const b = e.target.closest("[data-dismiss]"); if (b) b.closest("div.pointer-events-auto")?.remove(); });
  function toast(title, body) {
    const tpl = $("#qa-toast-static");
    if (!tpl || !toasts) return;
    const node = tpl.content.firstElementChild.cloneNode(true);
    $("[data-title]", node).textContent = title;
    if (body !== undefined) node.querySelector("[data-title]").nextElementSibling.textContent = body;
    toasts.appendChild(node);
    autohide(node);
  }

  // ── Static controls of the Qalion shell (not wired in mqa) ──────────────────────────
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-static]");
    if (!el) return;
    e.preventDefault();
    e.stopPropagation();
    closeMenus();
    toast(el.getAttribute("data-static"));
  }, true);

  // ── Theme: light → dark → system ───────────────────────────────────────────────────
  const THEMES = ["light", "dark", "system"];
  function applyTheme(mode) {
    const dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    html.classList.toggle("dark", dark);
    $$("[data-theme-toggle]").forEach((b) => { const l = "Appearance: " + mode[0].toUpperCase() + mode.slice(1); b.setAttribute("aria-label", l); b.setAttribute("data-tip", l); });
  }
  let mode = localStorage.getItem("qa_theme") || "system";
  applyTheme(mode);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => mode === "system" && applyTheme(mode));
  $$("[data-theme-toggle]").forEach((b) => b.addEventListener("click", () => {
    mode = THEMES[(THEMES.indexOf(mode) + 1) % THEMES.length];
    localStorage.setItem("qa_theme", mode);
    applyTheme(mode);
    toast("Appearance: " + mode[0].toUpperCase() + mode.slice(1), "");
  }));

  // ── Sidebar: collapse (Ctrl/⌘+B) and the Materials group ────────────────────────────
  function toggleRail() {
    const on = !html.classList.contains("qa-rail-collapsed");
    html.classList.toggle("qa-rail-collapsed", on);
    try { localStorage.setItem("sidebar_collapsed", on ? "1" : "0"); } catch (_) {}
  }
  $$("[data-rail-toggle]").forEach((b) => b.addEventListener("click", toggleRail));
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b" && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) { e.preventDefault(); toggleRail(); }
  });
  const mat = $("[data-materials-toggle]");
  if (localStorage.getItem("sidebar_materials_open") === "0") html.classList.add("qa-materials-closed");
  mat?.addEventListener("click", () => {
    const closed = html.classList.toggle("qa-materials-closed");
    mat.setAttribute("aria-expanded", String(!closed));
    localStorage.setItem("sidebar_materials_open", closed ? "0" : "1");
  });

  // ── Menus (⋯, project switcher) ────────────────────────────────────────────────────
  function closeMenus(except) {
    $$("[data-menu-panel]").forEach((p) => { if (p !== except) { p.hidden = true; p.closest("[data-menu]")?.querySelector("[data-menu-trigger]")?.setAttribute("aria-expanded", "false"); } });
  }
  document.addEventListener("click", (e) => {
    const trig = e.target.closest("[data-menu-trigger]");
    if (trig) {
      e.preventDefault();
      e.stopPropagation();
      const panel = trig.closest("[data-menu]").querySelector("[data-menu-panel]");
      const open = panel.hidden;
      closeMenus(panel);
      panel.hidden = !open;
      trig.setAttribute("aria-expanded", String(open));
      if (open) {
        // Open upward when there is no room below (a row near the bottom of the list).
        panel.classList.remove("qa-menu-up");
        const r = panel.getBoundingClientRect();
        if (r.bottom > innerHeight - 8 && !panel.classList.contains("bottom-full")) panel.classList.add("qa-menu-up");
      }
      return;
    }
    if (!e.target.closest("[data-menu-panel]")) closeMenus();
  });

  // ── Confirm (ds ConfirmDialog) for destructive forms ───────────────────────────────
  function confirmDialog(text, onYes) {
    const wrap = document.createElement("div");
    wrap.className = "qa-app fixed inset-0 z-250 flex items-start justify-center overflow-y-auto p-4 sm:p-8";
    wrap.innerHTML =
      '<div class="fixed inset-0 bg-qa-overlay" data-x></div>' +
      '<div role="alertdialog" aria-modal="true" class="relative my-auto flex w-full max-w-md flex-col rounded-qa-xl border border-qa-line-strong bg-qa-surface text-qa-ink shadow-qa-dialog">' +
      '<div class="flex items-start gap-3 px-4 py-4"><span class="grid h-7 w-7 shrink-0 place-items-center rounded-qa-md bg-qa-fail-soft text-qa-fail">' + ICON_ALERT + '</span>' +
      '<div class="min-w-0 flex-1"><h2 class="text-qa-base font-semibold">Are you sure?</h2><p class="mt-1 text-qa-sm leading-relaxed text-qa-ink-2"></p></div></div>' +
      '<footer class="flex flex-wrap items-center justify-end gap-2 border-t border-qa-line px-4 py-3">' +
      '<button type="button" data-x class="inline-flex h-7 cursor-pointer items-center rounded-qa-md border border-qa-line-strong bg-qa-field px-2.5 text-xs font-medium text-qa-ink hover:bg-qa-hover">Cancel</button>' +
      '<button type="button" data-yes class="inline-flex h-7 cursor-pointer items-center rounded-qa-md bg-qa-danger px-2.5 text-xs font-medium text-qa-on-danger hover:bg-qa-danger-hover">Delete</button></footer></div>';
    wrap.querySelector("p").textContent = text;
    document.body.appendChild(wrap);
    const close = () => wrap.remove();
    wrap.addEventListener("click", (e) => { if (e.target.closest("[data-x]")) close(); if (e.target.closest("[data-yes]")) { close(); onYes(); } });
    wrap.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    wrap.querySelector("[data-yes]").focus();
  }
  const ICON_ALERT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="h-3.5 w-3.5"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (f.matches("[data-confirm]") && !f.dataset.confirmed) {
      e.preventDefault();
      closeMenus();
      confirmDialog(f.getAttribute("data-confirm"), () => { f.dataset.confirmed = "1"; f.submit(); });
    }
  });

  // ── Dialogs ─────────────────────────────────────────────────────────────────────────
  function openDialog(id, opener) {
    const d = document.getElementById(id);
    if (!d) return;
    $$("[data-dialog]").forEach((x) => { if (x !== d) x.hidden = true; });
    if (id === "run-dialog") prepareRun(d, opener);
    d.hidden = false;
    closeMenus();
    (d.querySelector("select, input:not([type=hidden]), button[type=submit]") || d).focus();
  }
  function prepareRun(d, opener) {
    const sel = d.querySelector("[data-run-target-select]");
    if (!sel) return;
    const dyn = sel.querySelector("[data-dynamic]");
    dyn.hidden = true;
    let target = opener?.getAttribute("data-run-target") || "";
    let label = opener?.getAttribute("data-run-label") || "";
    const pick = opener?.getAttribute("data-run-selected");
    if (pick) {
      const ids = $$(`[data-select="${pick}"]:checked`).map((c) => c.value);
      target = "cases:" + ids.join(",");
      label = `Selected cases (${ids.length})`;
    }
    if (target && !sel.querySelector(`option[value="${CSS.escape(target)}"]:not([data-dynamic])`)) {
      dyn.value = target; dyn.textContent = label || target; dyn.hidden = false;
    }
    if (target) sel.value = target;
    else if (sel.options.length) sel.selectedIndex = 0;
  }
  document.addEventListener("click", (e) => {
    const o = e.target.closest("[data-dialog-open]");
    if (o) { e.preventDefault(); e.stopPropagation(); openDialog(o.getAttribute("data-dialog-open"), o); return; }
    const c = e.target.closest("[data-dialog-close]");
    if (c) { e.preventDefault(); c.closest("[data-dialog]").hidden = true; }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = $$("[data-dialog]").filter((d) => !d.hidden).pop();
    if (open) { open.hidden = true; return; }
    closeMenus();
  });
  $$("[data-drop]").forEach((zone) => {
    const input = zone.querySelector("input[type=file]");
    const label = zone.querySelector("[data-drop-label]");
    const show = () => { if (input.files.length) label.textContent = input.files[0].name; };
    input.addEventListener("change", show);
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("bg-qa-hover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("bg-qa-hover"));
    zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("bg-qa-hover"); input.files = e.dataTransfer.files; show(); });
  });

  // ── Rows that open something ───────────────────────────────────────────────────────
  document.addEventListener("click", (e) => {
    const row = e.target.closest("[data-href]");
    if (!row || e.target.closest("a, button, input, label, select, textarea, form, [data-menu]")) return;
    if (e.ctrlKey || e.metaKey || e.button === 1) window.open(row.dataset.href, "_blank");
    else location.href = row.dataset.href;
  });
  document.addEventListener("keydown", (e) => {
    const row = e.target.closest?.("[data-href]");
    if (!row || e.target !== row) return;
    if (e.key === "Enter") location.href = row.dataset.href;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const rows = $$("[data-href]", row.parentElement).filter((r) => !r.hidden);
      rows[rows.indexOf(row) + (e.key === "ArrowDown" ? 1 : -1)]?.focus();
    }
  });

  // ── Search (client-side filter) ────────────────────────────────────────────────────
  $$("[data-search]").forEach((input) => {
    const key = input.dataset.search;
    const run = () => {
      const q = input.value.trim().toLowerCase();
      let n = 0;
      $$(`[data-rows="${key}"] [data-row]`).forEach((r) => { const hit = !q || (r.dataset.text || r.textContent.toLowerCase()).includes(q); r.hidden = !hit; if (hit) n++; });
      const shown = $(`[data-shown="${key}"]`);
      if (shown) shown.textContent = `${n} shown`;
    };
    input.addEventListener("input", run);
    input.addEventListener("keydown", (e) => { if (e.key === "Escape" && input.value) { e.stopPropagation(); input.value = ""; run(); } });
  });

  // ── Selection and the bulk bar ─────────────────────────────────────────────────────
  function syncSelection(key) {
    const boxes = $$(`[data-select="${key}"]`).filter((b) => !b.closest("[data-row]")?.hidden);
    const on = boxes.filter((b) => b.checked);
    const all = $(`[data-select-all="${key}"]`);
    if (all) {
      all.checked = boxes.length > 0 && on.length === boxes.length;
      all.indeterminate = on.length > 0 && on.length < boxes.length;
      all.closest("label")?.querySelector(".qa-check")?.classList.toggle("is-mixed", all.indeterminate);
    }
    $$(`[data-select="${key}"]`).forEach((b) => b.closest("tr")?.classList.toggle("qa-row-checked", b.checked));
    const bar = $(`[data-bulk="${key}"]`);
    if (bar) { bar.hidden = on.length === 0; bar.querySelector("[data-bulk-label]").textContent = `${on.length} selected`; }
    const picked = $("[data-picked-count]");
    if (picked && key === "plan-cases") picked.textContent = String($$(`[data-select="${key}"]:checked`).length);
  }
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches("[data-select-all]")) {
      const key = t.dataset.selectAll;
      $$(`[data-select="${key}"]`).forEach((b) => { if (!b.closest("[data-row]")?.hidden) b.checked = t.checked; });
      syncSelection(key);
    } else if (t.matches("[data-select]")) syncSelection(t.dataset.select);
  });
  document.addEventListener("click", (e) => {
    const c = e.target.closest("[data-bulk-clear]");
    if (!c) return;
    const key = c.dataset.bulkClear;
    $$(`[data-select="${key}"]`).forEach((b) => (b.checked = false));
    syncSelection(key);
  });
  // Plan editor: ticking a case gives it the next order number; unticking clears it.
  const planForm = $("[data-plan-form]");
  planForm?.addEventListener("change", (e) => {
    const t = e.target;
    if (!t.matches('[data-select="plan-cases"]')) return;
    const boxes = t.matches("[data-select-all]") ? $$('[data-select="plan-cases"]') : [t];
    boxes.forEach((b) => {
      const order = planForm.querySelector(`[name="order_${b.value}"]`);
      if (!order) return;
      if (b.checked && !order.value) {
        const max = Math.max(0, ...$$('input[name^="order_"]', planForm).map((i) => parseInt(i.value, 10) || 0));
        order.value = String(max + 1);
      } else if (!b.checked) order.value = "";
    });
  });

  // ── Copy link ─────────────────────────────────────────────────────────────────────
  document.addEventListener("click", (e) => {
    const c = e.target.closest("[data-copy]");
    if (!c) return;
    e.preventDefault();
    const url = location.origin + c.dataset.copy;
    (navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject()).then(
      () => toast("Link copied", url), () => toast("Copy this link", url));
    closeMenus();
  });

  // ── Evidence tabs ─────────────────────────────────────────────────────────────────
  $$("[data-tabset]").forEach((set) => {
    set.addEventListener("click", (e) => {
      const tab = e.target.closest("[data-tab]");
      if (!tab || tab.disabled) return;
      $$("[data-tab]", set).forEach((t) => t.setAttribute("aria-selected", String(t === tab)));
      $$("[data-panel]", set).forEach((p) => (p.hidden = p.dataset.panel !== tab.dataset.tab));
    });
  });

  // ── Tooltips ──────────────────────────────────────────────────────────────────────
  const tip = $("#qa-tip");
  let tipFor = null;
  function showTip(el) {
    const railOnly = el.hasAttribute("data-tip-rail");
    const text = el.getAttribute("data-tip") || (railOnly && html.classList.contains("qa-rail-collapsed") ? el.getAttribute("data-tip-rail") : "");
    if (!text || !tip) return;
    tipFor = el;
    tip.textContent = text;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const t = tip.getBoundingClientRect();
    let x, y;
    if (railOnly) { x = r.right + 8; y = r.top + r.height / 2 - t.height / 2; }
    else { x = Math.min(innerWidth - t.width - 8, Math.max(8, r.left + r.width / 2 - t.width / 2)); y = r.top - t.height - 6; if (y < 8) y = r.bottom + 6; }
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  document.addEventListener("mouseover", (e) => {
    const el = e.target.closest("[data-tip], [data-tip-rail]");
    if (el === tipFor) return;
    if (tip) tip.hidden = true;
    tipFor = null;
    if (el) showTip(el);
  });
  document.addEventListener("focusin", (e) => { const el = e.target.closest?.("[data-tip]"); if (el) showTip(el); });
  document.addEventListener("focusout", () => { if (tip) tip.hidden = true; tipFor = null; });
  document.addEventListener("scroll", () => { if (tip) tip.hidden = true; tipFor = null; }, true);

  // ── Live pages refresh themselves while a run is going ─────────────────────────────
  const auto = $("[data-autorefresh]");
  if (auto) {
    const secs = parseInt(auto.dataset.autorefresh, 10) || 5;
    setInterval(() => {
      const busy = $$("[data-dialog]").some((d) => !d.hidden) || $$("[data-menu-panel]").some((p) => !p.hidden) ||
        $$("[data-select]:checked").length || (document.activeElement && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) ||
        $("video:not([paused])")?.currentTime > 0;
      if (!busy) location.reload();
    }, secs * 1000);
  }

  // ── Live device panel (run page ?live=1): phone screen + progress, no page reloads ──
  const live = $("[data-live]");
  if (live) {
    const rid = live.dataset.run;
    const img = $("[data-live-frame]", live), none = $("[data-live-noframe]", live);
    let done = live.dataset.finished === "1";
    const LIVE = ["starting", "queued", "running"];
    const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    const dur = (s) => { s = Math.max(0, Math.round(s || 0)); return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`; };
    const KIND = { pending: "pending", running: "running", passed: "passed", failed: "failed", error: "error", skipped: "skipped", cancelled: "aborted", aborted: "aborted" };

    function pollFrame() {
      const next = new Image();
      next.onload = () => { img.src = next.src; img.hidden = false; none.hidden = true; if (!done) setTimeout(pollFrame, 700); };
      next.onerror = () => { if (!done) setTimeout(pollFrame, 1500); };   // 204 = no frame yet
      next.src = `/runs/${rid}/api/frame.jpg?t=${Date.now()}`;
    }

    function setRow(t, current) {
      const row = $(`tr[data-pos="${t.i}"]`);
      if (!row) return;
      const k = t.i === current && t.status === "pending" ? "running" : (KIND[t.status] || "pending");
      const cell = $('[data-cell="status"]', row);
      if (cell && cell.dataset.kind !== k) {
        const tpl = $(`template[data-status-tpl="${k}"]`);
        if (tpl) { cell.replaceChildren(tpl.content.cloneNode(true)); cell.dataset.kind = k; }
      }
      const steps = $('[data-cell="steps"]', row);
      if (steps) steps.textContent = t.steps.length || "—";
      const d = $('[data-cell="duration"]', row);
      if (d) d.textContent = t.duration_s ? dur(t.duration_s) : (t.started && t.i === current ? dur(Date.now() / 1000 - t.started) : "—");
      row.classList.toggle("bg-qa-selected", t.i === current);
    }

    function render(st) {
      const tests = st.tests || [];
      const running = LIVE.includes(st.run.status);
      tests.forEach((t) => setRow(t, st.current));
      const t = tests[(st.current || 0) - 1] || [...tests].reverse().find((x) => x.steps.length || x.status !== "pending");
      const phase = $("[data-live-phase]", live), name = $("[data-live-test]", live), stats = $("[data-live-stats]", live);
      if (st.run.status === "starting") phase.textContent = "Preparing the device…";
      else if (running && t) phase.textContent = `Test ${t.i} of ${tests.length} · ${t.status === "pending" || t.status === "running" ? "running" : t.status}`;
      else phase.textContent = st.run.status === "cancelled" ? "Run stopped" : st.run.status === "error" ? "Run ended with an error" : "Run finished";
      name.textContent = t ? t.name : "";
      const tot = st.totals || {};
      stats.innerHTML = [`${tot.passed || 0} passed`, `${tot.failed || 0} failed`, `${tot.tests || tests.length} tests`, `${tot.steps || 0} steps`,
        st.run.started ? dur((st.run.finished || st.now) - st.run.started) : ""].filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("");
      const age = $("[data-live-age]", live);
      const ft = st.device && st.device.frame_ts;
      age.textContent = running && ft ? `frame ${Math.max(0, Math.round(st.now - ft))}s ago` : "";
      const list = $("[data-live-steps]", live), cnt = $("[data-live-count]", live);
      const steps = t ? t.steps.slice(-12).reverse() : [];
      cnt.textContent = t && t.steps.length ? `${t.steps.length} in this test` : "";
      list.innerHTML = steps.length ? steps.map((s, idx) =>
        `<li class="${idx === 0 && running ? "is-latest" : ""}"><span class="n">${esc(s.n)}</span>` +
        `<span class="d"><span class="m ${s.mode === "ai" ? "ai" : ""}">${esc(s.mode === "ai" ? "AI" : s.mode)}</span>${esc(s.description || s.type)}</span>` +
        `<span class="r">${esc(s.reason)}</span></li>`).join("")
        : `<li class="qa-live-step-empty">${running ? "Waiting for the first step…" : "No steps"}</li>`;
      if (t && t.verdict && !running) list.insertAdjacentHTML("afterbegin", `<li class="qa-live-step-empty">${esc(t.verdict)}</li>`);
      const badge = $("[data-live-badge]", live);
      badge.classList.toggle("is-on", running);
      badge.querySelector("span").textContent = running ? "Live" : "Finished";
      return running;
    }

    async function pollState() {
      let st;
      try { st = await (await fetch(`/runs/${rid}/api/state`, { cache: "no-store" })).json(); }
      catch (_) { if (!done) setTimeout(pollState, 2000); return; }
      const running = render(st);
      if (!running && !done) { done = true; setTimeout(() => location.reload(), 1500); return; }  // pick up reports, KPIs
      if (!done) setTimeout(pollState, 1000);
    }
    pollFrame();
    pollState();
  }

  // ── Media viewer: screenshots and recordings open in a sheet on the right ─────────
  // Inside the report panel (an iframe) the sheet opens in the page around it, so it is
  // always docked to the right edge of the window, never over the whole page.
  const SVG = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="h-4 w-4" aria-hidden="true">${d}</svg>`;
  const ICON = {
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    prev: '<path d="m15 18-6-6 6-6"/>',
    next: '<path d="m9 18 6-6-6-6"/>',
    open: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  };
  function makeViewer() {
    let items = [], idx = 0, lastFocus = null;
    const root = document.createElement("div");
    root.className = "qa-vw";
    root.hidden = true;
    root.innerHTML = `<div class="qa-vw-backdrop" data-vw-close></div>
      <section class="qa-vw-sheet" role="dialog" aria-modal="true" aria-labelledby="qa-vw-title">
        <header class="qa-vw-head">
          <div class="min-w-0 flex-1"><h2 id="qa-vw-title" class="qa-vw-title"></h2><p class="qa-vw-sub"></p></div>
          <span class="qa-vw-count"></span>
          <button type="button" class="qa-vw-btn" data-vw-prev aria-label="Previous screenshot" data-tip="Previous (←)">${SVG(ICON.prev)}</button>
          <button type="button" class="qa-vw-btn" data-vw-next aria-label="Next screenshot" data-tip="Next (→)">${SVG(ICON.next)}</button>
          <a class="qa-vw-btn" data-vw-open target="_blank" rel="noopener" aria-label="Open in a new tab" data-tip="Open in a new tab">${SVG(ICON.open)}</a>
          <button type="button" class="qa-vw-btn" data-vw-close aria-label="Close" data-tip="Close (Esc)">${SVG(ICON.x)}</button>
        </header>
        <div class="qa-vw-stage"></div>
      </section>`;
    document.body.appendChild(root);
    const stage = $(".qa-vw-stage", root);
    function show() {
      const it = items[idx];
      $(".qa-vw-title", root).textContent = it.title || (it.kind === "video" ? "Recording" : "Screenshot");
      $(".qa-vw-sub", root).textContent = it.caption || "";
      const many = items.length > 1;
      $(".qa-vw-count", root).textContent = many ? `${idx + 1} / ${items.length}` : "";
      $("[data-vw-prev]", root).hidden = !many;
      $("[data-vw-next]", root).hidden = !many;
      $("[data-vw-prev]", root).disabled = idx === 0;
      $("[data-vw-next]", root).disabled = idx === items.length - 1;
      $("[data-vw-open]", root).href = it.src;
      const old = stage.querySelector("video");
      if (old) old.pause();
      stage.replaceChildren();
      const m = document.createElement(it.kind === "video" ? "video" : "img");
      m.src = it.src;
      if (it.kind === "video") {
        m.controls = true; m.autoplay = true; m.preload = "metadata";
        m.setAttribute("controlslist", "nofullscreen nodownload"); m.disablePictureInPicture = true;
      } else m.alt = it.title || "Screenshot";
      stage.appendChild(m);
    }
    function open(list, i) {
      items = list; idx = Math.max(0, Math.min(i, list.length - 1));
      lastFocus = document.activeElement;
      show();
      root.hidden = false;
      requestAnimationFrame(() => root.classList.add("is-open"));
      $(".qa-vw-btn[data-vw-close]", root).focus();
    }
    function close() {
      if (root.hidden) return;
      const v = stage.querySelector("video");
      if (v) v.pause();
      root.classList.remove("is-open");
      setTimeout(() => { root.hidden = true; stage.replaceChildren(); }, 180);
      try { if (lastFocus) lastFocus.focus(); } catch (_) {}
    }
    const go = (d) => { const n = idx + d; if (n >= 0 && n < items.length) { idx = n; show(); } };
    root.addEventListener("click", (e) => {
      if (e.target.closest("[data-vw-close]")) close();
      else if (e.target.closest("[data-vw-prev]")) go(-1);
      else if (e.target.closest("[data-vw-next]")) go(1);
    });
    document.addEventListener("keydown", (e) => {
      if (root.hidden) return;
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "ArrowLeft" && items[idx].kind !== "video") go(-1);
      else if (e.key === "ArrowRight" && items[idx].kind !== "video") go(1);
    });
    return { open, close };
  }
  let viewer = null;
  window.mqaViewer = {
    open(list, i) { if (!viewer) viewer = makeViewer(); viewer.open(list, i); },
    close() { if (viewer) viewer.close(); },
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest("[data-view]");
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;   // keep "open in a new tab"
    e.preventDefault();
    const kind = a.getAttribute("data-view");
    const item = (el) => ({ kind, src: el.getAttribute("href"), title: el.getAttribute("data-view-title") || "", caption: el.getAttribute("data-view-caption") || "" });
    const group = kind === "shot" ? $$('[data-view="shot"]') : [a];
    const i = Math.max(0, group.indexOf(a));
    let host = window;
    try { if (window.parent !== window && window.parent.mqaViewer) host = window.parent; } catch (_) {}
    host.mqaViewer.open(group.map(item), i);
  });
  // Esc inside the report panel also closes the sheet of the page around it.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || window.parent === window) return;
    try { if (window.parent.mqaViewer) window.parent.mqaViewer.close(); } catch (_) {}
  });
})();
