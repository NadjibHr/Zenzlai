/* The models to choose from (used by the wizard and by the Models page) and the shared job rows. */
(function () {
  "use strict";
  const LA = window.LA, h = LA.h, F = LA.fmt;
  const FILTERS = [["coder", "Code"], ["reason", "Reasoning"], ["chat", "Chat"], ["vision", "Pictures"]];
  const VERDICT = { fast: "Fast", slow: "Works, slower", no: "Won't fit" }, SISTER = "-uncensored";      // the end of the id of a model's uncensored version
  const SPARE = 512 * 1048576;                                       // the download keeps this much of the drive free (DISK_MARGIN in download.py)
  const sizeOf = (v) => v.size_bytes + ((v.mmproj || {}).size_bytes || 0);
  const nameOf = (id) => id.endsWith(SISTER) ? id.slice(0, -SISTER.length) : "";

  /* One short line per verdict: the full sentence from the server stays in the tooltip. */
  function shortReason(x) {
    const r = String(x.reason || "");
    if (x.verdict === "no") return "Too big for this computer";
    if (x.verdict === "fast") return /normal memory/i.test(r) ? "Partly in normal memory, still fast" : "Fits in graphics memory";
    return /no suitable graphics|on the processor using/i.test(r) ? "Runs on the processor, slow" : "Runs partly on the processor, slower";
  }

  function voiceText(data) {
    const gb = F.gbNum(data.voice.size_bytes || 3 * 1073741824);
    return `Lets you dictate your prompts with the microphone. Adds about ${gb} GB of vocal model. You can turn it off at any time in Settings, on the chat page.`;
  }
  function voiceOption(data, on, onChange) {
    const input = h("input", { type: "checkbox", id: "voiceOpt", onchange: () => onChange(input.checked) });
    input.checked = on;
    return h("label", { class: "voice-opt", for: "voiceOpt" }, input, h("b", { text: "Voice input" }), h("span", { id: "voiceText", text: voiceText(data) }));
  }

  /* ---------- the size menu of one model: the suggestion first; what leaves almost no memory, then what cannot run, last ---------- */
  function sizes(m) {
    const ev = {}, out = [], add = (o, name) => { if (o && !out.includes(o)) { o.name = name; out.push(o); } };
    (m.evaluation.variants || []).forEach((e) => { ev[e.variant_id] = e; });
    const all = m.variants.filter((v) => v.id !== m.installed_variant).map((v) => ({ m, v, x: ev[v.id] || { verdict: "no" }, bytes: sizeOf(v), value: m.id + "/" + v.id })).sort((p, q) => q.bytes - p.bytes);
    const good = all.filter((o) => o.x.verdict !== "no" && o.x.ram_level !== "low");
    add(good.find((o) => o.v.id === m.evaluation.best_quality), "best for you");
    add(good.reduce((best, o) => (!best || (o.v.quality_rank || 0) > (best.v.quality_rank || 0) ? o : best), null), "highest quality");
    add(good[good.length - 1], "smallest");
    good.forEach((o) => add(o, o.v.quant));
    all.filter((o) => o.x.verdict !== "no" && o.x.ram_level === "low").reverse().forEach((o) => { o.low = true; add(o, o.v.quant); });
    all.filter((o) => o.x.verdict === "no").reverse().forEach((o) => { o.off = true; add(o, o.v.quant); });
    return out;
  }
  function picker(data, m, opts) {
    const own = sizes(m), other = opts.sister ? sizes(opts.sister) : [], all = own.concat(other);
    let at = all.find((o) => !o.off && o.value === opts.at) || own.find((o) => !o.off) || null, asking = false, going = false, job = null;
    const option = (o) => { const e = h("option", { value: o.value, disabled: !!o.off, text: `${F.gb(o.bytes)}, ${o.name} · ${o.low && o.x.ram_note ? o.x.ram_note : VERDICT[o.x.verdict]}` }); e.selected = o === at; return e; };
    const select = h("select", { class: "hf-select", "aria-label": "Size of " + m.name, "data-k": "size-" + m.id, onchange: () => {
      at = all.find((o) => o.value === select.value) || at;
      if (opts.onPick && at) opts.onPick(at.value);
      asking = false; LA.clear(ask); paint();
    } }, at ? null : h("option", { value: "", text: "Won't fit on this computer" }), own.map(option), other.length ? h("optgroup", { label: "Uncensored version" }, other.map(option)) : null);
    select.disabled = all.every((o) => o.off);
    const fit = h("div", { class: "fit" }), ask = h("div", { class: "shop-ask" });
    const button = h("button", { class: "btn", type: "button", "data-k": "get-" + m.id, onclick: () => press(false) });
    const paint = (now = job) => {
      job = now;
      const x = at ? at.x : { verdict: "no" };
      LA.clear(fit).append(h("span", { class: "verdict " + x.verdict, text: VERDICT[x.verdict] }), h("span", { class: x.ram_note ? "ram-note" : "why", title: x.reason || null, text: x.ram_note || shortReason(x) }), at ? h("span", { class: "v-q", text: at.v.quant }) : "");
      button.textContent = job ? (job.state === "paused" ? "Paused" : "Downloading") : opts.word || "Get";
      button.setAttribute("aria-label", button.textContent + " " + m.name);
      button.disabled = !at || !!job;
    };
    async function press(sure) {
      if (going) return;
      asking = false; LA.clear(ask);
      const free = (((LA.state || {}).hardware || {}).disk || {}).free_mb || (data.hardware.disk || {}).free_mb || 0, short = at.bytes + (data.engine.installed ? 0 : data.engine.size_bytes) + SPARE - free * 1048576;
      const old = at.m === m && m.installed_variant && m.variants.find((v) => v.id === m.installed_variant), bad = (text) => ask.append(h("p", { class: "note bad", role: "alert", text }));
      if (free && short > 0) { bad(`Not enough free space: about ${F.gb(short)} more is needed.`); return; }
      const why = [at.low ? `${at.x.ram_note || "Leaves almost no memory for everything else on this PC."} Other programs can become very slow or stop.` : "",
        old ? `Replaces ${m.name} ${old.quant} (${F.gb(sizeOf(old))}), which will be deleted. You can download it again later.` : ""].filter(Boolean);
      if (why.length && !sure) {
        asking = true;
        const yes = h("button", { class: "btn small danger", type: "button", onclick: () => press(true) }, old ? "Yes, replace and download" : "Download it anyway");
        ask.append(h("div", { class: "confirm", role: "alertdialog", "aria-label": "Confirm the download of " + m.name }, h("span", { text: why.join(" ") }), yes,
          h("button", { class: "btn small", type: "button", onclick: () => { asking = false; LA.clear(ask); button.focus(); } }, old ? "Keep it" : "Cancel")));
        yes.focus();
        return;
      }
      if (sure) button.focus();
      going = true;
      try { await opts.onGet({ models: [{ model_id: at.m.id, variant_id: at.v.id }], voice: false }); } catch (e) { bad(e.message); }
      going = false;
    }
    paint();
    return { select, fit, ask, button, paint, asking: () => asking };
  }

  /* ---------- the models that are not on this computer. opts.keep holds the search, the filters and the chosen sizes when the list is built again. ---------- */
  function shop(root, data, opts) {
    const keep = opts.keep || { q: "", on: new Set(), at: {} }, away = (id) => data.models.find((m) => m.id === id && !m.installed_variant);
    const jobOf = (kind, ...ids) => LA.jobs.find((j) => j.kind === kind && (j.state === "running" || j.state === "paused") && (!ids.length || ids.includes(String(j.target).split("/")[0])));
    const find = h("input", { type: "search", placeholder: "Search models", "aria-label": "Search models", autocomplete: "off", spellcheck: "false", "data-k": "find", oninput: () => { keep.q = find.value; show(); } });
    find.value = keep.q;
    const filters = FILTERS.map(([role, word]) => {
      const b = h("button", { class: "btn small fil", type: "button", "data-k": "fil-" + role, "aria-pressed": String(keep.on.has(role)), onclick: () => {
        if (!keep.on.delete(role)) keep.on.add(role);
        b.setAttribute("aria-pressed", String(keep.on.has(role))); show();
      } }, word);
      return b;
    });
    const list = h("ul", { class: "shop-list" }), none = h("p", { class: "caption", role: "status" });
    const rows = data.models.filter((m) => !m.installed_variant && !away(nameOf(m.id))).map((m) => {
      const sister = away(m.id + SISTER), p = picker(data, m, { sister, at: keep.at[m.id], onPick: (v) => { keep.at[m.id] = v; }, onGet: opts.onGet });
      const el = h("li", { class: "ware" }, LA.sign(m, 44), h("div", { class: "own-name" },
        h("div", { class: "ic-name" }, h("h3", { class: "mname", text: m.name }),
          data.smartest && data.smartest.model_id === m.id ? h("span", { class: "badge", title: "Based on test scores published by the makers of the models. Models without comparable scores are not ranked.", text: "Smartest for this computer" }) : null,
          m.uncensored ? h("span", { class: "badge unc", text: "Uncensored" }) : null, m.custom ? h("span", { class: "badge custom", text: "Custom" }) : null),
        h("p", { class: "own-use", text: LA.roleWords(m) }), h("p", { class: "mdesc", text: m.description || "" }), m.custom ? h("p", { class: "repo-line", text: "huggingface.co/" + ((m.source || {}).repo || "") }) : null),
        p.select, p.fit, h("div", { class: "ic-actions" }, p.button, m.custom && opts.onForget ? h("button", { class: "btn small danger quiet", type: "button", "aria-label": "Forget " + m.name, title: "Remove this model from the list. Nothing is installed yet.", onclick: () => opts.onForget(m) }, "Forget") : null), p.ask);
      return { el, p, roles: (m.roles || []).concat(m.vision ? "vision" : []), text: [m.name, m.description, LA.roleWords(m), sister ? sister.name : ""].join(" ").toLowerCase(),
        gone: () => !!LA.model(m.id), job: () => jobOf("model", m.id, sister ? sister.id : m.id) };
    });
    if (data.voice.choice && !data.voice.installed) {
      const err = h("div", { class: "shop-ask" }), button = h("button", { class: "btn", type: "button", "data-k": "get-voice", "aria-label": "Get voice input", onclick: async () => {
        LA.clear(err);
        try { await opts.onGet({ models: [], voice: true }); } catch (e) { err.append(h("p", { class: "note bad", role: "alert", text: e.message })); }
      } }, "Get");
      rows.push({ el: h("li", { class: "ware" }, h("span", { class: "dl-sign" }, LA.icon("mic")), h("div", { class: "own-name" }, h("h3", { class: "mname", text: "Voice input" }), h("p", { class: "mdesc", text: voiceText(data) })),
        h("span", { class: "v-size", text: F.gb(data.voice.size_bytes) }), h("span"), h("div", { class: "ic-actions" }, button), err),
        p: { paint: (job) => { button.disabled = !!job; button.textContent = job ? (job.state === "paused" ? "Paused" : "Downloading") : "Get"; }, asking: () => false },
        roles: [], text: "voice input microphone dictate", gone: () => !!((LA.state || {}).voice || {}).installed, job: () => jobOf("voice") });
    }
    rows.forEach((r) => list.append(r.el));
    root.append(h("div", { class: "seek" }, h("div", { class: "textbox" }, find), h("div", { class: "fils", role: "group", "aria-label": "Show only models for" }, filters)), none, h("div", { class: "shop" }, list));
    if (data.voice.installed) root.append(h("p", { class: "caption", text: "Voice input is installed. You can switch it on or off in Settings, on the chat page." }));

    function show() {
      const q = keep.q.trim().toLowerCase();
      let n = 0;
      rows.forEach((r) => { r.el.hidden = r.gone() || !r.text.includes(q) || (keep.on.size > 0 && !r.roles.some((x) => keep.on.has(x))); if (!r.el.hidden) n++; });
      LA.say(none, n ? "" : rows.every((r) => r.gone()) ? "Everything in the catalogue is installed." : "No model matches. Clear the search or switch a filter off.");
      list.hidden = !n;
    }
    function update() {
      rows.forEach((r) => { const job = r.job(), look = job ? job.state : ""; if (r.look !== look) { r.look = look; r.p.paint(job || null); } });
      show();
    }
    update();
    return { update, asking: () => rows.some((r) => r.p.asking()) };
  }

  /* ---------- job rows (downloads) ---------- */
  const STALL_AFTER_S = 10;   // no data for this long: say so instead of showing a frozen bar
  function jobLabel(j, models) {
    if (j.kind === "engine") return ["AI engine", String(j.target || "").split("/").pop()];
    if (j.kind === "voice") return ["Voice input", "speech model"];
    const [mid, vid] = String(j.target || "").split("/");
    const m = models && models.find((x) => x.id === mid);
    const v = m && m.variants.find((x) => x.id === vid);
    return [m ? m.name : mid, v ? v.quant : vid || "", m || {}];
  }
  function jobState(j) {
    const finishing = j.state === "running" && j.total_bytes > 0 && j.done_bytes >= j.total_bytes;
    return { finishing, stalled: j.state === "running" && !finishing && j.can_pause !== false && (j.idle_s || 0) >= STALL_AFTER_S };
  }
  function jobWord(j, s) {
    if (j.state !== "running") return { paused: "Paused", done: "Done", error: "Failed", cancelled: "Cancelled" }[j.state] || j.state;
    if (j.can_pause === false) return j.file || "Finishing up";                    // the engine is being unpacked
    if (s.finishing) return "Finishing up";
    return s.stalled ? "Waiting for the server" : (j.speed_bps && j.total_bytes && F.eta((j.total_bytes - j.done_bytes) / j.speed_bps)) || "Downloading";
  }
  function jobText(j, s) {
    const size = j.total_bytes ? `${F.gb(j.done_bytes)} of ${F.gb(j.total_bytes)}` : "";
    if (j.state === "running") return [size, s.stalled ? "The download server is slow to answer. This is common with big files: it carries on by itself and nothing is lost. You do not need to do anything."
      : s.finishing ? "" : F.speed(j.speed_bps)].filter(Boolean).join(" · ");
    if (j.state === "paused") return [size, "What is downloaded is kept. Press play to go on."].filter(Boolean).join(" · ");
    if (j.state === "cancelled") return "You cancelled this download. If you choose it again, it starts again from the beginning.";
    return j.state === "done" && j.total_bytes ? F.gb(j.total_bytes) : "";
  }
  /* One download. onAct(j) runs before its state is changed from here. */
  function jobRow(j, models, onAct) {
    const [name, sub, m] = jobLabel(j, models), s = jobState(j);
    const act = async (what) => {
      if (onAct) onAct(j);
      try {
        const r = await LA.api("/api/jobs/" + what, { job_id: j.id });
        if (what === "pause" && r.ok === false) LA.toast("This download is almost finished and cannot be paused any more.");
      } catch (e) { LA.toast(e.message, true); }
      LA.kick();
    };
    const button = (icon, word, what, key) => h("button", { class: "icon-btn", type: "button", "data-k": key, "aria-label": word + " " + name, title: word, onclick: () => act(what) }, LA.icon(icon));
    const word = h("span", { class: "state-word" }), text = h("p", { class: "dl-text" }), fill = h("i");
    const bar = h("div", { class: "track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-label": name + " download" }, fill);
    const row = h("div", { class: "dl st-" + j.state + (s.stalled ? " stalled" : "") + (m ? " of-model" : ""), style: m ? "--h:" + LA.hue(m) : null, "data-id": j.id, tabindex: "-1", role: "group", "aria-label": name },
      m ? LA.sign(m, 44) : h("span", { class: "dl-sign" }, LA.icon(j.kind === "voice" ? "mic" : "gear")),
      h("div", { class: "dl-main" },
        h("div", { class: "dl-top" }, h("span", { class: "job-name" }, name, sub ? h("small", { text: sub }) : null), word), bar, text,
        j.state === "error" ? h("p", { class: "dl-text" }, h("span", { class: "bad", text: String(j.error || "").trim() || "The download failed." }), " It stopped before the end. When you try again, it resumes where it stopped.") : null),
      h("div", { class: "dl-acts" },
        j.state === "paused" ? button("play", "Continue", "resume", "go") : j.state === "running" && j.can_pause !== false ? button("pause", "Pause", "pause", "go") : null,
        j.state === "paused" || j.state === "error" || (j.state === "running" && j.can_pause !== false) ? button("x", "Cancel", "cancel", "x") : null));
    row.paint = (x) => {
      const now = jobState(x), pct = x.total_bytes ? Math.min(100, (x.done_bytes / x.total_bytes) * 100) : x.state === "done" ? 100 : 0;
      LA.say(word, jobWord(x, now)); LA.say(text, jobText(x, now)); text.hidden = !text.textContent;
      fill.style.width = pct.toFixed(1) + "%"; bar.setAttribute("aria-valuenow", String(Math.round(pct)));
    };
    row.paint(j);
    return row;
  }
  /* The rows of all downloads. A row is built again only when it changes its look: a press or a tooltip survives the poll. */
  function jobList(list, jobs, models, onAct) {
    const at = list.contains(document.activeElement) ? document.activeElement : null, rowAt = at && at.closest(".dl"), rows = {};
    [...list.children].forEach((r) => { if (jobs.some((j) => j.id === r.dataset.id)) rows[r.dataset.id] = r; else r.remove(); });
    jobs.forEach((j) => {
      const s = jobState(j), old = rows[j.id], look = JSON.stringify([j.state, j.can_pause, s.stalled, j.error, jobLabel(j, models)]);
      if (old && old.look === look) { old.paint(j); return; }
      const row = jobRow(j, models, onAct); row.look = look;
      if (old) { old.before(row); old.remove(); } else list.append(row);
    });
    if (rowAt && !list.contains(document.activeElement)) {
      const row = list.querySelector(`[data-id="${rowAt.dataset.id}"]`);
      if (row) ((at.dataset.k && row.querySelector(`[data-k="${at.dataset.k}"]`)) || row).focus();
    }
  }

  /* ---------- tune (optimise) panel for one model ---------- */
  function tunePanel(model, job, final) {
    const mine = job && job.model_id === model.model_id, live = mine && job.state === "running";
    const ended = mine && (job.state === "error" || job.state === "cancelled") ? job.state : null;
    const box = h("div", { class: "tune" + (live ? " live" : "") + (ended === "error" ? " st-error" : "") });
    const head = h("div", { class: "tune-head" }, h("span", { class: "job-name" }, model.name,
      h("span", { class: "state-word", text: live ? "Optimising" : ended === "error" ? "Failed" : ended ? "Stopped" : model.tuned ? "Optimised" : "Waiting" })));
    box.append(head);
    if (live) {
      const step = Math.max(1, job.step);                            // the one that runs now
      box.append(h("p", { class: "tune-msg", text: job.message || "Working…" }));
      const pct = job.steps_total ? Math.min(100, ((step - 1) / job.steps_total) * 100) : 0;
      box.append(h("div", { class: "track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": "Optimising " + model.name }, h("i", { style: { width: pct.toFixed(1) + "%" } })));
      head.append(h("span", { class: "note", text: job.steps_total ? `Step ${Math.min(step, job.steps_total)} of ${job.steps_total}` : "" }));
    }
    const trials = ((live ? job.trials : (final && final.trials)) || [])
      .filter((t) => !t.model_id || t.model_id === model.model_id);   // one job walks through several models
    if (trials.length) box.append(tried(model, trials, live));
    if (!live && !ended && model.tuned && !keptOf(trials)) box.append(h("p", { class: "tune-result", title: resultTitle(model.ctx), text: resultText(model.ctx, model.gen_tps) }));
    return box;
  }
  function resultText(ctx, tps) {
    return F.pagesText(ctx) + (tps ? " · " + F.speedText(tps) : "");
  }
  const resultTitle = (ctx) => F.ctxTitle(ctx);

  /* ---------- what the optimiser tried ---------- */
  const SETTING = { start: "Safe start", "basic settings": "Only the basic settings", "larger batch": "Reads in bigger pieces", "expert cache": "Keeps more on the graphics card",
    "without the draft helper": "Without guessing ahead", "without the expert cache": "Keeps less on the graphics card", "without the larger batch": "Reads in smaller pieces" };
  const settingName = (label) => SETTING[label] || (/^context /.test(label) ? "Bigger memory" : /^without /.test(label) ? "Without one of the extra options" : label || "Setting");
  /* The setting in use. A run that was stopped has a best one too, but nobody uses it: its words are different. */
  const keptOf = (trials) => trials.find((t) => t.kept && /^Kept: /.test(t.why));
  const num = (v) => (v < 100 ? Math.round(v * 10) / 10 : Math.round(v)).toLocaleString("en-US");
  function headline(kept, first) {
    const times = Math.round(kept.ctx / first.ctx * 10) / 10, why = kept.why.slice(6);
    if (times > 1 && !/^context /.test(kept.label)) return `${times === 2 ? "Twice" : times + " times"} the memory`;     // its own words compare it with a setting of the same size
    return why[0].toUpperCase() + why.slice(1);
  }
  function tried(m, trials, live) {
    const known = trials.some((t) => "why" in t), kept = keptOf(trials), first = trials.find((t) => t.ok), top = (key) => Math.max(...trials.map((t) => t[key] || 0));
    const box = h("div", { class: "tried", style: "--h:" + LA.hue(m) });
    if (kept && !live) {
      const more = kept.ctx > first.ctx ? ` instead of ${F.pages(first.ctx)}` : "";
      box.append(h("p", { class: "tune-win", text: headline(kept, first) }),
        h("p", { class: "tune-result", text: `${m.name} remembers about ${F.pages(kept.ctx)} pages of conversation${more}. It ${kept.prompt_tps ? `reads ${num(kept.prompt_tps)} and ` : ""}writes ${num(kept.gen_tps)} tokens per second.` }));
    }
    if (known) {
      box.append(LA.svg("svg", { class: "tries-lines", viewBox: `0 0 600 ${trials.length * 14 + 10}`, height: trials.length * 14 + 10, preserveAspectRatio: "none", "aria-hidden": "true" },
        ...trials.map((t, i) => LA.svg("path", { d: LA.wave(0, 600, i * 14 + 12, 4, 150, i * 0.5), ...(t === kept ? { class: "kept" } : {}) }))));
      box.append(h("p", { class: "caption", text: "One line for each setting that was tried." + (!kept ? "" : live ? " The coloured one is the best so far." : " The coloured one was kept.") }));
    }
    const cell = (name, value, most, unit) => h("td", { role: "cell", "data-l": name }, value ? unit(value) : "Not measured", value ? h("span", { class: "spd" }, h("i", { style: { width: Math.round(value / most * 100) + "%" } })) : null);
    const speed = (v) => num(v) + " tokens/s", names = ["Setting", "Conversation memory", "Reading", "Writing", "Result"];
    const words = (t) => !t.why ? (t.ok ? (known ? "Measured" : "Works") : t.note || "Did not work") : live ? t.why.replace(/^Kept: /, "Best so far: ") : t.why;
    // the roles are written out because a narrow panel shows the rows as blocks, and then the browser forgets that this is a table
    box.append(h("table", { class: "tries", role: "table", "aria-label": "What was tried" },
      h("thead", { role: "rowgroup" }, h("tr", { role: "row" }, names.map((n) => h("th", { role: "columnheader", scope: "col", text: n })))),
      h("tbody", { role: "rowgroup" }, trials.map((t) => h("tr", { role: "row", class: t === kept ? "kept" : null },
        h("td", { role: "cell", class: "what", text: settingName(t.label) }),
        cell(names[1], t.ctx, top("ctx"), (v) => F.ctx(v) + " tokens"), cell(names[2], t.prompt_tps, top("prompt_tps"), speed), cell(names[3], t.gen_tps, top("gen_tps"), speed),
        h("td", { role: "cell", class: "res" }, words(t), t.runs ? h("span", { class: "sub", text: "Average of 2 measurements" }) : null))))));
    const free = kept && !live ? [kept.vram_free_mb && F.mb(kept.vram_free_mb) + " of the graphics card", kept.ram_free_mb && F.mb(kept.ram_free_mb) + " of normal memory"].filter(Boolean) : [];
    if (free.length) box.append(h("p", { class: "caption", text: `With the setting that was kept, ${free.join(" and ")} stayed free.` }));
    box.append(h("p", { class: "caption", text: known ? "Each setting answered the same question, less than a page long. A long conversation can be slower." : "Measured by an earlier version of Zenzlai, which did not write down why a setting was kept." }));
    return box;
  }

  LA.Catalog = { shop, picker, sizeOf, SPARE, voiceOption, jobList, tunePanel, tried, resultText, resultTitle };
})();
