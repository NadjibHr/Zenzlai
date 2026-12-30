/* First-run setup wizard: Machine, Models, Download, Optimise, Ready. */
(function () {
  "use strict";
  const LA = window.LA, h = LA.h, F = LA.fmt;
  const STEPS = ["Machine", "Models", "Download", "Optimise", "Ready"];
  const W = (LA.wizard = { step: 0, catalog: null, jobIds: [], selection: null, snap: {}, tuneStarted: false, skipped: false, fromDownload: false, ticks: 0, autoTimer: 0, tuneError: null });
  const body = () => LA.$("wzBody");

  const CHECK = () => LA.svg("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.75, "stroke-linecap": "round", "stroke-linejoin": "round" }, LA.svg("path", { d: "M5 12.5l4.5 4.5L19 7.5" }));

  function stepper() {
    const ol = LA.clear(LA.$("stepper"));
    STEPS.forEach((name, i) => {
      const state = i < W.step ? "done" : i === W.step ? "current" : "todo";
      const dot = h("span", { class: "st-dot" }, state === "done" ? CHECK() : String(i + 1));
      ol.append(h("li", { class: state, "aria-current": state === "current" ? "step" : null }, dot, h("span", { class: "st-label", text: name })));
    });
  }

  function head(title, lead) {
    return h("div", { class: "wz-head" }, h("div", null, h("h1", { text: title }), lead ? h("p", { text: lead }) : null));
  }

  W.go = function (n) {
    clearTimeout(W.autoTimer);
    if (n === 2) W.ticks = 0;
    W.step = n;
    LA.store.set("la.wz.step", String(n), true);
    if (n === 1) W.catalog = null;                                  // what is installed and the free space may have changed
    W.shop = null;
    LA.needJobs = n >= 1 && n <= 3;
    stepper();
    const b = LA.clear(body());
    ({ 0: stepMachine, 1: stepModels, 2: stepDownload, 3: stepOptimise, 4: stepReady })[n](b);
    LA.$("wzScroll").scrollTop = 0;
    if (!LA.$("undo").contains(document.activeElement)) b.focus({ preventScroll: true });      // the last model was just removed
    LA.kick();
  };

  W.enter = function () {
    const st = LA.state;
    if (!W._entered) {
      W._entered = true;
      LA.store.set("la.wizard", "1"); LA.store.set("la.wz.active", "1", true);
      W.skipped = LA.store.get("la.wz.skipped", true) === "1";      // a skip survives a reload of this tab
      let n = parseInt(LA.store.get("la.wz.step", true) || "", 10);
      try { W.jobIds = JSON.parse(LA.store.get("la.wz.jobs", true) || "[]"); W.selection = JSON.parse(LA.store.get("la.wz.sel", true) || "null"); } catch { W.jobIds = []; }
      if (!st.data_root) n = 0;
      else if (st.busy === "tuning") n = 3;
      else if (st.busy === "downloading" || (st.downloads && st.downloads.paused) || (st.installed.length && st.engine === false)) n = 2;
      else if (isNaN(n)) n = st.installed.length ? 3 : 1;
      else if (n >= 2 && !st.installed.length) n = 1;
      W.go(Math.max(0, Math.min(4, n)));
    }
  };
  W.leave = function () { W._entered = false; W.catalog = null; clearTimeout(W.autoTimer); LA.needJobs = false; };

  /* ================= 1. Machine ================= */
  function stepMachine(b) {
    const st = LA.state, hw = st.hardware || {}, cpu = hw.cpu || {}, gpu = hw.gpu || {}, disk = hw.disk || {};
    const mac = hw.os === "macos";
    const cell = (k, v, s) => h("div", { class: "readout" }, h("span", { class: "k", text: k }), h("span", { class: "v", text: v }), s ? h("span", { class: "s", text: s }) : null);
    const archText = mac ? (hw.arch === "arm64" ? "Apple silicon" : "Intel") : hw.arch === "arm64" ? "ARM 64-bit" : "64-bit";
    const cores = cpu.physical_cores ? `${cpu.physical_cores} cores` + (cpu.logical_cores && cpu.logical_cores !== cpu.physical_cores ? `, ${cpu.logical_cores} threads` : "") + (cpu.performance_cores ? `, ${cpu.performance_cores} of them fast` : "") : "";
    const gpuName = gpu.vendor === "none" || !gpu.name ? "No graphics card found" : gpu.name;
    const gpuSub = gpu.vendor === "none" || !gpu.name ? "Models will run on the processor, which is slower."
      : gpu.unified ? `Shares the computer's memory. About ${F.mb(hw.gpu_budget_mb || 0)} of it can hold a model at full speed.`
        : `${F.mb(gpu.vram_mb || 0)} of graphics memory. About ${F.mb(hw.gpu_budget_mb || 0)} can hold a model at full speed.`;

    b.append(head("Your computer", "Zenzlai looked at this computer to find out which models will run well on it. Nothing was sent anywhere."));
    const grid = h("div", { class: "readouts" },
      cell("Computer", `${LA.osName(hw)}${hw.os_version ? " " + String(hw.os_version).replace(/^(macOS|Windows)\s*/i, "") : ""}`, archText),
      cell("Processor", cpu.name || "Unknown processor", cores),
      cell("Memory", F.mb(hw.ram_mb || 0), mac ? "One pool of memory shared by the processor and the graphics chip." : "Normal computer memory."),
      cell("Graphics", gpuName, gpuSub),
      cell("Free disk space", F.mb(disk.free_mb || 0), "On the drive that will hold the models."),
      cell("Models will run on", LA.backendName(hw.backend), "Chosen automatically for this computer."));
    b.append(grid);
    if (hw.forced) b.append(h("p", null, h("span", { class: "chip", text: "Test profile" }), " ", h("span", { class: "caption", text: "These are not this computer's real details. A test profile was forced on purpose." })));
    (hw.notes || []).forEach((n) => b.append(h("p", { class: "note warn", text: n })));

    const input = h("input", { type: "text", id: "rootInput", "aria-label": "Storage folder", spellcheck: "false", autocomplete: "off", "aria-describedby": "rootStatus", value: st.data_root || st.default_root || "" });
    const status = h("p", { class: "note", id: "rootStatus", role: "status" });
    const next = h("button", { class: "btn primary", type: "button", onclick: () => W.go(1) }, "Continue");
    const free = disk.free_mb || 0;
    const showSaved = (mb) => { status.className = "note good"; status.textContent = `Saved. ${F.mb(mb)} free in this folder.` + (mb < 10240 ? " That is not much: models are large." : ""); if (mb < 10240) status.className = "note warn"; };
    if (st.data_root) showSaved(free); else { status.textContent = "Not saved yet. Press “Use this folder” to continue."; }
    next.disabled = !st.data_root;
    const save = h("button", { class: "btn", type: "button" }, "Use this folder");
    save.addEventListener("click", async () => {
      save.disabled = true; status.className = "note"; status.textContent = "Checking the folder…";
      try {
        const r = await LA.api("/api/setup/root", { path: input.value.trim() });
        input.value = r.data_root;
        await LA.refresh();
        W.catalog = null;
        showSaved(r.free_mb); next.disabled = false;
        // refresh the free-space readout
        const readout = grid.querySelectorAll(".readout")[4];
        if (readout) readout.querySelector(".v").textContent = F.mb(r.free_mb);
      } catch (e) { status.className = "note bad"; status.textContent = e.message; next.disabled = !LA.state.data_root; }
      finally { save.disabled = false; }
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") save.click(); });
    input.addEventListener("input", () => { next.disabled = true; status.className = "note"; status.textContent = "Not saved yet. Press “Use this folder” to continue."; });
    b.append(h("section", { class: "panel" }, h("h2", { text: "Where should the models be stored?" }),
      h("p", { class: "caption", text: "Models are big files (several GB each). Pick a drive with plenty of free space. You can leave the suggestion as it is." }),
      h("div", { class: "folder-row" }, h("div", { class: "textbox" }, input), save), status));
    b.append(h("div", { class: "row-actions" }, h("span", { class: "spacer" }), next));
  }

  /* ================= 2. Models ================= */
  async function loadCatalog() {
    if (!W.catalog) W.catalog = await LA.api("/api/catalog");
    return W.catalog;
  }
  function stepModels(b) {
    b.append(head("What to start with", "You can add or remove models at any time on the Models page."));
    const holder = h("div");
    b.append(holder);
    const show = async () => {
      holder.replaceChildren(h("div", { class: "loading-box" }, h("span", { class: "spinner" }), "Checking which models fit this computer…"));
      let data;
      try { data = await loadCatalog(); } catch (e) {
        holder.replaceChildren(h("div", { class: "error-box" }, h("p", { text: e.message }),
          h("div", { class: "row-actions" }, h("button", { class: "btn", type: "button", onclick: show }, "Try again"), h("button", { class: "btn quiet", type: "button", onclick: () => W.go(0) }, "Back"))));
        return;
      }
      holder.replaceChildren();
      if ((data.starters || []).length) starters(holder, data); else oneByOne(holder, data);
    };
    show();
  }
  /* The buttons that leave this step without a download. */
  function wayOut(back) {
    const st = LA.state, d = st.downloads || {}, noEngine = st.engine === false && st.installed.length > 0;
    const out = [h("button", { class: "btn", type: "button", onclick: () => W.go(back) }, "Back")];
    if (d.running || d.paused || noEngine || myJobs().some((j) => OPEN.includes(j.state))) out.push(h("button", { class: "btn quiet", type: "button", onclick: () => W.go(2) }, "Show the downloads"));
    if (st.installed.length && !noEngine) out.push(h("button", { class: "btn quiet", type: "button", onclick: () => W.go(3) }, "Continue without downloading"));
    return out;
  }
  const remember = () => { LA.store.set("la.wz.jobs", JSON.stringify(W.jobIds), true); LA.store.set("la.wz.sel", JSON.stringify(W.selection), true); };
  async function install(sel) {
    const r = await LA.api("/api/install", sel);
    W.jobIds = r.job_ids || []; W.selection = sel; W.snap = {}; W.tuneStarted = false; W.skipped = false; W.catalog = null;
    LA.store.del("la.wz.skipped", true);
    remember();
    W.go(2);
  }

  function starters(holder, data) {
    const model = (x) => data.models.find((m) => m.id === x.model_id), free = ((data.hardware.disk || {}).free_mb || 0) * 1048576;
    const check = (x) => model(x).evaluation.variants.find((e) => e.variant_id === x.variant_id) || {}, caution = (s) => (s.models.map(check).find((e) => e.ram_note) || {}).ram_note;
    const about = {
      quick: (s) => `One tiny${check(s.models[0]).verdict === "fast" ? ", very fast" : ""} model. Good to try Zenzlai today.`,
      smartest: () => "The best model your computer can run. For code, electronics and hard questions.",
      everything: (s) => {
        const all = s.models.map(model), jobs = [["coder", "code"], ["reason", "reasoning"], ["chat", "chat"]].filter(([r]) => all.some((m) => m.roles[0] === r)).map((x) => x[1]);
        if (all.some((m) => m.vision)) jobs.push("pictures");
        return `One for each job: ${jobs.length > 1 ? jobs.slice(0, -1).join(", ") + " and " : ""}${jobs[jobs.length - 1]}.`;
      },
    };
    let voice = !!data.voice.choice && !data.voice.installed;
    const todo = (s) => s.models.filter((x) => !model(x).installed_variant);         // a model that is here stays as it is
    const sizeOf = (x) => LA.Catalog.sizeOf(model(x).variants.find((v) => v.id === x.variant_id));
    const total = (s) => (data.engine.installed ? 0 : data.engine.size_bytes) + (voice ? data.voice.size_bytes : 0) + todo(s).reduce((n, x) => n + sizeOf(x), 0);
    const fits = (s) => !free || total(s) + LA.Catalog.SPARE <= free;
    const list = data.starters, smart = list.find((s) => s.id === "smartest");
    let chosen = [smart, ...list].find((s) => s && fits(s)) || list[0];

    const sum = h("p", { class: "note", role: "status" }), msg = h("p", { class: "note bad", role: "alert" });
    const go = h("button", { class: "btn primary", type: "button", onclick: () => { msg.textContent = ""; install({ models: todo(chosen), voice }).catch((e) => { msg.textContent = e.message; }); } }, "Download and set up");
    const paint = () => {
      const t = total(chosen);
      sum.className = "note" + (fits(chosen) ? "" : " bad");
      sum.textContent = !fits(chosen) ? `Not enough free space: about ${F.gb(t + LA.Catalog.SPARE - free)} more is needed.` : t ? `${F.gb(t)} to download` + (free ? ` · free on this drive: ${F.gb(free)}` : "") : "This is already installed.";
      go.disabled = !t || !fits(chosen);
    };
    const set = h("div", { class: "trio", role: "radiogroup", "aria-label": "What to install" }, list.map((s) => {
      const input = h("input", { type: "radio", name: "starter", value: s.id, onchange: () => { chosen = s; paint(); } });
      input.checked = s === chosen;
      return h("label", null, input, h("span", { class: "gls" }, s.models.map((x) => LA.sign(model(x), 44))), h("b", { text: s.title }),
        h("span", { class: "caption" }, about[s.id](s), h("span", { class: "names", text: s.models.map((x) => model(x).name).join(", ") }), caution(s) ? h("span", { class: "ram-note", text: caution(s) }) : null), h("span", { class: "v-size", text: F.gb(s.bytes) }));
    }));
    const out = wayOut(0);
    holder.append(set, data.voice.choice && !data.voice.installed ? LA.Catalog.voiceOption(data, voice, (on) => { voice = on; paint(); }) : "", msg,
      h("div", { class: "row-actions wz-foot" }, sum, h("span", { class: "spacer" }), out, h("button", { class: "btn", type: "button", onclick: () => { oneByOne(LA.clear(holder), data); body().focus(); } }, "Choose models one by one"), go));
    paint();
  }

  function oneByOne(holder, data) {
    const runs = data.models.some((m) => (m.evaluation.variants || []).some((v) => v.verdict !== "no"));
    if (!runs) holder.append(h("div", { class: "error-box" }, h("p", { text: "None of the models in the catalogue fit this computer's memory. You can still look at the list, but nothing can be downloaded. A computer with more memory, or free space for more, is needed." })));
    else if (!(data.starters || []).length) holder.append(h("p", { class: "note warn", text: "Every model leaves this computer very little memory for other programs, so none is suggested. The smallest ones are the best to try." }));
    W.shop = LA.Catalog.shop(holder, data, { onGet: install });
    holder.append(h("div", { class: "row-actions wz-foot" }, wayOut((data.starters || []).length ? 1 : 0)));
  }

  /* ================= 3. Download ================= */
  const OPEN = ["running", "paused", "error"];                      // not finished: shown whoever started it, also after a restart, when the ids are new
  function myJobs() {
    const dl = LA.jobs.filter((j) => j.kind !== "tune" && j.kind !== "quiz");
    return W.jobIds.length ? dl.filter((j) => W.jobIds.includes(j.id) || OPEN.includes(j.state)) : dl;
  }
  /* What the person cancelled is no longer wanted: it is not missing, and Try again leaves it alone. */
  function dropCancelled(jobs) {
    const sel = W.selection, gone = jobs.filter((j) => j.state === "cancelled").map((j) => j.kind === "voice" ? "voice" : j.target);
    if (!sel || !gone.length) return;
    const models = (sel.models || []).filter((x) => !gone.includes(x.model_id + "/" + x.variant_id)), voice = !!sel.voice && !gone.includes("voice");
    if (models.length === (sel.models || []).length && voice === !!sel.voice) return;
    W.selection = { models, voice }; remember();
  }
  function stepDownload(b) {
    b.append(head("Downloading", "Models are downloaded from the internet. This can take a while for large ones. You can leave this window open and do something else; if the connection drops, the download resumes where it stopped. If you close Zenzlai, what is downloaded is kept, and the downloads wait here, paused."));
    W.foot = "";
    b.append(h("div", { class: "dls", id: "dlJobs", "aria-live": "off" }), h("div", { id: "dlFoot", class: "row-actions" }));
    loadCatalog().then(renderDownload, renderDownload);
    renderDownload();
  }
  function toOptimise() { W.fromDownload = true; W.go(3); }       // only this way in starts optimising by itself
  function retry() {
    const sel = W.selection || {}, want = {}, of = (kind, ...states) => myJobs().filter((j) => j.kind === kind && states.includes(j.state));      // the choice is missing in a new window: then the failed ones say it
    of("model", "error").forEach((j) => { const [model_id, variant_id] = j.target.split("/"); want[model_id] = { model_id, variant_id }; });
    (sel.models || []).forEach((x) => { want[x.model_id] = x; });
    of("model", "paused", "running").forEach((j) => { delete want[j.target.split("/")[0]]; });
    LA.api("/api/install", { models: Object.values(want), voice: (!!sel.voice || of("voice", "error").length > 0) && !of("voice", "paused", "running").length }).then((r) => {
      W.jobIds = [...new Set(W.jobIds.concat(r.job_ids || []))]; remember(); LA.kick();
    }).catch((e) => LA.toast(e.message, true));
  }
  /* Job ids live in this tab, jobs live in the server's memory. After a restart a chosen item may be missing
     and its job unknown: count it as not finished, never as success. Only judged once fresh job lists have arrived. */
  function lostChoices(jobs) {
    const sel = W.selection || {};
    if (W.ticks < 2) return 0;
    const known = (kind, target) => jobs.some((j) => j.kind === kind && (target === null || j.target === target));
    let n = 0;
    (sel.models || []).forEach((x) => {
      const have = LA.state.installed.some((m) => m.model_id === x.model_id);
      if (!have && !known("model", x.model_id + "/" + x.variant_id)) n++;
    });
    if (sel.voice && !LA.state.voice.installed && !known("voice", null)) n++;
    if (LA.state.engine === false && (LA.state.installed.length || (sel.models || []).length) && !jobs.some((j) => j.kind === "engine" && j.state !== "cancelled")) n++;      // nothing runs without it
    return n;
  }
  function renderDownload() {
    const list = LA.$("dlJobs"), foot = LA.$("dlFoot");
    if (!list || W.step !== 2) return;
    const jobs = myJobs(), count = (state) => jobs.filter((j) => j.state === state).length;
    dropCancelled(jobs);
    const active = count("running"), paused = count("paused"), failed = count("error") + lostChoices(jobs), cancelled = count("cancelled"), done = count("done");
    const have = LA.state.installed.length, noEngine = LA.state.engine === false;
    if (jobs.length) LA.Catalog.jobList(list, jobs, W.catalog && W.catalog.models);
    else if (!list.querySelector(".empty-state")) {
      LA.clear(list).append(h("div", { class: "empty-state" }, h("p", { text: have && noEngine ? "The AI engine is missing. Models cannot run without it." : have ? "Everything you chose is already installed." : "No downloads are running." }),
        h("button", { class: "btn", type: "button", onclick: () => W.go(1) }, "Choose models")));
    }
    const look = JSON.stringify([!!active, paused, failed, cancelled, done, jobs.length, have, noEngine]);
    if (look === W.foot) return;                                      // built again every second, a button would lose the keyboard
    W.foot = look;
    LA.clear(foot);
    const stay = cancelled && !(done && have);                        // cancelled, and nothing else came: the person decides how to go on
    if (active || paused || failed || stay) { clearTimeout(W.autoTimer); W.autoTimer = 0; }
    const waiting = paused ? h("p", { class: "note", text: `${paused} download${paused > 1 ? "s are" : " is"} paused. Press play to go on, or cancel ${paused > 1 ? "them" : "it"}.` }) : null;
    const goOn = have ? h("button", { class: "btn quiet", type: "button", disabled: noEngine, onclick: toOptimise }, noEngine ? "Waiting for the engine" : "Continue with what is installed") : null;
    if (active) {
      foot.append(h("span", { class: "note", text: "Downloading… keep this window open." }));
      if (waiting) foot.append(waiting);
      if (failed) foot.append(h("p", { class: "note bad", text: `${failed} download${failed > 1 ? "s" : ""} did not finish.` }), h("button", { class: "btn small", type: "button", onclick: retry }, "Try again"));
    } else if (failed) {
      const engineOnly = failed === 1 && noEngine && jobs.some((j) => j.kind === "engine" && j.state === "cancelled");
      foot.append(h("p", { class: "note bad", text: engineOnly ? "You cancelled the AI engine. No model can run without it." : `${failed} download${failed > 1 ? "s" : ""} did not finish. Check your internet connection, then try again.` }));
      if (waiting) foot.append(waiting);
      const row = h("div", { class: "row-actions" }, h("button", { class: "btn primary", type: "button", onclick: retry }, "Try again"),
        h("button", { class: "btn", type: "button", onclick: () => W.go(1) }, "Back to models"));
      if (goOn) row.append(goOn);
      foot.append(row);
    } else if (paused) {
      foot.append(waiting, h("span", { class: "spacer" }), h("button", { class: "btn", type: "button", onclick: () => W.go(1) }, "Back to models"));
      if (goOn) foot.append(goOn);
    } else if (stay) {
      foot.append(h("p", { class: "note", text: "Cancelled. Nothing is downloading any more." }), h("span", { class: "spacer" }), h("button", { class: have ? "btn" : "btn primary", type: "button", onclick: () => W.go(1) }, "Back to models"));
      if (goOn) foot.append(goOn);
    } else if (jobs.length || have) {
      foot.append(h("span", { class: "note good", text: "All downloads finished." }), h("span", { class: "spacer" }),
        h("button", { class: "btn primary", type: "button", onclick: toOptimise }, "Continue"));
      if (!W.autoTimer && jobs.length) W.autoTimer = setTimeout(() => { if (W.step === 2) toOptimise(); }, 2500);
    }
  }

  /* ================= 4. Optimise ================= */
  function tuneJob() { const t = LA.jobs.filter((j) => j.kind === "tune"); return t[t.length - 1] || null; }
  function stepOptimise(b) {
    b.append(head("Optimising for this computer", "Each model is started up to 12 times with different settings, to find the biggest conversation memory and the best speed that stay stable. This usually takes a few minutes for each model, longer on a slow computer. The computer may be busy and fans may spin up. You can skip this and do it later from the Models page."));
    b.append(h("div", { class: "jobs", id: "tuneList", "aria-live": "off" }), h("div", { id: "tuneFoot", class: "row-actions" }));
    const untuned = LA.state.installed.filter((m) => !m.tuned);
    const job = tuneJob();
    const auto = W.fromDownload; W.fromDownload = false;
    if (auto && untuned.length && !W.tuneStarted && !W.skipped && !(job && job.state === "running")) {
      W.tuneStarted = true; W.tuneError = null;
      LA.api("/api/tune", { model_ids: [] }).then(LA.kick).catch((e) => { W.tuneError = e.message; renderTune(); });
    }
    renderTune();
  }
  function renderTune() {
    const list = LA.$("tuneList"), foot = LA.$("tuneFoot");
    if (!list || W.step !== 3) return;
    const job = tuneJob(), st = LA.state, running = job && job.state === "running";
    if (job && job.model_id) W.snap[job.model_id] = { trials: (job.trials || []).slice() };
    const look = JSON.stringify([st.installed, job, W.tuneError, W.skipped]);
    if (look === list.look) return;                                   // built again every second, a button would lose the keyboard
    list.look = look;
    const had = foot.contains(document.activeElement) && document.activeElement.dataset.k;
    LA.clear(list); LA.clear(foot);
    if (!st.installed.length) {
      list.append(h("div", { class: "empty-state" }, h("p", { text: "No models are installed yet, so there is nothing to optimise." }), h("button", { class: "btn", type: "button", onclick: () => W.go(1) }, "Choose models")));
      return;
    }
    st.installed.forEach((m) => {
      const live = running && job.model_id === m.model_id;
      if (!live && !m.tuned) {
        const box = h("div", { class: "tune" }, h("div", { class: "tune-head" }, h("span", { class: "job-name" }, m.name, h("span", { class: "state-word", text: running ? "Waiting" : "Not optimised" }))));
        const why = !running && job && job.state === "error" ? "Optimising stopped: " + (job.error || "an error occurred") + " This model will run with safe settings."
          : !running && job && job.state === "cancelled" ? "Optimising was stopped. This model will run with safe settings."
            : !running && W.tuneError ? W.tuneError : running ? "Waiting for its turn." : W.skipped ? "Skipped. This model runs with safe settings." : "";
        if (why) box.append(h("p", { class: "tune-msg", text: why }));
        const seen = ((W.snap[m.model_id] || {}).trials || []).filter((t) => !t.model_id || t.model_id === m.model_id);
        if (!running && seen.length) box.append(LA.Catalog.tried(m, seen));
        list.append(box);
      } else list.append(LA.Catalog.tunePanel(m, job, W.snap[m.model_id]));
    });
    const allTuned = st.installed.every((m) => m.tuned);
    if (running) {
      foot.append(h("button", { class: "btn danger", type: "button", "data-k": "stop", onclick: () => LA.api("/api/jobs/cancel", { job_id: job.id }).then(LA.kick).catch((e) => LA.toast(e.message, true)) }, "Stop optimising"),
        h("span", { class: "spacer" }),
        h("button", { class: "btn quiet", type: "button", "data-k": "skip", onclick: skip }, "Skip for now"));
      foot.append(h("p", { class: "caption", style: { flexBasis: "100%" }, text: "Skipping is fine: models then run with safe default settings, and you can optimise later from the Models page." }));
    } else if (allTuned) {
      foot.append(h("span", { class: "note good", text: "All models are optimised." }), h("span", { class: "spacer" }), h("button", { class: "btn primary", type: "button", onclick: () => W.go(4) }, "Continue"));
    } else {
      foot.append(h("button", { class: "btn", type: "button", onclick: () => { W.tuneStarted = false; W.skipped = false; LA.store.del("la.wz.skipped", true); W.tuneError = null; W.fromDownload = true; W.go(3); } }, "Try again"), h("span", { class: "spacer" }),
        h("button", { class: "btn primary", type: "button", onclick: () => W.go(4) }, "Continue with safe settings"));
    }
    const again = had && foot.querySelector(`[data-k="${had}"]`);
    if (again) again.focus();
  }
  async function skip() {
    W.skipped = true; LA.store.set("la.wz.skipped", "1", true);
    const job = tuneJob();
    if (job && job.state === "running") { try { await LA.api("/api/jobs/cancel", { job_id: job.id }); } catch { /* it may have just finished */ } }
    W.go(4);
  }

  /* ================= 5. Ready ================= */
  function stepReady(b) {
    const st = LA.state;
    b.append(head("Ready", "Everything is set up. Here is what is on this computer."));
    const ul = h("ul", { class: "sum-list" });
    st.installed.forEach((m) => ul.append(h("li", null, h("b", { text: m.name }), h("span", { text: LA.roleWords(m) }),
      h("span", { title: m.tuned ? LA.Catalog.resultTitle(m.ctx) : null, text: m.tuned ? LA.Catalog.resultText(m.ctx, m.gen_tps) : "Safe default settings (you can optimise it later)" }))));
    if (!st.installed.length) ul.append(h("li", null, h("span", { text: "No models are installed." })));
    ul.append(h("li", null, h("b", { text: "Voice input" }), h("span", { text: st.voice.installed ? (st.voice.enabled ? "Installed and on. Switch it off at any time in Settings, on the chat page." : "Installed, currently off.") : "Not installed. You can add it from the Models page." })));
    ul.append(h("li", null, h("b", { text: "Storage" }), h("span", { text: st.data_root || "" })));
    b.append(h("section", { class: "panel" }, ul));
    b.append(h("div", { class: "row-actions" },
      h("button", { class: "btn quiet", type: "button", onclick: () => W.go(3) }, "Back"), h("span", { class: "spacer" }),
      h("button", { class: "btn", type: "button", onclick: () => finish("models") }, "Open the Models page"),
      h("button", { class: "btn primary", type: "button", id: "openChat", onclick: () => finish("chat") }, "Open the chat")));
    const btn = LA.$("openChat"); if (btn) btn.focus();
  }
  function finish(where) {
    LA.store.del("la.wizard"); ["la.wz.step", "la.wz.active", "la.wz.skipped", "la.wz.jobs", "la.wz.sel"].forEach((k) => LA.store.del(k, true));
    W.leave();
    location.hash = "#/" + where;
    LA.route();
  }

  W.tick = function () {
    if (W.step === 1 && W.shop) W.shop.update();
    else if (W.step === 2) { W.ticks++; renderDownload(); }
    else if (W.step === 3) renderTune();
  };
})();
