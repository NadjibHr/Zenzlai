/* Chat: automatic or manual model, streaming answers, pictures, voice switch and microphone. */
(function () {
  "use strict";
  const LA = window.LA, $ = LA.$, h = LA.h, esc = LA.esc;
  const S = { mode: "auto", convKey: null, history: [], image: null, busy: false, abort: null, rec: null, micStarting: false, sig: "", voiceBusy: false };
  const ICON = {
    mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
    stop: '<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor"/>',
    send: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  };

  /* ---------- small markdown ---------- */
  function inline(s) {
    return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  }
  function md(src) {
    const out = [];
    src.split(/```/).forEach((part, i) => {
      if (i % 2) { const nl = part.indexOf("\n"); out.push("<pre><code>" + esc(nl < 0 ? part : part.slice(nl + 1)).replace(/\n$/, "") + "</code></pre>"); return; }
      let list = null, para = [];
      const flushP = () => { if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; } };
      const flushL = () => { if (list) { out.push(`<${list.t}>` + list.items.map((x) => "<li>" + inline(x) + "</li>").join("") + `</${list.t}>`); list = null; } };
      part.split("\n").forEach((line) => {
        const hd = line.match(/^(#{1,4})\s+(.*)$/), ul = line.match(/^\s*[-*]\s+(.*)$/), ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
        if (hd) { flushP(); flushL(); const n = Math.min(hd[1].length + 2, 5); out.push(`<h${n}>` + inline(hd[2]) + `</h${n}>`); }
        else if (ul || ol) { flushP(); const t = ul ? "ul" : "ol"; if (!list || list.t !== t) { flushL(); list = { t, items: [] }; } list.items.push((ul || ol)[1]); }
        else if (!line.trim()) { flushP(); flushL(); }
        else { flushL(); para.push(line); }
      });
      flushP(); flushL();
    });
    return out.join("");
  }

  function hint(text, error) { $("hint").textContent = text || ""; $("hint").classList.toggle("error", !!error); }
  function scrollDown() { const t = $("thread"); t.scrollTop = t.scrollHeight; }
  const models = () => (LA.state ? LA.state.installed : []);
  const vision = (id) => { const m = LA.model(id); return !!(m && (m.vision || (m.roles || []).includes("vision"))); };
  const voiceOn = () => { const v = LA.state && LA.state.voice; return !!(v && v.installed && v.enabled); };

  /* ---------- rail: model list + ring ---------- */
  function buildRail() {
    const list = models();
    const sig = list.map((m) => m.model_id + ":" + m.name + ":" + m.tuned + ":" + Math.round(m.gen_tps || 0)).join("|");
    if (sig === S.sig) return;
    S.sig = sig;
    if (S.mode !== "auto" && !list.some((m) => m.model_id === S.mode)) S.mode = "auto";
    LA.orbit.build(list);
    const row = (k, name, use, badge) => h("label", { class: "model", "data-k": k },
      h("input", { type: "radio", name: "model", value: k, checked: k === S.mode, onchange: () => { S.mode = k; LA.rail.mode = k; LA.paintRail(); applyThinking(); } }),
      h("span", null, h("span", { class: "dot" }), h("b", null, name, h("em", { class: "tag", text: "Loaded" })), h("i", null, badge, use)));
    const box = LA.clear($("models"));
    box.append(row("auto", "Auto", "picks from your first prompt"));
    list.forEach((m) => {
      const use = [LA.roleWords(m), m.uncensored ? "uncensored" : "", m.gen_tps ? Math.round(m.gen_tps) + " tokens/s" : ""].filter(Boolean).join(" · ");
      const badge = m.tuned ? null : h("span", { class: "badge notopt mini", tabindex: "0", title: "Not optimised for this computer yet. Open Models to optimise it.", text: "Not optimised" });
      const r = row(m.model_id, m.name, use, badge);
      const on = (v) => { const c = document.querySelector(`.station[data-k="${m.model_id}"]`); if (c) c.classList.toggle("hover", v); };
      ["mouseenter", "focusin"].forEach((ev) => r.addEventListener(ev, () => on(true)));
      ["mouseleave", "focusout"].forEach((ev) => r.addEventListener(ev, () => on(false)));
      box.append(r);
    });
    $("uncensoredRow").hidden = !list.some((m) => m.uncensored);
  }

  /* ---------- voice switch ---------- */
  function applyVoice() {
    const v = LA.state.voice, sw = $("voiceSwitch"), hintEl = $("voiceHint");
    sw.disabled = !v.installed || S.voiceBusy;
    sw.checked = !!(v.installed && v.enabled);
    LA.clear(hintEl);
    if (!v.installed) hintEl.append("Not installed. You can add it from the ", h("a", { href: "#/models", text: "Models page" }), ".");
    else if (v.enabled) hintEl.append(v.loaded ? "Microphone on. Speech model is in memory." : "Microphone on. The speech model loads the first time you use it.");
    else hintEl.append("Off. You type your prompts and no speech model is kept in memory.");
    const usable = voiceOn();
    $("mic").hidden = !usable;
    $("bar").classList.toggle("no-mic", !usable);
    const tv = $("tipVoice"); if (tv) tv.hidden = !usable;
    $("input").placeholder = usable ? (matchMedia("(max-width: 860px)").matches ? "Ask anything" : "Ask anything, or press the microphone") : "Ask anything";
    if (!usable && S.rec) S.rec.recorder.stop();
  }
  $("voiceSwitch").addEventListener("change", async () => {
    const want = $("voiceSwitch").checked;
    S.voiceBusy = true; $("voiceSwitch").disabled = true;
    try {
      await LA.api("/api/voice", { enabled: want });
      hint(want ? "Voice is on." : "Voice is off. The speech model was removed from memory.");
    } catch (e) { hint(e.message, true); }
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
      r.parentElement.title = none ? "" : thinkText(r.value, caps, !!m);
    });
    $("thinkHint").textContent = none ? "This model has no thinking mode." : thinkText(S.think, caps, !!m);
  }
  thinkRadios().forEach((r) => r.addEventListener("change", () => { S.think = r.value; LA.store.set("la.thinking", S.think); applyThinking(); }));

  /* ---------- conversation ---------- */
  function addUser(text, image) {
    const e = $("empty"); if (e) e.remove();
    const el = document.createElement("div"); el.className = "msg user";
    el.innerHTML = (image ? `<img src="${image}" alt="Picture you attached">` : "") + `<div class="bubble">${esc(text)}</div>`;
    $("messages").append(el); scrollDown(); return el;
  }
  function addAi() {
    const el = document.createElement("div"); el.className = "msg ai";
    el.innerHTML = '<div class="text"><span class="thinking"><span class="spinner"></span><span class="tlabel">Awaiting model</span></span></div><div class="stamp"></div>';
    $("messages").append(el); scrollDown(); return el;
  }
  function notice(text, error, plain, details) {
    const el = h("div", { class: "notice" + (error ? " error" : plain ? " calm" : ""), role: error ? "alert" : null },
      error || plain ? null : h("span", { class: "spinner" }), h("div", null, text));
    if (details && details.length) el.lastChild.append(h("details", null, h("summary", { text: "Technical details" }), h("pre", { text: details.join("\n") })));
    $("messages").append(el); scrollDown(); return el;
  }
  async function ensureModel(id) {
    if (LA.state.running === id) return;
    const name = LA.name(id);
    const n = notice(`Loading ${name}. Large models can take a minute or more the first time; any other model is unloaded first.`, false, true);
    LA.rail.docking = id; LA.rail.locked = true; LA.paintRail();
    const craft = document.querySelector(".craft"), target = LA.orbit.target(id);
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    let angle = calm ? target : 0, last = performance.now(), flying = true, raf = 0;
    const set = () => { craft.style.transform = `rotate(${angle}deg)`; };
    const fly = (now) => { if (!flying) return; angle = (angle + (now - last) * 0.09) % 360; last = now; set(); raf = requestAnimationFrame(fly); };
    set(); if (!calm) raf = requestAnimationFrame(fly);
    const t0 = Date.now(), tick = setInterval(() => { $("coreState").textContent = `LOADING ${Math.round((Date.now() - t0) / 1000)} S`; }, 500);
    try {
      await LA.api("/api/load", { model_id: id });
      flying = false; cancelAnimationFrame(raf);
      if (!calm) {
        const from = angle, dist = ((target - from) % 360 + 360) % 360 || 360, start = performance.now();
        await new Promise((done) => { const step = (now) => { const t = Math.min(1, (now - start) / 700), e = 1 - Math.pow(1 - t, 4); angle = from + dist * e; set(); t < 1 ? requestAnimationFrame(step) : done(); }; requestAnimationFrame(step); });
      }
    } catch (e) {
      const err = new Error(e.message); err.status = e.status; err.details = e.data && [e.data.detail].concat(e.data.log_tail || []).filter(Boolean); throw err;
    } finally {
      flying = false; cancelAnimationFrame(raf); clearInterval(tick); n.remove();
      LA.rail.docking = null; LA.rail.locked = false; await LA.refresh(); LA.paintRail();
    }
  }
  async function send() {
    const text = $("input").value.trim();
    if (!text || S.busy) return;
    const image = S.image; S.busy = true; hint("");
    $("input").value = ""; autoGrow(); clearImage(); const userEl = addUser(text, image);
    setSend(true);
    let ai = null, details = null; const acc = { out: "" };
    try {
      let id = S.mode !== "auto" ? S.mode : S.convKey;
      if (!id || (image && !vision(id))) {
        if (S.mode !== "auto" && !image) id = S.mode;
        else {
          const r = await LA.api("/api/pick", { text, has_image: !!image, uncensored: $("uncensored").checked });
          if (!r.model_id) throw new Error(r.note || "No installed model can answer this.");
          id = r.model_id;
          if (r.note) notice(r.note, false, true);
        }
      }
      if (image && !vision(id)) throw new Error(`${LA.name(id)} cannot read pictures. Choose a model that reads pictures, or switch to Auto.`);
      S.convKey = id; LA.rail.picked = id; LA.paintRail(); applyThinking();
      await ensureModel(id);
      S.history.push({ role: "user", content: image ? [{ type: "image_url", image_url: { url: image } }, { type: "text", text }] : text });
      ai = addAi();
      const answer = await stream(id, ai, acc);
      S.history.push({ role: "assistant", content: answer });
    } catch (e) {
      details = e.details;
      const partial = acc.out.trim();
      if (ai && partial) {
        // Stop (or a dropped connection) after some text: keep the question and what was shown, so "continue" has a thread to follow
        const t = ai.querySelector(".thinking"); if (t) t.remove();
        ai.querySelector(".stamp").textContent = e.name === "AbortError" ? "Stopped" : "Interrupted";
        S.history.push({ role: "assistant", content: acc.out });
      } else {
        if (ai) ai.remove();
        if (S.history.length && S.history[S.history.length - 1].role === "user") S.history.pop();
        if (e.status === 409 && !ai) {                 // refused before anything started (busy server): give the text back
          userEl.remove(); $("input").value = text; autoGrow();
        }
      }
      if (e.name !== "AbortError") notice(e.message, true, false, details);
    } finally { S.busy = false; S.abort = null; setSend(false); updateSend(); LA.paintRail(); $("input").focus(); LA.refresh(); }
  }
  async function stream(id, el, acc) {
    S.abort = new AbortController();
    const r = await fetch("/api/chat", { method: "POST", body: JSON.stringify({ model_id: id, messages: S.history, thinking: S.think }), signal: S.abort.signal });
    if (!r.ok) { const err = new Error((await r.json().catch(() => ({}))).error || "The model did not answer."); err.status = r.status; throw err; }
    const reader = r.body.getReader(), dec = new TextDecoder(), box = el.querySelector(".text");
    let buf = "", out = "", speed = 0, started = 0, thought = false;
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n"); buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data:") || line.includes("[DONE]")) continue;
        let j; try { j = JSON.parse(line.slice(5)); } catch { continue; }
        if (j.timings && j.timings.predicted_per_second) speed = j.timings.predicted_per_second;
        const d = (j.choices && j.choices[0] && j.choices[0].delta) || {};
        if (d.reasoning_content && !out && !thought) { thought = true; box.querySelector(".tlabel").textContent = "Thinking"; }
        if (d.content) { if (!out) started = Date.now(); out += d.content; acc.out = out; box.innerHTML = md(out); scrollDown(); }
      }
    }
    if (!out.trim()) throw new Error("The model returned no answer text. It may have used its whole budget thinking; set Thinking to Off or Short and try again, or choose another model.");
    const secs = ((Date.now() - started) / 1000).toFixed(0);
    el.querySelector(".stamp").innerHTML = `<span class="who">${esc(LA.name(id))}</span><span>${speed ? Math.round(speed) + " tokens/s" : ""}</span><span>${secs} s</span>`;
    return out;
  }
  function setSend(streaming) {
    $("send").classList.toggle("stop", streaming); $("send").setAttribute("aria-label", streaming ? "Stop answering" : "Send");
    $("sendIcon").innerHTML = streaming ? ICON.stop : ICON.send; $("send").disabled = false;
  }

  /* ---------- microphone ---------- */
  async function toggleMic() {
    if (S.rec) { S.rec.recorder.stop(); return; }
    if (S.micStarting) return;
    S.micStarting = true; $("mic").disabled = true;               // a second click must not start a second recorder
    let media = null, ctx = null, started = false;
    const release = () => { if (media) media.getTracks().forEach((t) => t.stop()); if (ctx && ctx.state !== "closed") ctx.close().catch(() => {}); };
    try {
      try { media = await navigator.mediaDevices.getUserMedia({ audio: true }); }
      catch { hint("The microphone is blocked. Allow it for this page in the browser address bar, then try again.", true); return; }
      if (!voiceOn()) { hint("Voice was switched off, so the recording was dropped."); return; }      // switched off while the browser asked
      ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 512; ctx.createMediaStreamSource(media).connect(an);
      const data = new Uint8Array(an.fftSize), chunks = [], recorder = new MediaRecorder(media);
      recorder.ondataavailable = (e) => chunks.push(e.data);
      recorder.onstop = async () => {
        release(); S.rec = null; LA.rail.rec = false;
        $("mic").classList.remove("rec"); $("mic").setAttribute("aria-label", "Start recording"); $("micIcon").innerHTML = ICON.mic; $("wave").hidden = true; LA.paintRail();
        if (!voiceOn()) { hint("Voice was switched off, so the recording was dropped."); return; }
        $("mic").disabled = true; hint("Turning your speech into English. A few seconds; the first time takes longer while the speech model loads.");
        try {
          const r = await LA.api("/api/transcribe", new Blob(chunks, { type: recorder.mimeType }), true);
          if (!r.text) { hint("I could not make out any speech. Try again a little closer to the microphone.", true); return; }
          const box = $("input"); box.value = (box.value.trim() ? box.value.trim() + " " : "") + r.text; autoGrow(); box.focus(); LA.paintRail();
          hint(`Heard ${r.language === "fr" ? "French" : "English"}, written in English. Check it, then send.`);
        } catch (e) { hint(e.message, true); } finally { $("mic").disabled = false; LA.refresh(); }
      };
      recorder.start(); started = true;
      S.rec = { recorder }; LA.rail.rec = true;
      $("mic").classList.add("rec"); $("mic").setAttribute("aria-label", "Stop recording"); $("micIcon").innerHTML = ICON.stop;
      $("wave").hidden = false; hint("Listening. Press the button again when you have finished."); LA.paintRail();
      const loop = () => {
        if (!S.rec) return; an.getByteTimeDomainData(data); let peak = 0; for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
        const cv = $("wave"), g = cv.getContext("2d"); g.clearRect(0, 0, cv.width, cv.height); g.lineWidth = 2; g.strokeStyle = "#ff5f74"; g.shadowColor = "#ff5f74"; g.shadowBlur = 12; g.beginPath();
        for (let i = 0; i < data.length; i++) { const x = i / (data.length - 1) * cv.width, y = cv.height / 2 + (data[i] - 128) / 128 * cv.height * 1.4; i ? g.lineTo(x, y) : g.moveTo(x, y); } g.stroke();
        const level = Math.min(1, peak / 70).toFixed(2); $("orbit").style.setProperty("--level", level); $("mic").style.setProperty("--level", level); requestAnimationFrame(loop);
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
  function clearImage() { S.image = null; $("attached").hidden = true; $("file").value = ""; }
  $("input").addEventListener("input", () => { autoGrow(); updateSend(); });
  $("input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
  $("send").addEventListener("click", () => (S.busy ? S.abort && S.abort.abort() : send()));
  $("mic").addEventListener("click", toggleMic);
  $("attach").addEventListener("click", () => $("file").click());
  $("detach").addEventListener("click", clearImage);
  $("file").addEventListener("change", () => {
    const f = $("file").files[0]; if (!f) return;
    const rd = new FileReader();
    rd.onload = () => { S.image = rd.result; LA.clear($("attachedThumb")).append(h("img", { src: rd.result, alt: "Attached picture" })); $("attachedName").textContent = f.name; $("attached").hidden = false; };
    rd.readAsDataURL(f);
  });
  $("newBtn").addEventListener("click", () => {
    if (S.busy) return; S.history = []; S.convKey = null; LA.rail.picked = null; clearImage();
    hint("New conversation. Auto will pick a model again.");
    document.querySelectorAll("#messages .msg, #messages .notice").forEach((e) => e.remove()); LA.paintRail(); applyThinking(); $("input").focus();
  });
  $("stopModelBtn").addEventListener("click", async () => {
    $("stopModelBtn").disabled = true;
    try { await LA.api("/api/stop", {}); hint("Model unloaded. Its memory is free again."); } catch (e) { hint(e.message, true); }
    await LA.refresh(); LA.paintRail();
  });
  function updateSend() { $("send").disabled = !S.busy && !$("input").value.trim(); }

  function emptyState() {
    const e = $("empty"); if (!e) return;
    let btn = $("emptyBtn");
    if (!models().length) {
      if (!btn) e.append(h("a", { class: "btn primary", id: "emptyBtn", href: "#/models" }, "Add a model"));
      e.querySelector("h1").textContent = "No models yet";
    } else if (btn) { btn.remove(); e.querySelector("h1").textContent = "System ready"; }
  }

  LA.chat = {
    init() { LA.reticle($("reticle")); },
    show() { S.sig = ""; this.onState(); setTimeout(() => $("input").focus(), 50); },
    onState() {
      if (!LA.state) return;
      LA.rail.mode = S.mode;
      buildRail(); applyVoice(); applyThinking(); emptyState();
      const dis = !models().length;
      $("input").disabled = dis; $("attach").disabled = dis;
      LA.paintRail(); updateSend();
      if (LA.state.loading && !S.busy) hint("A model is loading…");
    },
  };
  if (matchMedia("(max-width: 860px)").matches) $("input").placeholder = "Ask anything";
})();
