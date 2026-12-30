/* The model catalogue picker (used by the wizard and by the Models page) and the shared job rows. */
(function () {
  "use strict";
  const LA = window.LA, h = LA.h, F = LA.fmt;
  const GROUPS = [
    ["coder", "Code", "Write, fix and explain programs."],
    ["reason", "Reasoning", "Careful step-by-step thinking: maths, electronics, plans."],
    ["chat", "Chat", "Everyday questions, summaries and long texts."],
    ["vision", "Images", "Look at schematics, screenshots and photos."],
  ];
  const VERDICT = { fast: "Fast", slow: "Works, slower", no: "Won't fit" };

  /* One short line per verdict: the full sentence from the server stays in the tooltip and in the expanded list. */
  function shortReason(x) {
    const r = String(x.reason || "");
    if (x.verdict === "no") return "Too big for this computer";
    if (x.verdict === "fast") return /normal memory/i.test(r) ? "Partly in normal memory, still fast" : "Fits in graphics memory";
    return /no suitable graphics|on the processor using/i.test(r) ? "Runs on the processor, slow" : "Runs partly on the processor, slower";
  }

  function mount(root, data, opts) {
    opts = opts || {};
    const freeBytes = ((data.hardware.disk || {}).free_mb || 0) * 1048576;
    const sel = new Map();                      // model_id -> variant_id (one version per model)
    let voice = !!opts.preselect && !!data.voice.choice && !data.voice.installed;
    const byModel = {};
    data.models.forEach((m) => {
      const ev = {}; (m.evaluation.variants || []).forEach((e) => { ev[e.variant_id] = e; });
      byModel[m.id] = { m, ev };
    });
    const bytesOf = (mid, vid) => {
      const { m, ev } = byModel[mid], v = m.variants.find((x) => x.id === vid);
      return (ev[vid] && ev[vid].download_bytes) || (v ? v.size_bytes + ((v.mmproj || {}).size_bytes || 0) : 0);
    };
    const verdictOf = (mid, vid) => ((byModel[mid].ev[vid] || {}).verdict) || "no";
    /* the version shown first: the server's suggestion; when it has none, the smallest that runs, with its warning */
    function recommended(m) {
      const runs = m.variants.filter((v) => verdictOf(m.id, v.id) !== "no").sort((a, b) => bytesOf(m.id, a.id) - bytesOf(m.id, b.id));
      return m.evaluation.best_quality || (runs.length ? runs[0].id : null);
    }

    function preselect() {
      let used = (data.engine.installed ? 0 : data.engine.size_bytes) + (voice ? data.voice.size_bytes : 0);
      let anyEyes = data.models.some((m) => m.installed_variant && m.vision);
      for (const [role] of GROUPS) {
        if (role === "vision" && anyEyes) continue;
        const pick = data.models.find((m) => {
          if (m.custom) return false;               // models added by hand are never chosen for the user
          const primary = (m.roles || [])[0] === role;
          const best = m.evaluation.best_quality;
          return primary && !m.uncensored && best && verdictOf(m.id, best) === "fast" && byModel[m.id].ev[best].ram_level === "ok" && !m.installed_variant;
        });
        if (!pick) continue;
        const size = bytesOf(pick.id, pick.evaluation.best_quality);
        if (freeBytes && used + size > freeBytes) continue;       // keep the preselection inside the free space
        sel.set(pick.id, pick.evaluation.best_quality);
        used += size;
        if (pick.vision) anyEyes = true;
      }
    }
    if (opts.preselect) preselect();

    const list = h("div", { class: "cat" });
    const totals = h("div", { class: "tot" + (opts.flat ? " flat" : "") });
    root.append(list, totals);
    if (data.smartest) list.append(smartPanel(data.smartest));

    /* the most intelligent model this computer can run (chosen by the server), one click away */
    function smartPanel(s) {
      const { m } = byModel[s.model_id], have = m.installed_variant === s.variant_id;
      const only = (mid, vid) => { sel.clear(); choose(mid, vid); };
      const row = h("div", { class: "smart-row" },
        h("b", { class: "mname", text: m.name }),
        h("span", { class: "v-size", text: F.gb(bytesOf(m.id, s.variant_id)) }),
        h("span", { class: "verdict " + s.verdict, text: VERDICT[s.verdict] }),
        have ? h("span", { class: "badge have", text: "Installed" })
          : h("button", { class: "btn small", type: "button", title: "Choose this model and untick the others", onclick: () => only(m.id, s.variant_id) }, "Choose only this one"));
      const box = h("section", { class: "panel smart", "aria-label": "Most intelligent for this computer" },
        h("h2", { text: "Most intelligent for this computer" }), row,
        h("p", { class: "caption", text: "Based on test scores published by the makers of the models. Models without comparable scores, such as the coding-only ones, are not ranked." }));
      if (s.slower) {
        const x = byModel[s.slower.model_id].m;
        if (x.installed_variant !== s.slower.variant_id) box.append(h("div", { class: "smart-row" },
          h("span", { class: "caption", text: `${x.name} is smarter, but runs slower on this computer (${F.gb(bytesOf(x.id, s.slower.variant_id))}).` }),
          h("button", { class: "btn small quiet", type: "button", title: "Choose this model and untick the others", onclick: () => only(x.id, s.slower.variant_id) }, "Choose it anyway")));
      }
      return box;
    }

    /* ---- build ---- */
    const rows = [];                            // {mid, vid, input}
    const pickBtns = [];
    const cards = {};                           // model_id -> {details, none}
    const table = h("table", { class: "dtable cat-table" }, h("thead", null, h("tr", null,
      ["Model", "Version", "Verdict", "Why", "Choose"].map((t) => h("th", { scope: "col", text: t })))));
    const group = (title, count, blurb, models) => {
      const head = h("th", { colspan: "5", scope: "colgroup" }, h("span", { class: "group-name" }, title, count ? [" · ", h("span", { class: "num", text: String(count) })] : null),
        blurb ? h("span", { class: "caption", text: blurb }) : null);
      table.append(h("tbody", { class: "cat-group" }, h("tr", { class: "group-row" }, head), models.map(card)));
    };
    GROUPS.forEach(([role, title, blurb]) => {
      const models = data.models.filter((m) => ((m.roles || [])[0] || "chat") === role);
      if (models.length) group(title, models.length, blurb, models);
    });
    const known = new Set(GROUPS.map((g) => g[0]));
    const others = data.models.filter((m) => !known.has((m.roles || [])[0]));
    if (others.length) group("Other", 0, "", others);
    if (data.models.length) list.append(h("div", { class: "table-wrap" }, table));
    else list.append(h("div", { class: "empty-state", text: "The catalogue is empty." }));

    function radio(m, v, recId) {
      const x = byModel[m.id].ev[v.id] || { verdict: "no", reason: "" };
      const have = m.installed_variant === v.id;
      const size = bytesOf(m.id, v.id), isRec = recId === v.id && m.evaluation.best_quality === v.id;
      const input = h("input", { type: "radio", name: m.id, "aria-label": `${m.name}, ${F.gb(size)}, ${v.quant}, ${VERDICT[x.verdict]}${isRec ? ", recommended" : ""}` });
      if (x.verdict === "no" || have) input.disabled = true;
      input.checked = have ? false : sel.get(m.id) === v.id;
      input.addEventListener("click", () => { choose(m.id, sel.get(m.id) === v.id ? null : v.id); });   // clicking the chosen one again chooses none
      rows.push({ mid: m.id, vid: v.id, input });
      return { x, have, size, isRec, input };
    }
    function verdictMark(x) { return h("span", { class: "verdict " + x.verdict, text: VERDICT[x.verdict] }); }

    function radioRow(m, v, recId) {
      const { x, have, size, input } = radio(m, v, recId);
      let hint = null;
      if (recId) {
        const rs = bytesOf(m.id, recId);
        hint = size < rs ? "Smaller, faster, less precise" : size > rs ? "Larger, more precise" : null;
      }
      const main = h("span", { class: "v-main" },
        h("span", { class: "v-size", text: F.gb(size) }),
        h("span", { class: "v-q", text: v.quant }),
        verdictMark(x),
        have ? h("span", { class: "badge have", text: "Installed" }) : null,
        hint ? h("span", { class: "v-hint", text: hint }) : null);
      const reason = x.reason ? h("span", { class: "v-reason" }, x.reason, x.verdict !== "no" && x.ram_note ? h("span", { class: "ram-note", text: " " + x.ram_note }) : null) : null;
      const label = h("label", { class: "variant" + (x.verdict === "no" ? " is-no" : "") + (have ? " is-have" : ""), title: x.reason || null }, input, main, reason);
      return h("li", null, label);
    }

    function card(m) {
      const e = m.evaluation;
      const recId = recommended(m);
      const name = h("div", { class: "mcard-head" },
        h("h3", { class: "mname", text: m.name }),
        m.uncensored ? h("span", { class: "badge unc", text: "Uncensored" }) : null,
        m.vision ? h("span", { class: "badge eye", text: "Reads pictures" }) : null,
        m.custom ? h("span", { class: "badge custom", text: "Custom" }) : null,
        m.installed_variant ? h("span", { class: "badge have", text: "Installed" }) : null);
      const picks = h("div", { class: "picks", role: "group", "aria-label": "Quick picks for " + m.name });
      if (m.custom && !m.installed_variant && opts.onForget) {
        picks.append(h("button", { class: "btn small danger", type: "button", title: "Remove this model from the list. Nothing is installed yet.", onclick: () => opts.onForget(m) }, "Forget"));
      }
      [["best", "Highest quality", e.best_quality], ["fast", "Smallest", e.fastest]].forEach(([kind, label, vid]) => {
        const b = h("button", { class: "btn small pick", type: "button", "aria-pressed": "false",
          title: vid ? "Choose the " + label.toLowerCase() + " version that fits this computer" : "No version of this model fits this computer",
          onclick: () => { if (vid) choose(m.id, sel.get(m.id) === vid ? null : vid); } }, label);
        if (!vid || m.installed_variant === vid) b.disabled = true;
        b.dataset.model = m.id; b.dataset.vid = vid || "";
        pickBtns.push(b); picks.append(b);
      });
      const none = h("button", { class: "btn small quiet none", type: "button", title: "Do not install any version of " + m.name, onclick: () => choose(m.id, null) }, "Don't install");
      picks.append(none);

      const sorted = m.variants.slice().sort((a, b) => bytesOf(m.id, a.id) - bytesOf(m.id, b.id));
      let version, verdict, why;
      if (recId) {
        const { x, have, size, input } = radio(m, m.variants.find((v) => v.id === recId), recId);
        version = [h("label", { class: "pick-size", title: x.reason || null }, input, h("span", { class: "v-size", text: F.gb(size) })),
          h("span", { class: "v-sub" }, e.best_quality ? h("span", { text: "Recommended" }) : null, have ? h("span", { class: "badge have", text: "Installed" }) : null)];
        verdict = verdictMark(x);
        why = x.ram_note ? h("span", { class: "ram-note", title: x.reason || null, text: x.ram_note }) : h("span", { title: x.reason || null, text: shortReason(x) });
      } else {
        const why0 = ((byModel[m.id].ev[(sorted[0] || {}).id]) || {}).reason || "";
        version = h("span", { class: "v-none", text: "Won't fit on this computer" });
        verdict = verdictMark({ verdict: "no" });
        why = h("span", { title: why0 || null, text: why0 || "Too big for this computer" });
      }
      const rest = sorted.filter((v) => v.id !== recId);
      let details = null;
      if (rest.length) {
        const inner = h("ul", { class: "variants" });
        rest.forEach((v) => inner.append(radioRow(m, v, recId)));
        details = h("details", { class: "collapse other" }, h("summary", { text: `Other versions (${rest.length})` }), inner);
      }
      cards[m.id] = { details, none };
      const repo = m.custom ? h("p", { class: "repo-line", text: "huggingface.co/" + ((m.source || {}).repo || "") }) : null;
      return h("tr", { class: "mrow" },
        h("td", { class: "c-model" }, name, h("p", { class: "mdesc", text: m.description || "" }), repo, details),
        h("td", { "data-label": "Version" }, version),
        h("td", { "data-label": "Verdict" }, verdict),
        h("td", { class: "c-why", "data-label": "Why" }, why),
        h("td", { "data-label": "Choose" }, picks));
    }

    let voiceInput = null;
    if (data.voice.choice) {
      const gb = F.gbNum(data.voice.size_bytes || 3 * 1073741824);
      if (data.voice.installed) {
        list.append(h("div", { class: "panel" }, h("h2", { text: "Voice input" }), h("p", { class: "caption", text: "Voice input is installed. You can switch it on or off in Settings, on the chat page." })));
      } else {
        voiceInput = h("input", { type: "checkbox", id: "voiceOpt" });
        voiceInput.checked = voice;
        voiceInput.addEventListener("change", () => { voice = voiceInput.checked; update(); });
        list.append(h("label", { class: "voice-opt", for: "voiceOpt" }, voiceInput, h("b", { text: "Voice input" }),
          h("span", { id: "voiceText", text: `Lets you dictate your prompts with the microphone. Adds about ${gb} GB of vocal model. You can turn it off at any time in Settings, on the chat page.` })));
      }
    }

    /* ---- selection ---- */
    function choose(mid, vid) {
      if (vid) sel.set(mid, vid); else sel.delete(mid);
      const c = cards[mid];
      if (vid && c && c.details && vid !== recommended(byModel[mid].m)) c.details.open = true;   // a chosen hidden version must be visible
      update();
    }
    function total() {
      let t = data.engine.installed || (!sel.size && !voice) ? 0 : data.engine.size_bytes;
      sel.forEach((vid, mid) => { t += bytesOf(mid, vid); });
      if (voice && !data.voice.installed) t += data.voice.size_bytes;
      return t;
    }
    /* installed versions that would be deleted by what is ticked */
    function replaced() {
      const out = [];
      sel.forEach((vid, mid) => {
        const { m } = byModel[mid];
        if (!m.installed_variant || m.installed_variant === vid) return;
        const old = m.variants.find((x) => x.id === m.installed_variant);
        out.push({ name: m.name, quant: old ? old.quant : m.installed_variant, bytes: old ? old.size_bytes + ((old.mmproj || {}).size_bytes || 0) : 0 });
      });
      return out;
    }
    const replText = (r) => `Replaces ${r.name} ${r.quant}${r.bytes ? " (" + F.gb(r.bytes) + ")" : ""}, which will be deleted.`;
    const actionBtn = h("button", { class: "btn primary", type: "button" }, opts.actionLabel || "Download selected");
    const actions = h("div", { class: "tot-actions" });
    if (opts.back) actions.append(h("button", { class: "btn", type: "button", onclick: opts.back }, "Back"));
    (opts.extra || []).forEach((b) => actions.append(b));
    actions.append(actionBtn);
    const txt = h("div", { class: "tot-text" });
    const confirmBox = h("div", { class: "tot-confirm" });
    const meter = h("div", { class: "meter", role: "img" }, h("i"));
    totals.append(txt, actions, confirmBox);
    actionBtn.addEventListener("click", () => {
      if (actionBtn.disabled) return;
      const rep = replaced();
      if (!rep.length) { opts.onAction && opts.onAction(selection()); return; }
      const yes = h("button", { class: "btn small danger", type: "button", onclick: () => { LA.clear(confirmBox); opts.onAction && opts.onAction(selection()); } }, "Yes, replace and download");
      LA.clear(confirmBox).append(h("div", { class: "confirm", role: "alertdialog", "aria-label": "Confirm replacing installed versions" },
        h("span", { text: rep.map(replText).join(" ") + " You can download it again later." }),
        yes, h("button", { class: "btn small", type: "button", onclick: () => { LA.clear(confirmBox); actionBtn.focus(); } }, "Keep it")));
      yes.focus();
    });

    function selection() {
      return { models: [...sel].map(([model_id, variant_id]) => ({ model_id, variant_id })), voice };
    }
    function update() {
      rows.forEach((r) => { r.input.checked = sel.get(r.mid) === r.vid && !r.input.disabled; });
      pickBtns.forEach((b) => b.setAttribute("aria-pressed", String(!!b.dataset.vid && sel.get(b.dataset.model) === b.dataset.vid)));
      Object.keys(cards).forEach((mid) => { cards[mid].none.hidden = !sel.has(mid); });
      if (voiceInput) voiceInput.checked = voice;
      const t = total(), over = freeBytes && t > freeBytes;
      const parts = [];
      if (sel.size) parts.push(`${sel.size} model${sel.size > 1 ? "s" : ""}`);
      if (voice && !data.voice.installed) parts.push("voice");
      if (t && !data.engine.installed && (sel.size || voice)) parts.push("engine " + F.gb(data.engine.size_bytes));
      LA.clear(txt); LA.clear(confirmBox);
      const free = freeBytes ? (t ? ` · free on this drive: ${F.gb(freeBytes)}` : ` Free on this drive: ${F.gb(freeBytes)}.`) : "";
      txt.append(h("span", null, (t ? `Download size: ${F.gb(t)}` + (parts.length ? ` (${parts.join(" + ")})` : "") : "Nothing selected yet.") + free));
      replaced().forEach((r) => txt.append(h("span", { class: "repl", text: replText(r) })));
      if (t && freeBytes) {
        meter.className = "meter" + (over ? " over" : "");
        meter.firstChild.style.width = Math.min(100, (t / freeBytes) * 100).toFixed(1) + "%";
        meter.setAttribute("aria-label", `${F.gb(t)} of ${F.gb(freeBytes)} free`);
        txt.append(meter);
      }
      if (over) txt.append(h("span", { class: "over", text: `Not enough free space: about ${F.gb(t - freeBytes)} more is needed. Choose "Don't install" on something or pick a smaller version.` }));
      const nothing = !sel.size && !voice;
      actionBtn.disabled = nothing || !!over;
      if (opts.onChange) opts.onChange(selection());
    }
    update();
    return { getSelection: selection, total, reset() { sel.clear(); voice = false; update(); } };
  }

  /* ---------- job rows (downloads) ---------- */
  const STALL_AFTER_S = 10;   // no data for this long: say so instead of showing a frozen bar
  function jobLabel(j, models) {
    if (j.kind === "engine") return ["AI engine", j.target || ""];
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
      try { await LA.api("/api/jobs/" + what, { job_id: j.id }); } catch (e) { LA.toast(e.message, true); }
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
      word.textContent = jobWord(x, now); text.textContent = jobText(x, now); text.hidden = !text.textContent;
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
    const live = job && job.state === "running" && job.model_id === model.model_id;
    const ended = job && job.model_id === model.model_id && (job.state === "error" || job.state === "cancelled") ? job.state : null;
    const box = h("div", { class: "tune" + (live ? " live" : "") + (ended === "error" ? " st-error" : "") });
    const head = h("div", { class: "tune-head" }, h("span", { class: "job-name" }, model.name,
      h("span", { class: "state-word", text: live ? "Optimising" : model.tuned ? "Optimised" : ended === "error" ? "Failed" : ended === "cancelled" ? "Stopped" : "Waiting" })));
    box.append(head);
    if (live) {
      box.append(h("p", { class: "tune-msg", text: job.message || "Working…" }));
      const pct = job.steps_total ? Math.min(100, (job.step / job.steps_total) * 100) : 0;
      box.append(h("div", { class: "track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": "Optimising " + model.name }, h("i", { style: { width: pct.toFixed(1) + "%" } })));
      head.append(h("span", { class: "note", text: job.steps_total ? `Step ${Math.min(job.step + 1, job.steps_total)} of ${job.steps_total}` : "" }));
    }
    const trials = ((live ? job.trials : (final && final.trials)) || [])
      .filter((t) => !t.model_id || t.model_id === model.model_id);   // one job walks through several models
    if (trials.length) box.append(trialTable(trials));
    if (!live && model.tuned) box.append(h("p", { class: "tune-result", title: resultTitle(model.ctx), text: resultText(model.ctx, model.gen_tps) }));
    return box;
  }
  function resultText(ctx, tps) {
    return F.pagesText(ctx) + (tps ? " · " + F.speedText(tps) : "");
  }
  const resultTitle = (ctx) => F.ctxTitle(ctx);
  function trialTable(trials) {
    const body = h("tbody");
    trials.forEach((t) => body.append(h("tr", null,
      h("td", { text: t.label || "Setting" }),
      h("td", { class: "num", text: t.gen_tps ? Math.round(t.gen_tps) + " tokens/s" : "-" }),
      h("td", { class: t.ok ? "okc" : "badc", text: t.ok ? "Works" : (t.note || "Did not work") }))));
    const table = h("table", { class: "trials" }, 
      h("thead", null, h("tr", null, h("th", { text: "Setting tried" }), h("th", { class: "num", text: "Speed" }), h("th", { text: "Result" }))), body);
    const wrap = h("div", { class: "trials-wrap" }, table);
    setTimeout(() => { wrap.scrollTop = wrap.scrollHeight; }, 0);
    return wrap;
  }

  LA.Catalog = { mount, jobList, tunePanel, resultText, resultTitle };
})();
