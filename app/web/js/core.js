/* Shared helpers: DOM builder, formatting, API calls, state polling, pop-ups, the loaded model in the side bar. */
(function () {
  "use strict";
  const LA = (window.LA = Object.assign(window.LA || {}, { state: null, jobs: [], needJobs: false, offline: false, rail: { docking: null, dockStart: 0, rec: false } }));
  const $ = (id) => document.getElementById(id);
  LA.$ = $;

  /* ---------- DOM builder (text is always set as text, never as markup) ---------- */
  LA.h = function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    const add = (kid) => {
      if (kid === null || kid === undefined || kid === false) return;
      if (Array.isArray(kid)) kid.forEach(add);
      else el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    };
    kids.forEach(add);
    return el;
  };
  LA.say = (el, text) => { if (el.textContent !== text) el.textContent = text; };      // written again, the same words would be read aloud again
  LA.clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
  const NS = ["http:", "", "www.w3.org", "2000", "svg"].join("/"); // XML namespace name, never fetched
  LA.svg = function (tag, attrs, ...kids) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
    kids.forEach((k) => k && el.append(k));
    return el;
  };
  LA.icon = (name) => LA.svg("svg", { class: "ic", "aria-hidden": "true" }, LA.svg("use", { href: "#i-" + name }));

  /* ---------- storage that may be unavailable ---------- */
  LA.store = {
    get(k, session) { try { return (session ? sessionStorage : localStorage).getItem(k); } catch { return null; } },
    set(k, v, session) { try { (session ? sessionStorage : localStorage).setItem(k, v); } catch { /* private window: carry on */ } },
    del(k, session) { try { (session ? sessionStorage : localStorage).removeItem(k); } catch { /* ignore */ } },
  };

  /* ---------- formatting ---------- */
  const GIB = 1024 * 1024 * 1024;
  LA.fmt = {
    gb(bytes) { const g = bytes / GIB; return (g >= 10 || g === 0 ? g.toFixed(0) : g.toFixed(1)) + " GB"; },
    mb(mb) { return LA.fmt.gb(mb * 1024 * 1024); },
    gbNum(bytes) { return Math.max(1, Math.round(bytes / GIB)); },
    speed(bps) { if (!bps) return ""; const m = bps / 1048576; return (m >= 10 ? m.toFixed(0) : m.toFixed(1)) + " MB/s"; },
    eta(sec) {
      if (!isFinite(sec) || sec <= 0) return "";
      if (sec < 60) return "less than a minute left";
      if (sec < 3600) return "about " + Math.round(sec / 60) + " min left";
      const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
      return "about " + h + " h " + (m ? m + " min " : "") + "left";
    },
    ctx(n) { return n ? Math.round(n / 1024) + "k" : "?"; },
    pages(n) { const p = n / 1300; return Math.max(1, p < 10 ? Math.round(p) : p < 50 ? Math.round(p / 5) * 5 : Math.round(p / 10) * 10); },
    pagesText(n) { return n ? `Remembers about ${LA.fmt.pages(n)} pages of conversation` : ""; },
    ctxTitle(n) { return n ? `Memory window: ${LA.fmt.ctx(n)} tokens` : ""; },
    speedWord(t) { return t >= 30 ? "fast" : t >= 12 ? "medium" : "slow"; },
    speedText(t) { return t ? `Speed: ${LA.fmt.speedWord(t)} · ${Math.round(t)} tokens/s` : ""; },
  };
  LA.roleWords = (m) => {
    const parts = (m.roles || []).map((r) => ({ coder: "code", reason: "reasoning", chat: "chat", vision: "pictures" }[r] || r));
    if (m.vision && !parts.includes("pictures")) parts.push("pictures");
    return parts.join(", ");
  };
  LA.TEST_NAME = { reasoning: "Reasoning", code: "Code", pictures: "Pictures" };
  LA.scoreText = (q) => Object.keys(LA.TEST_NAME).filter((t) => q && q[t]).map((t) => `${LA.TEST_NAME[t]} ${q[t].score}/${q[t].total}`).join(", ");
  LA.osName = (hw) => {
    const os = hw.os === "macos" ? "Mac" : hw.os === "windows" ? "Windows" : (hw.os || "Unknown system");
    return os;
  };
  LA.backendName = (b) => ({ metal: "Apple Metal (graphics chip)", cuda: "NVIDIA CUDA (graphics card)", vulkan: "Vulkan (graphics card)", cpu: "Processor only" }[b] || b || "");

  /* ---------- API ---------- */
  LA.api = async function (path, body, raw) {
    let r;
    try {
      r = await fetch(path, body === undefined ? {} : { method: "POST", body: raw ? body : JSON.stringify(body) });
    } catch {
      const e = new Error("The local server is not running. Start Zenzlai again, then reload this page.");
      e.offline = true;
      throw e;
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(j.error || "The local server did not answer."); e.status = r.status; e.data = j; throw e; }
    return j;
  };

  /* ---------- state polling ---------- */
  const subs = [];
  LA.on = (fn) => subs.push(fn);
  let timer = 0, running = false;
  LA.refresh = async function () {
    if (running) return;
    running = true;
    try {
      LA.state = await LA.api("/api/state");
      LA.offline = false;
      if (LA.needJobs || LA.state.busy) LA.jobs = (await LA.api("/api/jobs")).jobs || [];
    } catch (e) {
      LA.offline = true;
      if (LA.state) LA.state.loading = null;                        // nothing loads without the server
    } finally { running = false; }
    banner(); paintUndo();
    subs.forEach((fn) => { try { fn(LA.state); } catch (e) { console.error(e); } });
  };
  function schedule() {
    clearTimeout(timer);
    const fast = LA.needJobs || (LA.state && (LA.state.busy || LA.state.loading));
    timer = setTimeout(async () => { await LA.refresh(); schedule(); }, fast ? 1000 : 3000);
  }
  LA.start = async function () { await LA.refresh(); schedule(); };
  LA.kick = async function () { await LA.refresh(); schedule(); };
  LA.name = (id) => ((LA.state && LA.state.installed.find((m) => m.model_id === id)) || {}).name || id || "";
  LA.model = (id) => (LA.state && LA.state.installed.find((m) => m.model_id === id)) || null;

  function banner() {
    const t = $("toast");
    if (LA.offline) {
      t.hidden = false; t.className = "toast notice error"; t.dataset.sticky = "1";
      t.textContent = "The local server is not running. Start Zenzlai again, then reload this page.";
    } else if (t.dataset.sticky) { t.hidden = true; delete t.dataset.sticky; }
  }
  let toastTimer = 0;
  LA.toast = function (text, error) {
    const t = $("toast");
    if (t.dataset.sticky) return;
    t.hidden = false; t.className = "toast notice" + (error ? " error" : ""); t.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { if (!t.dataset.sticky) t.hidden = true; }, error ? 9000 : 4500);
  };

  /* ---------- removed models that can still come back. Outside every view: after the last model the setup is shown ---------- */
  let undoSig = "", undoing = false;
  LA.undoFocus = null;                                              // the removal that was just pressed: the keyboard goes to its Undo
  function paintUndo() {
    const box = $("undo"), list = (LA.state && !LA.offline && LA.state.removed) || [], sig = JSON.stringify(list);
    if (sig === undoSig) return;
    undoSig = sig;
    const had = box.contains(document.activeElement);
    LA.clear(box).append(...list.map((m) => LA.h("div", { class: "notice" }, LA.h("div", { text: `${m.name} was removed.` }),
      LA.h("button", { class: "btn small", type: "button", "data-k": m.model_id, "aria-label": `Undo, bring back ${m.name}`, onclick: () => undo(m) }, "Undo"))));
    box.hidden = !list.length;
    const next = [...box.querySelectorAll("button")].find((b) => b.dataset.k === LA.undoFocus);
    if (next) { LA.undoFocus = null; next.focus(); } else if (had) (box.querySelector("button") || $("navModels")).focus();
  }
  async function undo(m) {                                          // the button is not disabled: it would lose the keyboard
    if (undoing) return;
    undoing = true;
    const setup = !LA.state.installed.length;
    try {
      await LA.api("/api/models/restore", { model_id: m.model_id });
      if (setup) LA.store.del("la.wizard");                         // the setup was only shown because no model was left
      LA.toast(`${m.name} is back.`);
    } catch (e) { LA.toast(e.message, true); }
    undoing = false;
    LA.kick();
  }

  /* ---------- pop-ups: above or below their button, whichever has more room ---------- */
  LA.bindPop = (p, from) => {
    const chosen = () => { p.hidePopover(); if (p.dataset.then) $(p.dataset.then).focus(); };
    from.setAttribute("aria-expanded", "false");
    p.addEventListener("beforetoggle", (e) => {
      from.setAttribute("aria-expanded", String(e.newState === "open"));
      if (e.newState !== "open") return;
      const r = from.getBoundingClientRect(), up = r.top > innerHeight - r.bottom;
      const wide = parseFloat(getComputedStyle(p).getPropertyValue("--w")) * parseFloat(getComputedStyle(document.documentElement).fontSize);
      Object.assign(p.style, {
        left: r.left + wide > innerWidth - 8 ? `max(.5rem, ${r.right}px - min(var(--w), 100vw - 1rem))` : Math.max(8, r.left) + "px",
        top: up ? "auto" : r.bottom + 6 + "px", bottom: up ? innerHeight - r.top + 6 + "px" : "auto",
        maxHeight: (up ? r.top : innerHeight - r.bottom) - 14 + "px",
      });
    });
    p.addEventListener("toggle", (e) => {
      if (e.newState === "open") (p.querySelector("input:checked:not(:disabled)") || p.querySelector("input:not(:disabled), button:not(:disabled), a") || p).focus();
    });
    // a click on a choice closes the pop-up, once the click has done its work; arrow keys only move the choice, Enter closes
    p.addEventListener("click", (e) => { if (e.target.closest("a, button") || (p.dataset.then && e.detail && e.target.closest("[role=radiogroup] label"))) setTimeout(chosen); });
    p.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.type === "radio") { e.preventDefault(); chosen(); } });
  };
  document.querySelectorAll("[popover]").forEach((p) => LA.bindPop(p, document.querySelector(`[popovertarget="${p.id}"]`)));
  LA.closePops = () => document.querySelectorAll("[popover]").forEach((p) => { if (p.matches(":popover-open")) p.hidePopover(); });
  addEventListener("resize", LA.closePops);

  /* ---------- the loaded model in the side bar ---------- */
  LA.docking = () => LA.rail.docking || (LA.state && LA.state.loading) || null;   // this page loads it, or it was already loading when the page opened
  LA.paintRail = function () {
    const st = LA.state; if (!st) return;
    const R = LA.rail, running = st.running, docking = LA.docking(), shown = docking || running || "";
    document.querySelectorAll(".model").forEach((l) => l.classList.toggle("docked", l.dataset.k === running && !docking));
    const secs = R.docking ? Math.round((Date.now() - R.dockStart) / 1000) : 0;
    LA.say($("stripModel"), shown ? LA.name(shown) : ""); $("stripModel").title = shown ? LA.name(shown) : "";
    LA.say($("stripState"), R.docking ? `Loading, ${secs} s` : docking ? "Loading" : R.rec ? "Listening" : running ? "Loaded and ready" : "No model loaded");
    if (R.shown !== shown) {
      R.shown = shown;
      LA.clear($("nowSign")); if (shown) $("nowSign").append(LA.sign(LA.model(shown), 32));
      document.documentElement.style.setProperty("--h", LA.hue(LA.model(shown)));
    }
    LA.say($("stripBusy"), st.busy === "tuning" ? "Optimising" : st.busy === "testing" ? "Testing quality" : "");
    const d = st.downloads || {}, n = (d.running || 0) + (d.paused || 0);
    $("stripDl").hidden = !n;
    $("stripDlN").textContent = `${n} download${n === 1 ? "" : "s"}`;
    $("stripDlPct").textContent = d.running ? d.percent + " %" : "Paused";
    $("stripDlBar").style.width = (d.percent || 0) + "%";
    $("stopModelBtn").hidden = !shown;
    $("stopModelBtn").disabled = !running || !!LA.rail.locked || st.busy === "testing" || st.busy === "tuning";
  };
})();
