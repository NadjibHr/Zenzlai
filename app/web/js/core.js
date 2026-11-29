/* Shared helpers: DOM builder, formatting, API calls, state polling, the ring instrument. */
(function () {
  "use strict";
  const LA = (window.LA = { state: null, jobs: [], needJobs: false, offline: false, rail: { docking: null, rec: false, picked: null, mode: "auto" } });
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
  LA.clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
  LA.esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const NS = ["http:", "", "www.w3.org", "2000", "svg"].join("/"); // XML namespace name, never fetched
  LA.svg = function (tag, attrs, ...kids) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
    kids.forEach((k) => k && el.append(k));
    return el;
  };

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
    } finally { running = false; }
    banner();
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

  /* ---------- turning instruments ---------- */
  function ticks(g, cx, cy, r1, r0, step, every, strongStart) {
    for (let a = 0; a < 360; a += step) {
      const strong = a % every === 0;
      g.append(LA.svg("line", { x1: cx, y1: strong ? strongStart : r0, x2: cx, y2: r1, transform: `rotate(${a} ${cx} ${cy})` }));
    }
  }
  LA.reticle = function (svg) {
    LA.clear(svg);
    const A = (cls, attrs) => LA.svg("g", { class: cls }, LA.svg("circle", Object.assign({ cx: 200, cy: 200 }, attrs)));
    const d = LA.svg("g", { class: "r-d", stroke: "#1596ad", "stroke-width": 1.2 });
    ticks(d, 200, 200, 28, 20, 5, 30, 14);
    svg.append(d);
    svg.append(A("r-a", { r: 158, stroke: "#2ee6ff", "stroke-width": 2, "stroke-dasharray": "120 26 14 26", class: "glowline" }));
    svg.append(A("r-b", { r: 136, stroke: "#ffffff", "stroke-width": 13, "stroke-dasharray": "210 60 34 60", opacity: ".92" }));
    svg.append(A("r-c", { r: 112, stroke: "#2ee6ff", "stroke-width": 7, "stroke-dasharray": "150 44", class: "glowline" }));
    svg.append(A("r-a", { r: 92, stroke: "#1596ad", "stroke-width": 1, "stroke-dasharray": "2 7" }));
    svg.append(A("r-b", { r: 74, stroke: "#ffffff", "stroke-width": 4, "stroke-dasharray": "60 30 110 30" }));
    svg.append(A("r-c", { r: 56, stroke: "#27e8ae", "stroke-width": 2, "stroke-dasharray": "30 12" }));
    svg.append(LA.svg("circle", { cx: 200, cy: 200, r: 38, stroke: "#2ee6ff", "stroke-width": 1.5, class: "glowline" }));
    svg.append(LA.svg("circle", { cx: 200, cy: 200, r: 22, stroke: "#1596ad", "stroke-width": 1 }));
    svg.append(LA.svg("circle", { cx: 200, cy: 200, r: 5, fill: "#2ee6ff", stroke: "none", class: "glowline" }));
    svg.append(LA.svg("path", { d: "M200 0v10M200 390v10M0 200h10M390 200h10", stroke: "#2ee6ff", "stroke-width": 2 }));
  };

  /* ---------- the ring instrument in the rail ---------- */
  const O = (LA.orbit = { n: 0 });
  O.init = function () {
    const g = $("orbitTicks");
    for (let a = 0; a < 360; a += 6) g.append(LA.svg("line", { x1: 100, y1: a % 30 === 0 ? 6 : 9, x2: 100, y2: 13, transform: `rotate(${a} 100 100)` }));
  };
  O.angle = (i, n) => -90 + (i * 360) / Math.max(n, 1);
  O.build = function (models) {
    const st = $("stations"); LA.clear(st);
    const n = models.length; O.n = n;
    const r = n > 10 ? 4 : n > 7 ? 5 : 6;
    models.forEach((m, i) => {
      const a = (O.angle(i, n) * Math.PI) / 180, x = (100 + 78 * Math.cos(a)).toFixed(1), y = (100 + 78 * Math.sin(a)).toFixed(1);
      st.append(LA.svg("circle", { class: "halo", "data-k": m.model_id, cx: x, cy: y, r: r + 7 }));
      const c = LA.svg("circle", { class: "station", "data-k": m.model_id, cx: x, cy: y, r });
      const t = LA.svg("title"); t.textContent = m.name; c.append(t);
      st.append(c);
    });
  };
  O.target = (id) => { const i = (LA.state.installed || []).findIndex((m) => m.model_id === id); return i < 0 ? 0 : ((i * 360) / Math.max(O.n, 1)); };
  const short = (name) => {
    let s = String(name || "").replace(/\s*Uncensored/i, " U").toUpperCase();
    if (s.length > 16) s = s.slice(0, 15) + "…";
    return s;
  };
  LA.paintRail = function () {
    const st = LA.state; if (!st) return;
    const R = LA.rail, running = st.running, docking = R.docking;
    const shown = docking || running;
    const orbit = $("orbit");
    orbit.classList.toggle("docking", !!docking);
    orbit.classList.toggle("listening", !!R.rec);
    const pickedId = docking || (R.mode !== "auto" ? R.mode : R.picked);
    document.querySelectorAll(".station").forEach((c) => {
      const on = c.dataset.k === running && !docking;
      c.classList.toggle("docked", on);
      c.classList.toggle("picked", c.dataset.k === pickedId);
      c.setAttribute("r", on ? 7.5 : (O.n > 10 ? 4 : O.n > 7 ? 5 : 6));
    });
    document.querySelectorAll(".halo").forEach((c) => c.classList.toggle("on", c.dataset.k === running && !docking));
    document.querySelectorAll(".model").forEach((l) => l.classList.toggle("docked", l.dataset.k === running && !docking));
    const name = shown ? LA.name(shown) : "";
    const label = short(name) || "STANDBY";
    const cn = $("coreName"); cn.textContent = label;
    cn.setAttribute("font-size", label.length <= 8 ? 15 : label.length <= 11 ? 12.5 : 10);
    const state = docking ? "Loading" : R.rec ? "Listening" : running ? "Loaded" : "No model";
    if (!docking) $("coreState").textContent = state.toUpperCase();
    $("dockState").textContent = shown ? `${name}: ${state.toLowerCase()}` : "No model loaded";
    $("orbitTitle").textContent = docking ? `Loading ${name}` : running ? `${name} is loaded` : "No model loaded";
    $("stripState").textContent = state;
    $("stripModel").textContent = shown ? name : "none";
    $("stripMode").textContent = R.mode === "auto" ? "auto" : "manual";
    $("led").className = "led" + (docking ? " busy" : R.rec ? " rec" : running ? " on" : "");
    $("stripBusy").textContent = st.busy === "tuning" ? "Optimising" : st.busy === "testing" ? "Testing quality" : st.busy === "downloading" ? "Downloading" : "";
    $("stopModelBtn").disabled = !running || !!LA.rail.locked || st.busy === "testing" || st.busy === "tuning";
  };
})();
