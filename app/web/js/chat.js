/* Chat: automatic or manual model, streaming answers, pictures, voice switch, microphone, the lines and the Details panel. */
(function () {
  "use strict";
  const LA = window.LA, $ = LA.$, h = LA.h;
  const S = { mode: "auto", convKey: null, history: [], shown: [], conv: {}, want: null, image: null, busy: false, abort: null, rec: null, micStarting: false, sig: "", voiceBusy: false, used: null, last: null, live: null, statsFor: null, written: 0, est: false };
  const icon = (id, name) => $(id).firstElementChild.setAttribute("href", "#i-" + name);

  /* ---------- small markdown: nodes, never markup ---------- */
  const MARKS = /`([^`]+)`|\*\*([^*]+)\*\*|(^|[\s(])\*([^*\s][^*]*)\*/g;
  function inline(s) {
    const out = [];
    let at = 0;
    for (const m of s.matchAll(MARKS)) {
      out.push(s.slice(at, m.index) + (m[3] || ""), m[1] ? h("code", { text: m[1] }) : m[2] ? h("strong", null, inline(m[2])) : h("em", null, inline(m[4])));
      at = m.index + m[0].length;
    }
    return out.concat(s.slice(at)).filter((x) => x !== "");
  }
  function codeBox(part, done) {
    const nl = part.indexOf("\n"), tag = nl < 0 ? "" : part.slice(0, nl).trim().split(/\s/)[0], text = (nl < 0 ? part : part.slice(nl + 1)).replace(/\n$/, "");
    return h("div", { class: "code" }, h("div", { class: "code-head" }, h("span", { text: LA.codeName(tag) }), done ? copyBtn("Copy the code", text, "Copy").reverse() : null),
      h("pre", { tabindex: done ? "0" : null, "aria-label": done ? "Code" : null }, h("code", null, done ? LA.code(text, tag) : text)));
  }
  function md(src, done) {
    const out = [];
    src.split(/```/).forEach((part, i) => {
      if (i % 2) { out.push(codeBox(part, done)); return; }
      let list = null, para = [];
      const flushP = () => { if (para.length) { out.push(h("p", null, para.map((x, n) => [n ? h("br") : null, inline(x)]))); para = []; } };
      const flushL = () => { if (list) { out.push(h(list.t, null, list.items.map((x) => h("li", null, inline(x))))); list = null; } };
      part.split("\n").forEach((line) => {
        const hd = line.match(/^(#{1,4})\s+(.*)$/), ul = line.match(/^\s*[-*]\s+(.*)$/), ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
        if (hd) { flushP(); flushL(); out.push(h("h" + Math.min(hd[1].length + 2, 5), null, inline(hd[2]))); }
        else if (ul || ol) { flushP(); const t = ul ? "ul" : "ol"; if (!list || list.t !== t) { flushL(); list = { t, items: [] }; } list.items.push((ul || ol)[1]); }
        else if (!line.trim()) { flushP(); flushL(); }
        else { flushL(); para.push(line); }
      });
      flushP(); flushL();
    });
    return out;
  }
  /* Colours and Copy come when the answer is complete: until then its code changes with every word. */
  const fill = (box, text, done) => LA.clear(box).append(...md(text, done));

  function hint(text, error) { const t = text || ""; if ($("hint").textContent !== t) $("hint").textContent = t; $("hint").classList.toggle("error", !!error); }
  const tell = (text, error) => (document.body.dataset.view === "chat" ? hint : LA.toast)(text, error);        // the side bar is there on the Models page too
  let follow = true, hands = 0, dragging = false, lastTop = 0;
  // "instant": a smooth scroll is still moving when the reader scrolls up, and its late
  // scroll events would read as "back at the bottom" and switch the following on again.
  function scrollDown(force) { if (force) follow = true; if (!follow) return; const t = $("thread"); t.scrollTo({ top: t.scrollHeight, behavior: "instant" }); }
  const slim = matchMedia("(max-width: 780px)");
  const models = () => (LA.state ? LA.state.installed : []);
  const blind = (id) => {
    const m = LA.model(id) || {}, name = LA.name(id);
    return m.pictures === "engine" ? `${name} reads pictures only with a newer engine. Update the engine in Settings.`
      : m.pictures === "add" ? `${name} needs its picture part for this. Add it on the Models page.`
        : `${name} cannot read pictures. Choose a model that reads pictures, or switch to Auto.`;
  };
  const vision = (id) => { const m = LA.model(id); return !!(m && (m.vision || (m.roles || []).includes("vision"))); };
  const voiceOn = () => { const v = LA.state && LA.state.voice; return !!(v && v.installed && v.enabled); };

  /* ---------- the lines: they show what is really happening ---------- */
  const lines = new LA.Strands($("lines"), { gap: 3.2, width: 1.5 }), hero = new LA.Strands($("hero"), { gap: 8, width: 2.6, wide: true });
  function phase(p) { S.phase = p; $("thread").setAttribute("aria-busy", String(p === "write")); paintLines(); }      // a screen reader waits until the words are complete
  function paintLines() {
    const st = LA.state || {}, loading = LA.docking(), id = loading || st.running, m = LA.model(id);
    const state = S.rec ? "listen" : LA.rail.docking ? "wake" : S.phase || (loading ? "wake" : st.running ? "rest" : "sleep"), sig = state + ":" + (id || "");
    if (sig === S.lines) return;
    S.lines = sig;
    const look = { n: m ? LA.strandsOf(m) : 3, h: LA.hue(m), level: 1 };
    lines.set(state, look);
    hero.set(state === "sleep" ? "rest" : state, m ? look : { ...look, n: 6 });                             // the empty page is never grey
  }
  $("empty").addEventListener("pointermove", (e) => { const r = $("hero").getBoundingClientRect(); hero.pointer({ x: e.clientX - r.left, y: e.clientY - r.top }); });
  $("empty").addEventListener("pointerleave", () => hero.pointer(null));

  /* ---------- the empty page ---------- */
  const STARTERS = [["reason", "Why does my button fire twice?"], ["coder", "Write a driver for an SPI sensor"], ["vision", "What is wrong in this schematic?"], ["chat", "Help me answer an email politely"]];
  function fresh(on) {
    $("chatView").classList.toggle("fresh", on);
    $("empty").hidden = $("starters").hidden = !on; $("chatTitle").hidden = on;
  }
  function paintStarters() {
    LA.clear($("starters")).append(...STARTERS.filter(([role]) => models().some((m) => (m.roles || []).includes(role))).map(([role, text]) =>
      h("button", { type: "button", onclick: () => { const own = $("input").value.trim(); $("input").value = !own || STARTERS.some((s) => s[1] === own) ? text : own + "\n" + text; autoGrow(); updateSend(); $("input").focus(); if (role === "vision") $("file").click(); } },
        LA.sign({ roles: [role], intelligence: 1 }, 24), h("span", { text }))));
  }

  /* ---------- choosing the model ---------- */
  function buildRail() {
    const list = models();
    const sig = list.map((m) => [m.model_id, m.name, m.tuned, Math.round(m.gen_tps || 0), m.intelligence, m.roles, LA.scoreText(m.quality)].join(":")).join("|");
    if (sig === S.sig) return;
    S.sig = sig;
    if (S.mode !== "auto" && !list.some((m) => m.model_id === S.mode)) S.mode = "auto";
    const row = (k, m, name, use, badge) => h("label", { class: "model", "data-k": k, style: `--h:${LA.hue(m)}` },
      LA.sign(m, 36), h("input", { type: "radio", name: "model", value: k, checked: k === S.mode, onchange: () => { S.mode = k; LA.paintRail(); applyThinking(); paintInfo(); } }),
      h("span", null, h("b", null, name, h("em", { class: "tag", text: "Loaded" })), h("i", null, badge, use)));
    const box = LA.clear($("models"));
    box.append(row("auto", null, "Auto", "Picks a model from your first prompt"));
    list.forEach((m) => {
      const words = [LA.roleWords(m), m.uncensored ? "uncensored" : ""].filter(Boolean).join(" · ");
      const scores = LA.scoreText(m.quality), use = [words, m.gen_tps ? [words ? " · " : "", h("span", { class: "num", text: String(Math.round(m.gen_tps)) }), " tokens/s"] : "", scores ? (words || m.gen_tps ? " · " : "") + scores : ""];
      const badge = m.tuned ? null : h("span", { class: "badge notopt mini", tabindex: "0", title: "Not optimised for this computer yet. Open Models to optimise it.", text: "Not optimised" });
      box.append(row(m.model_id, m, m.name, use, badge));
    });
    $("uncensoredRow").hidden = !list.some((m) => m.uncensored);
    paintStarters();
  }
  function paintPickers() {
    const m = S.mode !== "auto" ? LA.model(S.mode) : null, of = m || (S.convKey && LA.model(S.convKey)), name = m ? m.name : "Auto";
    const think = of && of.thinking === false ? "none" : { off: "Off", short: "Short", long: "Long" }[S.think], sig = [S.mode, name, think].join("|");
    if (sig === S.picks) return;
    S.picks = sig;
    LA.clear($("pickModel")).append(LA.sign(m, 24), h("span", { class: "sr", text: "Model: " }), h("span", { text: name }), LA.icon("down"));
    LA.clear($("pickThink")).append(...(think === "none" ? [h("span", { text: "No thinking" })] : [h("span", { class: "think-word", text: "Thinking: " }), h("span", { text: think })]), LA.icon("down"));
  }

  /* ---------- voice switch ---------- */
  function applyVoice() {
    const v = LA.state.voice, sw = $("voiceSwitch"), hintEl = $("voiceHint");
    const say = v.installed + ":" + v.enabled;
    sw.disabled = !v.installed;                                     // not while it is being saved: that would lose the keyboard
    sw.checked = !!(v.installed && v.enabled);
    if (S.voiceSaid !== say) {
      S.voiceSaid = say; LA.clear(hintEl);
      if (!v.installed) hintEl.append("Not installed. You can add it from the ", h("a", { href: "#/models", text: "Models page" }), ".");
      else if (v.enabled) hintEl.append("Press the microphone, speak French or English, press it again. Your words arrive in the box in English. The first time takes longer: the speech model loads.");
      else hintEl.append("Off. You type your prompts and no speech model is kept in memory.");
    }
    const usable = voiceOn();
    $("mic").hidden = !usable;
    $("input").placeholder = usable && !slim.matches ? "Ask anything, or press the microphone" : "Ask anything";
    if (!usable && S.rec) S.rec.recorder.stop();
  }
  $("voiceSwitch").addEventListener("change", async () => {
    if (S.voiceBusy) { applyVoice(); return; }
    const want = $("voiceSwitch").checked;
    S.voiceBusy = true;
    try {
      await LA.api("/api/voice", { enabled: want });
      tell(want ? "Voice is on." : "Voice is off. The speech model was removed from memory.");
    } catch (e) { tell(e.message, true); }
    S.voiceBusy = false;
    await LA.refresh(); applyVoice();
  });

  /* ---------- thinking choice ---------- */
  const THINK_OFF = "Answers at once, without thinking first.";
  const thinkRadios = () => document.querySelectorAll('#thinkGroup input[name="thinking"]');
  S.think = ["off", "short", "long"].includes(LA.store.get("la.thinking")) ? LA.store.get("la.thinking") : "short";
  function thinkText(choice, caps, known) {
    if (choice === "off") return THINK_OFF;
    const n = caps && caps[choice];
    if (!n) return "";
    return `Thinks up to ${n.toLocaleString("en-US")} tokens before answering${known ? "" : ", less on some models"}.`;
  }
  function applyThinking() {
    // the caps come from the server, which works them out per model exactly as it sends them
    const id = S.mode !== "auto" ? S.mode : S.convKey, m = id ? LA.model(id) : null, none = !!(m && m.thinking === false);
    const caps = m ? m.thinking_caps : LA.state && LA.state.thinking_caps;
    thinkRadios().forEach((r) => {
      r.disabled = none; r.checked = r.value === S.think;
      r.parentElement.querySelector("small").textContent = none ? "" : thinkText(r.value, caps, !!m);
    });
    $("thinkHint").textContent = none ? "This model has no thinking mode." : "Thinking helps with hard questions, and the answer takes longer.";
    paintPickers();
  }
  thinkRadios().forEach((r) => r.addEventListener("change", () => { S.think = r.value; LA.store.set("la.thinking", S.think); applyThinking(); paintInfo(); }));

  /* ---------- Details panel ---------- */
  const narrow = matchMedia("(max-width: 1180px)");
  const infoKey = () => (narrow.matches ? "la.info.narrow" : "la.info");
  const num = (v) => typeof v === "number" && isFinite(v) && v >= 0;
  const fmtN = (v) => (num(v) ? Math.round(v).toLocaleString("en-US") : "-");
  const ctxOf = (m) => (m && num(m.ctx) && m.ctx ? m.ctx : 8192);                   // 8192: what the server uses when a model has no size saved
  function applyInfo() {
    const open = LA.store.get(infoKey()) === "1";
    $("info").hidden = !open; $("infoToggle").setAttribute("aria-expanded", String(open));
  }
  document.querySelectorAll("#info details").forEach((d) => {
    const k = "la.sec." + d.dataset.sec, v = LA.store.get(k);
    if (v) d.open = v === "1";
    d.addEventListener("toggle", () => LA.store.set(k, d.open ? "1" : "0"));
  });
  const openInfo = (open) => { LA.store.set(infoKey(), open ? "1" : "0"); applyInfo(); };
  $("infoToggle").addEventListener("click", () => openInfo($("info").hidden));
  $("info").addEventListener("keydown", (e) => { if (e.key === "Escape" && !e.defaultPrevented) { openInfo(false); $("infoToggle").focus(); } });
  narrow.addEventListener("change", applyInfo);
  applyInfo();
  const wave = LA.wave(0, 280, 14, 6, 80, 0), usedLine = LA.svg("path", { d: wave, class: "used", pathLength: "100" });
  $("infoBar").append(LA.svg("svg", { viewBox: "0 0 280 28", "aria-hidden": "true" }, LA.svg("path", { d: wave }), usedLine));
  function paintInfo() {
    const id = S.mode !== "auto" ? S.mode : S.convKey, m = id ? LA.model(id) : null;
    if (S.statsFor !== id) { S.statsFor = id; S.used = null; S.last = null; S.est = false; }      // numbers of another model say nothing about this one
    const a = (S.live && S.live.id === id ? S.live : S.last) || {};
    const size = m ? ctxOf(m) : null;
    const used = num(S.used) ? S.used : null, part = used !== null && size ? used / size : null;
    $("infoCtx").textContent = used === null ? "No answer yet" : (S.est ? "about " : "") + (size ? `${fmtN(used)} of ${fmtN(size)} tokens` : `${fmtN(used)} tokens`);
    $("infoPct").textContent = part === null ? "" : Math.round(part * 100) + "%";
    const bar = $("infoBar");
    const full = part !== null && part >= 0.8, pages = size ? LA.fmt.pages(size) : 0;
    bar.classList.toggle("warn", full);
    bar.setAttribute("aria-label", part === null ? "No answer yet" : `${Math.round(part * 100)}% of the context used`);
    usedLine.style.display = part === null ? "none" : ""; usedLine.style.strokeDasharray = `${Math.min(100, (part || 0) * 100).toFixed(1)} 200`;
    $("infoWarn").hidden = !full;
    $("memSay").textContent = part === null ? "" : full ? `Memory ${Math.round(part * 100)}% full` : `${Math.min(pages, LA.fmt.pages(size - used))} of ${pages} pages of memory left`;
    $("memSay").classList.toggle("warn", full);
    $("infoOut").textContent = fmtN(a.out);
    $("infoThinkRow").hidden = !num(a.think); $("infoThink").textContent = fmtN(a.think);
    $("infoSpeed").textContent = num(a.speed) && a.speed ? Math.round(a.speed) + " tokens/s" : "-";
    $("infoSecs").textContent = num(a.secs) ? a.secs.toFixed(a.secs < 10 ? 1 : 0) + " s" : "-";
    $("infoRead").textContent = fmtN(a.read);
    $("infoModel").textContent = m ? m.name || id : "Not chosen yet";
    $("infoSize").textContent = size ? fmtN(size) + " tokens" : "-";
    $("infoTuned").textContent = m ? (m.tuned ? "Optimised" : "Not optimised") : "-";
    const cap = m && m.thinking_caps ? m.thinking_caps[S.think] : null;
    $("infoThinkSet").textContent = !m ? "-" : m.thinking === false ? "No thinking mode" : S.think === "off" ? "Off"
      : (S.think === "long" ? "Long" : "Short") + (num(cap) ? `, up to ${fmtN(cap)} tokens` : "");
    $("infoMsgs").textContent = fmtN(S.history.filter((m) => m.role === "user" || (m.role === "assistant" && !m.tool_calls)).length);   // the model's file actions are not messages
    $("infoTotal").textContent = fmtN(S.written);
    paintCompact();
  }
  function keepStats(st) {
    // called only when the exchange stays in the conversation
    S.live = null; if (!st) { paintInfo(); return; }
    const u = st.usage, est = S.est; S.est = false;
    if (u && num(u.prompt_tokens) && num(u.completion_tokens)) { st.out = u.completion_tokens; st.read = u.prompt_tokens; S.used = u.prompt_tokens + u.completion_tokens; }
    // no final count from the engine: its running count leaves out what it remembered from the turn before, so it may only raise the value
    else if (num(st.readNow) && num(st.out)) S.used = Math.max(S.statsFor === st.id && num(S.used) && !est ? S.used : 0, st.readNow + st.out);
    else if (S.statsFor !== st.id) S.used = null;
    else S.est = est;                                                                // no count at all: an estimate stays one
    if (num(st.out)) S.written += st.out;
    S.statsFor = st.id; S.last = st; paintInfo();
  }

  /* ---------- environments: instructions, memory and a folder (the server builds the system message) ---------- */
  const E = { list: [], chips: [], files: null, toolsBusy: false };
  S.env = LA.store.get("la.env") || "";
  const envNow = () => E.list.find((x) => x.id === S.env) || null;
  const shortPath = (p) => (p.length > 30 ? p.slice(0, 12) + "…" + p.slice(-17) : p);
  const editing = () => !$("envPanel").hidden;
  function envMsg(text, bad) { $("envMsg").textContent = text || ""; $("envMsg").classList.toggle("bad", !!bad); }
  async function loadEnvs() {
    try { E.list = (await LA.api("/api/envs")).environments || []; } catch (e) { envMsg(e.message, true); return; }
    if (S.env && !envNow()) setEnv(""); else paintEnv();
    return true;
  }
  function setEnv(id) {
    S.env = id || "";
    if (S.env) LA.store.set("la.env", S.env); else LA.store.del("la.env");
    E.chips = []; paintChips(); closePick(false); paintEnv();          // chips came from the other environment's folder
  }
  function keepEnv(env) { const i = E.list.findIndex((x) => x.id === env.id); if (i < 0) E.list.push(env); else E.list[i] = env; }
  const TOOLS_NOTE = "The model can read and search the text files in this folder. It asks before every change. It cannot delete files or run programs.";
  function paintEnv() {
    const e = envNow(), sel = $("envSelect");
    LA.clear(sel).append(h("option", { value: "", text: "No environment" }), ...E.list.map((x) => h("option", { value: x.id, text: x.name })));
    sel.value = S.env; sel.disabled = editing();
    $("envRows").hidden = !e || editing(); $("envActions").hidden = editing();
    $("envRename").hidden = !e; $("envDelete").hidden = !e;
    if (e) {
      $("envFolder").textContent = e.folder ? shortPath(e.folder) : "None"; $("envFolder").title = e.folder;
      $("envInstr").textContent = e.instructions ? `Set, ${e.instructions.length.toLocaleString("en-US")} characters` : "None";
      $("envMem").textContent = !e.memory.length ? "None" : e.memory.length === 1 ? "1 note" : `${e.memory.length} notes`;
    }
    $("headEnv").hidden = !e; LA.clear($("headEnv")).append(LA.icon("folder"), h("span", { text: e ? e.name : "" }));
    paintAttach();
    $("envToolsRow").hidden = !e || editing();
    if (e) {
      $("envTools").checked = !!e.tools; $("envTools").disabled = !e.folder || E.toolsBusy;
      $("envToolsNote").textContent = (e.folder ? "" : "Choose a folder first. ") + TOOLS_NOTE;
    }
  }
  $("envTools").addEventListener("change", async () => {
    const want = $("envTools").checked; E.toolsBusy = true; paintEnv();
    try {
      keepEnv(await update({ tools: want }));
      envMsg(want ? "The model can now read the files in this folder. You approve every change." : "The model can no longer read or change the files in this folder.");
    } catch (e) { envMsg(e.message, true); }
    E.toolsBusy = false; paintEnv(); $("envTools").focus();
  });
  function showPanel(label, nodes, onEscape) {
    envMsg("");
    const panel = LA.clear($("envPanel"));
    panel.setAttribute("role", "group"); panel.setAttribute("aria-label", label);
    panel.append(...nodes); panel.onkeydown = (ev) => { if (ev.key === "Escape") { ev.preventDefault(); onEscape(); } };
    panel.hidden = false; paintEnv();
  }
  function closePanel(focusId) {
    LA.clear($("envPanel")).hidden = true; paintEnv();
    const f = $(focusId); (f && !f.hidden ? f : $("envSelect")).focus();          // back to the button that opened it
  }
  const field = (id, label, input, note) => h("div", { class: "env-field" }, h("label", { for: id, text: label }), h("div", { class: "textbox" }, input), note || null);
  function openEditor(label, fields, save, focusId, select) {
    const err = h("p", { class: "env-msg bad", role: "alert" });
    const ok = h("button", { class: "btn small primary", type: "button" }, "Save");
    ok.addEventListener("click", async () => {
      ok.disabled = true; err.textContent = "";
      try { const env = await save(); keepEnv(env); if (select) setEnv(env.id); closePanel(select ? "envSelect" : focusId); }
      catch (e) { err.textContent = e.message; ok.disabled = false; }
    });
    showPanel(label, [...fields, err, h("div", { class: "env-actions" }, ok, h("button", { class: "btn small", type: "button", onclick: () => closePanel(focusId) }, "Cancel"))],
      () => closePanel(focusId));
    const first = $("envPanel").querySelector("input, textarea"); if (first) first.focus();
    return ok;
  }
  const onEnter = (input, btn) => input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); btn.click(); } });
  const update = async (fields) => (await LA.api("/api/envs/update", Object.assign({ id: S.env }, fields))).environment;
  function editName(isNew) {
    const input = h("input", { type: "text", id: "envNameInput", maxlength: "60", autocomplete: "off", spellcheck: "false", value: isNew ? "" : envNow().name });
    onEnter(input, openEditor(isNew ? "New environment" : "Rename the environment", [field("envNameInput", "Name", input)],
      async () => (isNew ? (await LA.api("/api/envs/create", { name: input.value })).environment : update({ name: input.value })),
      isNew ? "envNew" : "envRename", isNew));
  }
  function editFolder() {
    const input = h("input", { type: "text", id: "envFolderInput", autocomplete: "off", spellcheck: "false", value: envNow().folder, "aria-describedby": "envFolderNote" });
    const note = h("p", { class: "env-msg", id: "envFolderNote", text: "Type or paste the full path of a folder that already exists. Leave it empty for no folder. Zenzlai reads only the files you attach, unless you let the model read and change files there. Choosing another folder turns that off." });
    onEnter(input, openEditor("Folder", [field("envFolderInput", "Folder", input, note)],
      async () => { const env = await update({ folder: input.value.trim() }); E.chips = []; paintChips(); closePick(false); return env; }, "envFolderEdit"));   // chips came from the old folder
  }
  function editInstructions() {
    const area = h("textarea", { id: "envInstrInput", rows: "7", maxlength: "8000", "aria-describedby": "envInstrCount" });
    area.value = envNow().instructions;
    const count = h("p", { class: "env-msg", id: "envInstrCount" });
    const upd = () => { count.textContent = `${area.value.length.toLocaleString("en-US")} of 8,000 characters`; };
    area.addEventListener("input", upd); upd();
    openEditor("Instructions", [field("envInstrInput", "What the model should know or do in this environment", area, count)], () => update({ instructions: area.value }), "envInstrEdit");
  }
  function editMemory() {
    const notes = envNow().memory.slice();
    const list = h("ul", { class: "env-notes", "aria-label": "Memory notes" }), count = h("p", { class: "env-msg" });
    const input = h("input", { type: "text", id: "envNoteInput", maxlength: "500", autocomplete: "off" });
    const add = h("button", { class: "btn small", type: "button" }, "Add the note");
    const draw = () => {
      LA.clear(list).append(...(notes.length ? notes.map((n, i) => h("li", null, h("span", { text: n }),
        h("button", { class: "btn small quiet", type: "button", "aria-label": "Remove the note: " + n.slice(0, 60), onclick: () => { notes.splice(i, 1); draw(); input.focus(); } }, "Remove")))
        : [h("li", { class: "none", text: "No notes yet." })]));
      count.textContent = `${notes.length} of 50 notes`; add.disabled = notes.length >= 50;
    };
    add.addEventListener("click", () => { const t = input.value.trim(); if (t && notes.length < 50) { notes.push(t); input.value = ""; draw(); } input.focus(); });
    onEnter(input, add); draw();
    openEditor("Memory", [list, field("envNoteInput", "New note", input), h("div", { class: "env-actions" }, add), count],
      () => update({ memory: notes.concat(input.value.trim() ? [input.value.trim()] : []) }), "envMemEdit");     // a typed note not yet added is kept too
  }
  function askDelete() {
    const e = envNow();
    const yes = h("button", { class: "btn small danger", type: "button" }, "Delete");
    yes.addEventListener("click", async () => {
      yes.disabled = true;
      try {
        await LA.api("/api/envs/delete", { id: e.id });
        E.list = E.list.filter((x) => x.id !== e.id); setEnv(""); closePanel("envSelect");
        envMsg(`“${e.name}” was deleted. Its folder and files were not touched.`);
      } catch (err) { yes.disabled = false; envMsg(err.message, true); }
    });
    showPanel("Delete the environment", [h("div", { class: "confirm", role: "alertdialog", "aria-label": "Confirm deleting the environment", "aria-describedby": "envDelText" },
      h("span", { id: "envDelText", text: `Delete the environment “${e.name}”? Its instructions and memory notes are lost. Its folder and the files in it are not touched.` }),
      h("div", { class: "env-actions" }, yes, h("button", { class: "btn small", type: "button", onclick: () => closePanel("envDelete") }, "Cancel")))],
      () => closePanel("envDelete"));
    yes.focus();
  }
  $("envSelect").addEventListener("change", () => { envMsg(""); setEnv($("envSelect").value); });
  $("envNew").addEventListener("click", () => editName(true));
  $("envRename").addEventListener("click", () => editName(false));
  $("envDelete").addEventListener("click", askDelete);
  $("envFolderEdit").addEventListener("click", editFolder);
  $("envInstrEdit").addEventListener("click", editInstructions);
  $("envMemEdit").addEventListener("click", editMemory);

  /* ---------- files from the environment's folder ---------- */
  const MAX_FILES = 5;
  const kb = (n) => (n < 1024 ? n + " B" : Math.round(n / 1024) + " KB");
  function pickNote(text, bad) { $("fileNote").textContent = text || ""; $("fileNote").classList.toggle("bad", !!bad); }
  function paintAttach() {
    const e = envNow(), ready = !!(e && e.folder);
    $("attachFile").disabled = !ready || !models().length;
    $("attachFileNote").textContent = ready ? "" : e ? "This environment has no folder yet. Choose one in Details." : "Choose an environment with a folder in Details first.";
  }
  function paintChips() {
    $("fileRow").hidden = !E.chips.length;
    LA.clear($("fileChips")).append(...E.chips.map((f) => h("li", null, h("span", { text: f.path, title: f.path }),
      h("button", { type: "button", "aria-label": "Remove the file " + f.path, onclick: () => { E.chips = E.chips.filter((x) => x !== f); paintChips(); $("addBtn").focus(); } }, "Remove"))));
  }
  function closePick(focus) { $("filePick").hidden = true; if (focus) $("addBtn").focus(); }
  async function openPick() {
    const id = S.env;
    if (E.chips.length >= MAX_FILES) { hint(`At most ${MAX_FILES} files can be attached to one message.`, true); return; }
    $("filePick").hidden = false;
    $("fileFind").value = ""; E.files = null; LA.clear($("fileList")); pickNote("Looking for text files…"); $("fileFind").focus();
    try { const r = await LA.api("/api/envs/files", { id }); if (S.env === id) { E.files = r; paintPick(); } }
    catch (e) { pickNote(e.message, true); }
  }
  function paintPick() {
    const r = E.files; if (!r) return;
    const q = $("fileFind").value.trim().toLowerCase(), hits = r.files.filter((f) => f.path.toLowerCase().includes(q)), shown = hits.slice(0, 100);
    LA.clear($("fileList")).append(...shown.map((f) => h("li", null, h("button", { type: "button", onclick: () => pickFile(f) }, h("span", { text: f.path }), h("small", { text: kb(f.size) })))));
    pickNote(!r.files.length ? "No text files were found in this folder." : !hits.length ? "No file name matches."
      : hits.length > shown.length ? `Showing ${shown.length} of ${hits.length} files. Type to narrow the list.`
        : r.truncated ? `This folder holds more files than can be listed. Only the first ${r.files.length} are shown.` : "");
  }
  async function pickFile(f) {
    if (E.chips.some((x) => x.path === f.path)) { closePick(true); hint("That file is already attached."); return; }
    const id = S.env;
    pickNote(`Reading ${f.path}…`);
    try {
      const r = await LA.api("/api/envs/file", { id, path: f.path });
      if (S.env !== id) return;
      if (E.chips.length >= MAX_FILES) { closePick(true); hint(`At most ${MAX_FILES} files can be attached to one message.`, true); return; }
      E.chips.push({ path: r.path, text: r.text }); paintChips(); closePick(true); hint("");
    } catch (e) { pickNote(e.message, true); }                                     // the list stays open: another file can be chosen
  }
  $("attachFile").addEventListener("click", () => setTimeout(openPick));                 // the focus is in the list before the pop-up closes, so closing does not take it back to +
  $("fileFind").addEventListener("input", paintPick);
  $("fileClose").addEventListener("click", () => closePick(true));
  $("filePick").addEventListener("keydown", (ev) => { if (ev.key === "Escape") { ev.preventDefault(); closePick(true); } });
  function fileBlock(f) {
    // the fence is longer than any run of backticks in the file, so a Markdown file cannot close it early
    const run = (f.text.match(/`+/g) || []).reduce((n, s) => Math.max(n, s.length), 2), fence = "`".repeat(run + 1);
    return `File: ${f.path}\n${fence}\n${f.text.replace(/\n$/, "")}\n${fence}\n\n`;
  }
  function checkFit(id, files) {
    // the same memory size as the Details panel, and a rough 4 characters per token
    const size = ctxOf(LA.model(id)), name = LA.name(id), tok = (f) => Math.ceil(f.text.length / 4);
    const refuse = (text) => Object.assign(new Error(text), { giveBack: true });
    const big = files.find((f) => tok(f) > size);
    if (big) throw refuse(`${big.path} is too large for ${name}: it is about ${fmtN(tok(big))} tokens (a rough estimate), and the model's memory holds ${fmtN(size)}. Remove it, or attach a smaller file.`);
    const total = files.reduce((n, f) => n + tok(f), 0);
    if (total > size) {
      const top = files.reduce((a, b) => (tok(b) > tok(a) ? b : a));
      throw refuse(`Together these files are too large for ${name}: about ${fmtN(total)} tokens (a rough estimate), and the model's memory holds ${fmtN(size)}. The largest is ${top.path}. Remove it or another file.`);
    }
  }

  /* ---------- conversation ----------
     S.history is what the model gets, S.shown what the person sees: one plain item for each thing in the thread.
     A question knows its place in the history (`at`, -1 when only a summary of it is left) and, while the history does not
     hold it word for word, its text with the attached files (`full`). */
  const pair = new WeakMap();                                       // an item and its element, both ways
  const keep = () => LA.talks.keep(S.conv, { model_id: S.convKey || "", env: S.env, written: S.written, history: S.history.slice(),
    shown: S.shown.filter((x) => x.k !== "ai" || x.text).map((x) => ({ ...x })) });      // copies: the conversation goes on while they are written
  function put(x, el, before) {
    pair.set(x, el); pair.set(el, x);
    if (before) { S.shown.splice(S.shown.indexOf(pair.get(before)), 0, x); before.before(el); } else { S.shown.push(x); $("messages").append(el); }
    return el;
  }
  function drop(el) { S.shown = S.shown.filter((x) => x !== pair.get(el)); el.remove(); }
  function addUser(x) {
    fresh(false); if (!S.shown.some((y) => y.k === "me")) $("chatTitle").textContent = x.text;
    const el = h("div", { class: "msg user" }, x.pic ? h("img", { src: x.pic, alt: "Picture you attached" }) : x.pic === "" ? h("p", { class: "env-msg", text: "The picture is missing." }) : null,
      h("div", { class: "bubble" }, x.files.length ? h("span", { class: "bubble-files" }, x.files.map((n) => h("span", { text: n }))) : null, x.text));   // names only: the contents go to the model
    pair.set(x, el); pair.set(el, x); S.shown.push(x);
    $("messages").append(el); scrollDown(true); return el;
  }
  function addAi(id) {
    const x = { k: "ai", model: id, name: LA.name(id), text: "" };
    const el = put(x, aiBox(x)); el.querySelector(".text").append(h("span", { class: "thinking" }, h("span", { class: "tlabel", text: "Reading" })));
    scrollDown(); return el;
  }
  const aiBox = (x) => h("div", { class: "msg ai" }, LA.sign(LA.model(x.model), 32), h("p", { class: "who", text: x.name }), h("div", { class: "text" }), h("div", { class: "after" }, h("div", { class: "stamp" })));
  function stamp(el, x) {
    LA.clear(el.querySelector(".stamp")).append(...(x.end ? [x.end] : [x.speed ? Math.round(x.speed) + " tokens/s" : "", x.secs + " s"].filter(Boolean)).map((text) => h("span", { text })));
    const row = el.querySelector(".after");
    if (row && x.text && !row.querySelector(".icon-btn")) row.prepend(...copyBtn("Copy the answer", x.text));
  }
  const small = (icon, label, go) => h("button", { class: "icon-btn", type: "button", "aria-label": label, title: label, onclick: go }, LA.icon(icon));
  async function copy(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* not allowed here, or not there: the old way */ }
    const at = document.activeElement, box = h("textarea", { class: "sr", tabindex: "-1", "aria-hidden": "true" });
    let ok = false;
    try { box.value = text; document.body.append(box); box.select(); ok = document.execCommand("copy"); } catch { /* said below */ }
    box.remove(); at.focus();
    return ok;
  }
  function copyBtn(label, text, word) {
    const said = h("span", { class: "copied" });
    let timer = 0;
    const go = async () => {
      said.textContent = (await copy(text)) ? "Copied" : "Could not copy";
      clearTimeout(timer); timer = setTimeout(() => { said.textContent = ""; }, 1400);
    };
    return [word ? h("button", { class: "btn small quiet", type: "button", "aria-label": label, onclick: go }, LA.icon("copy"), word) : small("copy", label, go), said];
  }
  /* what the model thought: under one line that opens. It is never sent back to the model. */
  function addThought(el, x) {
    const box = h("details", { class: "think" }, h("summary", null, LA.icon("down"), h("span", { text: "Thoughts" })), h("p", { "aria-live": "off", text: x.thought }));      // not read aloud while it is written
    el.querySelector(".text").before(box);
    if (x.think !== undefined) thoughtDone(el, x);
  }
  function thoughtDone(el, x) {
    el.querySelector(".think summary span").textContent = `Thought for ${Math.max(1, x.think)} s`;
    el.querySelector(".think p").textContent = x.thought;
  }
  function notice(text, error, plain, details) {
    const el = h("div", { class: "notice" + (error ? " error" : plain ? " calm" : ""), role: error ? "alert" : null },
      error || plain ? null : h("span", { class: "spinner" }), h("div", null, text));
    if (details && details.length) el.lastChild.append(h("details", null, h("summary", { text: "Technical details" }), h("pre", { text: details.join("\n") })));
    $("messages").append(el); scrollDown(); return el;
  }
  function addNote(text, error, details) { const x = { k: "note", text, error: !!error }, el = notice(text, error, !error, details); pair.set(x, el); pair.set(el, x); S.shown.push(x); }
  const addLine = (x, before) => put(x, h("p", { class: "tool-line", text: x.text }), before);
  function addMark(x) {
    document.querySelectorAll("#messages .msg, #messages .notice, #messages .compact-mark, #messages .tool-line, #messages .tool-card").forEach((e) => e.classList.add("compacted"));
    const body = h("div", { class: "text" }); fill(body, x.text, true);
    put(x, h("div", { class: "compact-mark" }, h("p", { text: "Conversation compacted. Earlier messages above are summarised for the model." }),
      h("details", null, h("summary", { text: "Show the summary" }), body)));
  }
  /* A big picture part slows a model down, so it is loaded only while the conversation has a picture. */
  const pictured = (list) => list.some((m) => Array.isArray(m.content) && m.content.some((p) => p.type === "image_url"));
  async function ensureModel(id, pic) {
    const st = LA.state, big = !!(LA.model(id) || {}).on_demand, eyes = big && !!pic;
    if (st.running === id && !st.running_old_engine && (!big || !!st.with_pictures === eyes)) return;
    const name = LA.name(id);
    const n = notice(eyes ? `Loading ${name} with its picture part. It answers more slowly while there is a picture in the conversation.`
      : `Loading ${name}. Large models can take a minute or more the first time; any other model is unloaded first.`, false, true);
    LA.rail.docking = id; LA.rail.locked = true; LA.rail.dockStart = Date.now(); LA.paintRail(); paintLines();
    const tick = setInterval(LA.paintRail, 1000);                  // the seconds in the side bar; timers still run in a hidden tab
    try {
      await LA.api("/api/load", eyes ? { model_id: id, pictures: true } : { model_id: id });
    } catch (e) {
      const err = new Error(e.message); err.status = e.status; err.details = e.data && [e.data.detail].concat(e.data.log_tail || []).filter(Boolean); throw err;
    } finally {
      clearInterval(tick); n.remove();
      LA.rail.docking = null; LA.rail.locked = false; await LA.refresh(); LA.paintRail(); paintLines();
    }
  }
  const stopped = () => { if (S.abort.signal.aborted) throw Object.assign(new Error("Stopped"), { name: "AbortError", giveBack: true }); };
  async function send() {
    const text = $("input").value.trim();
    if (!text || S.busy) return;
    const files = E.chips, me = { k: "me", text, files: files.map((f) => f.path), at: S.history.length, full: files.map(fileBlock).join("") + text };
    if (S.image) me.pic = S.image;
    if (S.unchange) S.unchange();                                   // Send in its box would take this question away as well
    $("input").value = ""; autoGrow(); clearImage(); E.chips = []; paintChips();
    await run(me, files);
  }
  /* One question and its answer. With `old` it takes the place of that question, but only when everything is ready to start: until then nothing is taken back. */
  async function run(me, files, old) {
    const { text, pic: image } = me;
    S.busy = true; S.abort = new AbortController(); hint("");
    const userEl = old ? null : addUser(me);
    setSend(true);
    let ai = null, details = null, back = false, note = ""; const acc = { out: "" }, env = S.env || null;
    try {
      if (image && S.mode !== "auto" && (LA.model(S.mode) || {}).pictures) throw new Error(blind(S.mode));
      let id = S.mode !== "auto" ? S.mode : LA.model(S.convKey) ? S.convKey : null;      // it may have been removed since
      if (!id || (image && !vision(id))) {
        if (S.mode !== "auto" && !image) id = S.mode;
        else {
          const r = await LA.api("/api/pick", { text, has_image: !!image, uncensored: $("uncensored").checked });
          stopped();
          if (!r.model_id) throw new Error(r.note || "No installed model can answer this.");
          id = r.model_id;
          if (old) note = r.note; else if (r.note) addNote(r.note);
        }
      }
      if (image && !vision(id)) throw new Error(blind(id));
      checkFit(id, files);
      S.convKey = id; LA.paintRail(); applyThinking(); paintInfo();
      await ensureModel(id, image || pictured(old ? S.history.slice(0, old.at) : S.history));
      stopped();
      if (old) {
        const saved = takeBack(old);
        addUser(me);
        if (note) addNote(note);
        if (saved) addNote("Files that were already changed stay changed.");
      }
      S.history.push({ role: "user", content: image ? [{ type: "image_url", image_url: { url: image } }, { type: "text", text: me.full }] : me.full });
      delete me.full;
      ai = addAi(id); keep();
      let r = await stream(id, ai, acc);
      while (r.pending) {                              // the model asks to change files: the person decides, then the model goes on
        for (const p of r.pending) { S.history.push({ role: "tool", tool_call_id: p.call_id, content: await decide(p, env) }); keep(); }
        hint("");
        stopped();
        r = await stream(id, addAi(id), acc);
      }
      if (r.end) addNote(r.end);
      else S.history.push({ role: "assistant", content: r.text });
      keepStats(acc.st);
    } catch (e) {
      details = e.details;
      closeCalls("Not done: the answer was stopped first. Nothing was changed.");
      const partial = acc.out.trim(), el = acc.el;
      if (el && partial) {
        // Stop (or a dropped connection) after some text: keep the question and what was shown, so "continue" has a thread to follow
        fill(el.querySelector(".text"), acc.out, true);
        const x = pair.get(el); x.end = e.name === "AbortError" ? "Stopped" : "Interrupted"; stamp(el, x);
        S.history.push({ role: "assistant", content: acc.out });
        keepStats(acc.st);
      } else {
        if (el) drop(el);
        const last = S.history[S.history.length - 1];
        if (last && last.role === "user") { S.history.pop(); me.full = textOf(last.content); }
        S.live = null; paintInfo();
        if (old && !ai) back = true;                      // not started: the old question and its answer are still there
        else if ((e.status === 409 || e.giveBack) && !ai) {  // refused before anything started (busy server, files too large): give the text and files back
          back = true;
          drop(userEl); $("input").value = [text, $("input").value.trim()].filter(Boolean).join("\n"); autoGrow(); if (image && !S.image) setImage(image);
          if (!S.history.length && e.name === "AbortError") { LA.clear($("messages")); S.shown = []; fresh(true); }
          E.chips = files.concat(E.chips.filter((x) => !files.some((f) => f.path === x.path))).slice(0, MAX_FILES); paintChips();
        }
      }
      if (e.status === 400) loadEnvs();                // e.g. the environment was deleted in another tab
      if (e.name === "AbortError") hint(""); else if (back) notice(e.message, true, false, details); else addNote(e.message, true, details);
    } finally { S.busy = false; S.abort = null; phase(null); setSend(false); updateSend(); if (!back) keep(); LA.paintRail(); toBox(); LA.refresh(); }
  }
  /* The keyboard goes back to the box, unless the person is busy with something outside the conversation, or changes a question in it. */
  function toBox() {
    const a = document.activeElement;
    if (!a || a === document.body || a.disabled || a === $("send") || ($("messages").contains(a) && !a.matches("textarea"))) $("input").focus();
  }

  /* ---------- the last question once more, as it was or changed ---------- */
  const inHistory = (me) => (S.history[me.at] || {}).role === "user";
  function takeBack(me) {
    const all = [...$("messages").children], from = S.shown.indexOf(me), saved = S.shown.slice(from).some((x) => x.saved);
    all.slice(all.indexOf(pair.get(me))).filter((e) => !e.classList.contains("compact-mark")).forEach((e) => e.remove());
    S.shown = S.shown.filter((x, i) => i < from || x.k === "mark");
    S.history = S.history.slice(0, me.at); estimate();
    return saved;
  }
  async function redo(me, text) {
    if (S.busy) return;
    const full = me.full !== undefined ? me.full : textOf(S.history[me.at].content), head = full.slice(0, full.length - me.text.length);      // the attached files stand before the question
    const next = { k: "me", text, files: me.files, at: me.at, full: head + text };
    if (me.pic) next.pic = me.pic;
    $("input").focus();
    await run(next, head ? [{ path: me.files.join(", "), text: head }] : [], me);
  }
  function change(me) {
    const el = pair.get(me), bubble = el.querySelector(".bubble");
    const area = h("textarea", { rows: "3", "aria-label": "Change my question" }), send = h("button", { class: "btn small primary", type: "button" }, "Send");
    let going = false;
    const shut = S.unchange = () => { box.remove(); bubble.hidden = false; S.unchange = null; };
    const close = () => {
      if (going && S.abort) S.abort.abort();                        // it was already on its way
      shut(); paintRedo(); (el.querySelector(".redo .icon-btn") || $("input")).focus();
    };
    const box = h("div", { class: "change" }, area, h("div", { class: "env-actions" }, send, h("button", { class: "btn small", type: "button", onclick: close }, "Cancel")));
    send.addEventListener("click", async () => {
      const text = area.value.trim();
      if (!text || S.busy || !box.isConnected) return;
      going = true; await redo(me, text); going = false;
      if (box.isConnected) area.focus();                            // it could not start: what was written stays
    });
    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send.click(); } else if (e.key === "Escape") { e.preventDefault(); close(); }
    });
    area.value = me.text; bubble.hidden = true; el.append(box); paintRedo(); area.focus();
  }
  function paintRedo() {
    document.querySelectorAll("#messages .redo").forEach((b) => b.remove());
    const me = S.shown.filter((x) => x.k === "me").pop();
    if (S.busy || !me || me.at < 0 || (me.full === undefined && !inHistory(me))) return;
    const el = pair.get(me);
    if (el.querySelector(".change")) return;
    const answer = S.shown.slice(S.shown.indexOf(me)).filter((x) => x.k === "ai").pop(), row = answer && pair.get(answer).querySelector(".after");
    const again = small("again", "Ask again", () => redo(me, me.text));
    el.append(h("div", { class: "redo" }, small("pen", "Change my question", () => change(me)), row ? null : again));
    if (row) row.append(h("span", { class: "redo" }, again));
  }
  async function stream(id, el, acc, over) {
    if (!S.abort) S.abort = new AbortController();                 // one for the whole answer: file actions and approvals included
    acc.el = el; acc.out = ""; phase("read");
    const t0 = Date.now();                                          // the wait for the first word counts too
    const r = await fetch("/api/chat", { method: "POST", body: JSON.stringify(Object.assign({ model_id: id, messages: S.history, thinking: S.think, environment: S.env || null }, over)), signal: S.abort.signal });
    if (!r.ok) { const err = new Error((await r.json().catch(() => ({}))).error || "The model did not answer."); err.status = r.status; throw err; }
    const reader = r.body.getReader(), dec = new TextDecoder(), res = {};
    let buf = "", out = "", speed = 0, started = 0, thought = false, box = el.querySelector(".text"), x = pair.get(el) || {}, began = 0, spent = 0;   // no item: a summary
    if (acc.thought && !over) { Object.assign(x, acc.thought); acc.thought = null; addThought(el, x); spent = x.think; }      // from before the person decided
    const st = (acc.st = S.live = { id });
    const rested = () => { if (!thought || !began) return; spent += (Date.now() - began) / 1000; began = 0; x.think = Math.round(spent); thoughtDone(el, x); };
    const own = (z) => {                                            // the server's own lines: file actions, approvals, limits
      if (z.error) throw new Error(z.error);
      (z.add || []).forEach((m) => {
        S.history.push(m);
        if (!m.tool_calls) return;
        rested();
        // what the model wrote before asking stays as its own message; what it writes next gets a new one
        if (out.trim()) { fill(box, out, true); el = acc.el = addAi(id); box = el.querySelector(".text"); x = pair.get(el); spent = 0; }
        else { const t = el.querySelector(".tlabel"); if (t) t.textContent = "Working with files"; }
        out = acc.out = ""; thought = false; phase("read");
      });
      if (z.line) addLine({ k: "line", text: z.line }, el);
      if (z.approve) res.pending = z.approve;
      if (z.end) res.end = z.end;
    };
    for (;;) {
      let value, done;
      try { ({ value, done } = await reader.read()); } finally { st.secs = (Date.now() - t0) / 1000; }
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n"); buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data:") || line.includes("[DONE]")) continue;
        let j; try { j = JSON.parse(line.slice(5)); } catch { continue; }
        if (!j || typeof j !== "object") continue;
        if (j.zenzlai) { own(j.zenzlai); paintInfo(); scrollDown(); continue; }
        const t = j.timings || {};
        if (t.predicted_per_second) speed = st.speed = t.predicted_per_second;
        if (num(t.predicted_n)) st.out = t.predicted_n;
        if (num(t.prompt_n)) st.readNow = t.prompt_n;
        if (j.usage) st.usage = j.usage;
        const d = (j.choices && j.choices[0] && j.choices[0].delta) || {};
        if (d.content && !out && thought && num(t.predicted_n)) st.think = t.predicted_n;
        if (d.reasoning_content && !out && !thought) {
          thought = true; phase("think");
          if (!over) {
            const label = box.querySelector(".tlabel"); if (label) label.textContent = "";      // the line that opens says it now
            x.thought = x.thought ? x.thought + "\n\n" : ""; began = Date.now();
            if (!el.querySelector(".think")) addThought(el, x);
            el.querySelector(".think summary span").textContent = "Thinking"; el.querySelector(".think p").textContent = x.thought;
          }
        }
        if (d.reasoning_content && thought && !over) { x.thought += d.reasoning_content; el.querySelector(".think p").append(d.reasoning_content); scrollDown(); }
        if (d.content) { if (!out) { rested(); started = Date.now(); phase("write"); } out += d.content; acc.out = x.text = out; fill(box, out); scrollDown(); }
        paintInfo();
      }
    }
    if ((res.pending || res.end) && !out.trim()) {
      rested(); if (res.pending && x.thought) acc.thought = { thought: x.thought, think: x.think };
      drop(el); acc.el = null; return res;
    }
    if (!out.trim()) throw Object.assign(new Error("The model returned no answer text. It may have used its whole budget thinking; set Thinking to Off or Short and try again, or choose another model."), { empty: true });
    x.speed = speed; x.secs = Math.round((Date.now() - started) / 1000); fill(box, out, true); stamp(el, x);
    res.text = out; return res;
  }

  /* ---------- changes the model asks for: a card in the thread, nothing written before Apply ---------- */
  let cards = 0;
  const nLines = (n) => (n === 1 ? "1 line" : `${n} lines`), lineCount = (s) => nLines(s ? s.replace(/\n$/, "").split("\n").length : 0);
  const textBox = (label, text) => h("div", { class: "tool-box" }, h("span", { text: label }), h("pre", { tabindex: "0", "aria-label": label, text: text || "(empty)" }));
  function addCard(x, ask, ...rest) {
    const n = ++cards;
    if (ask) ask.setAttribute("id", `tc${n}d`);
    return put(x, h("div", { class: "tool-card", role: "group", tabindex: "-1", "aria-labelledby": `tc${n}`, "aria-describedby": ask && `tc${n}d` },
      h("p", { class: "tool-title", id: `tc${n}`, text: x.title }), ask, ...x.boxes.map(([label, text]) => textBox(label, text)), ...rest));
  }
  function decide(p, env) {
    const title = p.action === "create" ? `New file: ${p.path}` : p.action === "replace" ? `Replace the whole file ${p.path}` : `Change in ${p.path}`;
    const boxes = p.action === "edit" ? [["Before", p.old_text], ["After", p.new_text]]
      : p.action === "create" ? [[`New file, ${lineCount(p.content)}`, p.content]]
        : [[`New content, ${lineCount(p.content)} (the file now has ${nLines(p.old_lines)}, ${kb(p.old_size)})`, p.content]];
    const x = { k: "edit", title, boxes, said: "" };                  // what was asked and what came of it, never what is needed to do it
    const apply = h("button", { class: "btn small primary", type: "button" }, "Apply"), refuse = h("button", { class: "btn small", type: "button" }, "Refuse");
    const note = h("p", { class: "env-msg", role: "status" }), actions = h("div", { class: "env-actions" }, apply, refuse);
    const ask = h("p", { text: "The model asks to make this change. Nothing is saved until you press Apply." });
    const card = addCard(x, ask, actions, note);
    scrollDown(); card.focus(); phase(null); keep();
    hint("The model asks to change a file. Apply or refuse it in the conversation.");
    return new Promise((done, fail) => {
      const signal = S.abort.signal;
      let saving = false;
      const settle = (text, focus) => { apply.remove(); refuse.remove(); ask.remove(); card.removeAttribute("aria-describedby"); signal.removeEventListener("abort", stop); note.textContent = x.said = text; if (focus) card.focus(); };
      const stop = () => { if (saving) return; settle("Stopped. Nothing was changed."); fail(Object.assign(new Error("Stopped"), { name: "AbortError" })); };   // a save already sent finishes
      if (signal.aborted) return stop();
      signal.addEventListener("abort", stop);
      refuse.addEventListener("click", () => { settle("Refused. Nothing was changed.", true); done("The user refused this change. Nothing was changed."); });
      apply.addEventListener("click", async () => {
        saving = true; apply.disabled = refuse.disabled = true; note.textContent = "Saving…";
        x.said = "Apply was pressed, but its result was not recorded. Look at the file to see whether it was changed."; keep();
        try {
          const r = await LA.api("/api/envs/apply", { id: env, name: p.name, arguments: p.arguments, expect: p.expect });
          settle("Saved.", true); x.saved = true; offerUndo(actions, note, env, r.undo, x); done(r.result);
        } catch (e) { settle(e.message, true); x.bad = true; note.classList.add("bad"); done("Error: " + e.message + " Nothing was changed."); }
      });
    });
  }
  function offerUndo(actions, note, env, token, x) {
    // until the page is closed; the server refuses once the file was changed again
    const undo = h("button", { class: "btn small", type: "button" }, "Undo");
    undo.addEventListener("click", async () => {
      undo.disabled = true;
      const conv = S.conv;
      try { note.textContent = x.said = (await LA.api("/api/envs/undo", { id: env, token })).message; x.saved = x.bad = false; note.classList.remove("bad"); }
      catch (e) { note.textContent = x.said = e.message; x.bad = true; note.classList.add("bad"); }
      if (S.conv === conv) keep();
      undo.remove(); actions.parentElement.focus();
    });
    actions.append(undo);
  }
  function closeCalls(text) {
    // every file action the model asked for gets an answer, or the engine refuses the conversation
    const answered = new Set(S.history.filter((m) => m.role === "tool").map((m) => m.tool_call_id));
    S.history.filter((m) => m.tool_calls).forEach((m) => m.tool_calls.forEach((c) => {
      if (!answered.has(c.id)) { S.history.push({ role: "tool", tool_call_id: c.id, content: text }); answered.add(c.id); }
    }));
  }
  function setSend(streaming) {
    $("send").classList.toggle("stop", streaming); $("send").setAttribute("aria-label", streaming ? "Stop answering" : "Send");
    $("send").title = streaming ? "Stop" : "Send"; icon("sendIcon", streaming ? "stop" : "up"); $("send").disabled = false;
    paintCompact(); paintRedo(); if (!streaming) scrollDown();
  }

  /* ---------- compact: the model summarises the conversation, which then continues from the summary and the last exchange ---------- */
  const COMPACT_ASK = "Write a faithful summary of our conversation so far, so that we can continue it from the summary alone. Include the user's goals, the decisions made, important facts, and the names, numbers, code and file names that matter, and say what was being worked on last. No preamble. At most about 400 words.";
  const chatId = () => (S.mode !== "auto" ? S.mode : S.convKey);
  const flat = (c) => (c == null ? "" : Array.isArray(c) ? c.map((p) => (p.type === "image_url" ? "[picture]" : p.text || "")).join("\n") : c);   // pictures are not sent again
  const textOf = (c) => (Array.isArray(c) ? (c.filter((p) => p.type === "text").pop() || {}).text || "" : c);       // a question with its files, without the picture
  const chars = (list) => list.reduce((n, m) => n + flat(m.content).length + (m.tool_calls ? JSON.stringify(m.tool_calls).length : 0), 0);   // a file action's text is in its call, not in content
  function estimate() { S.statsFor = chatId(); S.used = S.history.length ? Math.ceil(chars(S.history) / 4) : null; S.est = S.used !== null; }      // the real count comes with the next answer
  function paintCompact() {
    const why = S.busy ? "Wait until the model has finished." : S.history.length < 4 ? "Available after two questions and answers."
      : !LA.model(chatId()) ? "Choose a model first." : "";
    $("compactBtn").disabled = !!why;
    $("compactNote").textContent = why || "Frees memory: the model writes a summary and continues from it. Earlier messages stay visible.";
  }
  async function compact() {
    const id = chatId(), old = S.history, acc = { out: "" };
    if (S.busy || old.length < 4 || !LA.model(id)) return;
    S.busy = true; S.abort = new AbortController(); hint(""); setSend(true); LA.paintRail();
    const n = notice("Compacting the conversation…");
    const sink = h("div", null, h("div", { class: "text" }), h("div", { class: "stamp" }));   // stream() writes here; only the summary is shown
    let fail = null;
    try {
      await ensureModel(id, LA.state.with_pictures);
      stopped();
      // file actions go as they are: the server turns them into plain text for a request without tools
      const ask = old.map((m) => Object.assign({}, m, { content: flat(m.content) })).concat({ role: "user", content: COMPACT_ASK });
      const summary = (await stream(id, sink, acc, { messages: ask, thinking: "off", tools: false })).text.trim();
      const u = old.map((m) => m.role).lastIndexOf("user"), a = old.slice(u + 1).reverse().find((m) => m.role === "assistant" && !m.tool_calls && m.content);
      const next = [{ role: "user", content: "Summary of our conversation so far:\n\n" + summary }, { role: "assistant", content: "Understood. I will continue from this summary." }]
        .concat(a ? [{ role: "user", content: flat(old[u].content) }, { role: "assistant", content: a.content }] : []);   // never a file action without its answer
      if (chars(next) >= chars(old)) fail = { text: "The conversation is already short. Nothing was compacted." };
      else {
        const st = acc.st, out = st.usage && num(st.usage.completion_tokens) ? st.usage.completion_tokens : st.out;
        if (num(out)) S.written += out;
        const me = S.shown.filter((x) => x.k === "me").pop();
        if (me.at !== u) me.at = me.at < 0 ? -1 : next.length;                // it got no answer, so it was not in the history
        else if (!a) me.at = -1;
        else { me.at = 2; if (me.full === undefined) me.full = textOf(old[u].content); }
        S.history = next; estimate();
        n.remove(); addMark({ k: "mark", text: summary }); keep();
      }
    } catch (e) {
      if (e.status === 400) loadEnvs();
      hint("");
      fail = e.name === "AbortError" ? { text: "Stopped. Nothing was compacted." }
        : e.empty ? { text: "The model returned no summary. Nothing was compacted.", error: true }
          : { text: "The summary could not be made, so nothing was compacted.", error: true, details: [e.message].concat(e.details || []) };
    } finally {
      n.remove(); S.live = null; S.busy = false; S.abort = null; phase(null); setSend(false); updateSend(); paintInfo(); LA.paintRail();
      if (fail) notice(fail.text, fail.error, !fail.error, fail.details); else scrollDown();
      toBox(); LA.refresh();
    }
  }
  $("compactBtn").addEventListener("click", compact);

  /* ---------- microphone ---------- */
  async function toggleMic() {
    if (S.rec) { S.rec.recorder.stop(); return; }
    if (S.micStarting) return;
    S.micStarting = true; $("mic").disabled = true;               // a second click must not start a second recorder
    let media = null, ctx = null, started = false;
    const release = () => { if (media) media.getTracks().forEach((t) => t.stop()); if (ctx && ctx.state !== "closed") ctx.close().catch(() => {}); };
    try {
      try { media = await navigator.mediaDevices.getUserMedia({ audio: true }); }
      catch { hint("The microphone is blocked. " + (LA.state.desktop ? "In the Windows settings, open Privacy & security, then Microphone, and turn on \"Let desktop apps access your microphone\". Then try again." : "Allow it for this page in the browser address bar, then try again."), true); return; }
      if (!voiceOn()) { hint("Voice was switched off, so the recording was dropped."); return; }      // switched off while the browser asked
      ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 512; ctx.createMediaStreamSource(media).connect(an);
      const data = new Uint8Array(an.fftSize), chunks = [], recorder = new MediaRecorder(media);
      recorder.ondataavailable = (e) => chunks.push(e.data);
      recorder.onstop = async () => {
        release(); S.rec = null; LA.rail.rec = false;
        $("mic").classList.remove("rec"); $("mic").setAttribute("aria-label", "Start recording"); $("mic").style.removeProperty("--level"); icon("micIcon", "mic"); LA.paintRail(); paintLines();
        if (!voiceOn()) { hint("Voice was switched off, so the recording was dropped."); return; }
        $("mic").disabled = true; hint("Turning your speech into English. A few seconds; the first time takes longer while the speech model loads." + (LA.state.running ? " Your chat model stays loaded." : ""));
        try {
          const r = await LA.api("/api/transcribe", new Blob(chunks, { type: recorder.mimeType }), true);
          if (!r.text) { hint("I could not make out any speech. Try again a little closer to the microphone.", true); return; }
          const box = $("input"); box.value = (box.value.trim() ? box.value.trim() + " " : "") + r.text; autoGrow(); box.focus(); LA.paintRail();
          hint(`Heard ${r.language === "fr" ? "French" : "English"}, written in English. Check it, then send.`);
        } catch (e) { hint(e.message, true); } finally { $("mic").disabled = false; LA.refresh(); }
      };
      recorder.start(); started = true;
      S.rec = { recorder }; LA.rail.rec = true;
      $("mic").classList.add("rec"); $("mic").setAttribute("aria-label", "Stop recording"); icon("micIcon", "stop");
      hint("Listening. Press the button again when you have finished."); LA.paintRail(); paintLines();
      const loop = () => {
        if (!S.rec) return; an.getByteTimeDomainData(data); let peak = 0; for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
        const level = Math.min(1, peak / 70); $("mic").style.setProperty("--level", level.toFixed(2));
        lines.level = hero.level = 0.25 + 1.75 * level; requestAnimationFrame(loop);                                // the lines follow the voice
      };
      loop();
    } catch (e) {
      hint("The microphone could not be started. Try again.", true);
    } finally {
      if (!started) release();                                      // every exit that never reached "recording" frees the microphone
      S.micStarting = false; $("mic").disabled = false;
    }
  }

  /* ---------- small controls ---------- */
  function autoGrow() { const t = $("input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 176) + "px"; }
  function setImage(src) { S.image = src; LA.clear($("attachedThumb")).append(h("img", { src, alt: "Attached picture" })); $("attached").hidden = false; }
  function clearImage() { S.image = null; $("attached").hidden = true; $("file").value = ""; }
  // Only the reader's own scrolling decides whether the view follows new text: the scroll events
  // that the page itself causes (new text, smooth scrolling, a re-rendered answer) are ignored.
  const touched = () => { hands = Date.now(); };
  // An upward wheel or key stops the following at once: waiting for the position to change loses
  // the race against the next piece of text, which would snap the view back down.
  $("thread").addEventListener("wheel", (e) => { touched(); if (e.deltaY < 0) follow = false; }, { passive: true });
  $("thread").addEventListener("touchmove", touched, { passive: true });
  $("thread").addEventListener("keydown", (e) => { touched(); if (["PageUp", "ArrowUp", "Home"].includes(e.key)) follow = false; });
  $("thread").addEventListener("pointerdown", () => { dragging = true; touched(); });
  window.addEventListener("pointerup", () => { if (dragging) { dragging = false; touched(); } });
  $("thread").addEventListener("scroll", () => {
    const t = $("thread"), top = t.scrollTop;
    if (dragging || Date.now() - hands <= 800) {
      if (top < lastTop - 1) follow = false;
      else if (t.scrollHeight - top - t.clientHeight < 48) follow = true;
    }
    lastTop = top;
  });
  $("input").addEventListener("input", () => { autoGrow(); updateSend(); });
  $("input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
  $("send").addEventListener("click", () => {
    if (!S.busy) return send();
    if (S.abort) S.abort.abort();
    if (LA.rail.docking) hint("Stops as soon as the model has loaded.");
  });
  $("mic").addEventListener("click", toggleMic);
  $("attach").addEventListener("click", () => $("file").click());
  $("detach").addEventListener("click", clearImage);
  $("file").addEventListener("change", () => {
    const f = $("file").files[0]; if (!f) return;
    const rd = new FileReader();
    rd.onload = () => { $("attachedName").textContent = f.name; setImage(rd.result); };
    rd.readAsDataURL(f);
  });
  $("newBtn").addEventListener("click", () => {
    location.hash = "#/chat";
    if (S.busy) { hint("Stop the answer first, then start a new conversation."); return; }
    clean();
  });
  function clean() {
    S.history = []; S.shown = []; S.conv = {}; S.want = null; S.convKey = null; clearImage(); E.chips = []; paintChips(); closePick(false);
    S.used = null; S.last = null; S.written = 0; S.est = false;
    hint(""); fresh(true); LA.clear($("messages"));
    LA.paintRail(); applyThinking(); paintInfo(); LA.talks.paint(); $("input").focus();
  }

  /* ---------- open a kept conversation ---------- */
  const DRAW = {
    me: addUser, line: (x) => addLine(x), mark: addMark,
    ai: (x) => { const el = put(x, aiBox(x)); fill(el.querySelector(".text"), x.text, true); if (x.thought) addThought(el, x); if (x.end || x.secs !== undefined) stamp(el, x); },
    note: (x) => addNote(x.text, x.error),
    // never offered again: the file may have changed since
    edit: (x) => addCard(x, null, h("p", { class: "env-msg" + (x.bad ? " bad" : ""), text: x.said || "Not decided." })),
  };
  async function open(id) {
    location.hash = "#/chat"; LA.route();
    if (S.conv.id === id) { S.want = null; $("input").focus(); return; }
    if (editing()) { hint("Save or cancel your changes to the environment first, in Details.", true); return; }
    const want = S.want = {}, gone = () => S.want !== want;          // something else was pressed meanwhile
    if (S.abort) {
      S.abort.abort();
      if (LA.rail.docking) hint("Opens as soon as the model has loaded.");
      while (S.abort) await new Promise((r) => setTimeout(r, 30));
    }
    let c;
    try {
      await LA.talks.settled();                                     // its last words may still be on their way to the drive
      c = gone() ? null : await LA.api("/api/conversations/" + id);
    } catch (e) { if (!gone()) { tell(e.message, true); LA.talks.reload(); } return; }
    if (gone()) return;
    if (c.env && !E.list.some((x) => x.id === c.env) && !(await loadEnvs())) { if (!gone()) hint("The environments could not be read, so the conversation was not opened. Try again.", true); return; }
    if (gone() || S.abort) return;                                  // a question was sent while it was being read
    const envGone = c.env && !E.list.some((x) => x.id === c.env), here = c.model_id && LA.model(c.model_id);
    clean(); setEnv(envGone ? "" : c.env);
    S.conv = { id: c.id, rev: c.rev }; S.convKey = here ? c.model_id : null; S.history = c.history; S.written = num(c.written) ? c.written : 0;
    $("thread").setAttribute("aria-live", "off");                   // a screen reader would read the whole conversation aloud
    c.shown.forEach((x) => DRAW[x.k](x));
    closeCalls("No decision was recorded: the conversation was closed first. Read the file again before you rely on it.");
    const last = S.history[S.history.length - 1], me = S.shown.filter((x) => x.k === "me").pop();
    if (last && last.role === "user") { S.history.pop(); me.full = textOf(last.content); me.at = S.history.length; }      // closed before the first word of the answer
    const end = S.shown.filter((x) => x.k !== "mark").pop();
    if (["me", "line", "edit"].includes(end.k) || (end.k === "ai" && !end.end && end.secs === undefined)) addNote("This answer was not finished.");
    if (envGone) notice("The environment of this conversation does not exist any more, so none is chosen.", false, true);
    if (c.model_id && !here) notice(`${(S.shown.filter((x) => x.k === "ai").pop() || {}).name || c.model_id} is not on this computer any more. ${S.mode === "auto" ? "Another model answers" : LA.name(S.mode) + " answers"} your next question.`, false, true);
    estimate(); LA.paintRail(); applyThinking(); paintInfo(); setSend(S.busy); updateSend(); LA.talks.paint(); scrollDown(true); $("input").focus();
    setTimeout(() => $("thread").setAttribute("aria-live", "polite"), 500);
  }
  $("stopModelBtn").addEventListener("click", async () => {
    $("stopModelBtn").disabled = true;
    try { await LA.api("/api/stop", {}); tell("Model unloaded. Its memory is free again."); } catch (e) { tell(e.message, true); }
    await LA.refresh(); LA.paintRail(); paintLines();
  });
  function updateSend() { $("send").disabled = S.busy ? !S.abort : !$("input").value.trim(); }      // busy without an answer to stop: a model loads (use)

  function emptyState() {
    const none = !models().length, btn = $("emptyBtn");
    if (none && !btn) $("empty").append(h("a", { class: "btn primary", id: "emptyBtn", href: "#/models" }, "Add a model"));
    else if (!none && btn) btn.remove();
    $("emptyTitle").textContent = none ? "No models yet" : "What do you need?";
  }

  LA.chat = {
    paintVoice: applyVoice,
    open, keep, fresh: clean, conv: () => S.conv, busy: () => !!S.abort,
    /* From the list of models: chat with this one. It is loaded right away; what is written meanwhile waits in the box. */
    async use(id) {
      S.mode = id; location.hash = "#/chat"; LA.route();
      LA.closePops();
      if (S.busy || LA.state.loading || (LA.state.running === id && !LA.state.running_old_engine)) return;
      S.busy = true; setSend(false); updateSend(); $("input").focus(); hint(`Loading ${LA.name(id)}. You can already write.`);
      let fail = "";
      try { await ensureModel(id); } catch (e) { fail = e.message; }
      S.busy = false; setSend(false); updateSend(); LA.paintRail(); hint("");
      if (fail) LA.toast(fail, true);
      toBox();
    },
    show() { S.sig = ""; this.onState(); loadEnvs(); setTimeout(() => $("input").focus(), 50); },
    onState() {
      if (!LA.state) return;
      buildRail(); applyVoice(); applyThinking(); paintInfo(); emptyState();
      const dis = !models().length;
      $("input").disabled = dis; $("attach").disabled = dis; paintAttach();
      LA.paintRail(); paintLines(); updateSend();
      const loading = !!LA.state.loading && !S.busy;
      if (loading) hint("A model is loading…"); else if (S.saidLoading && !S.busy) hint("");
      S.saidLoading = loading;
    },
  };
})();
