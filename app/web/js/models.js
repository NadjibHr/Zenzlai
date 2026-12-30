/* Models page: installed models, optimise again, remove, add more, export report. */
(function () {
  "use strict";
  const LA = window.LA, h = LA.h, F = LA.fmt;
  const M = (LA.models = { catalog: null, ids: [], tuneId: null, sig: "", catSig: "", built: false, keep: { q: "", on: new Set(), at: {} },
    quizId: null, quizAsk: null, sizeAsk: null, sizeAt: "", size: null, opened: false, quizPick: {}, quizStrict: {}, seenDone: new Set(), promptSig: "", promptErr: {}, promptBusy: null });
  const root = () => LA.$("modelsBody");
  const ROUGH = "Scores are rough: a short test like this can vary from one run to the next. Use it to tell good, average and weak apart, not to rank models precisely.";
  const CODE_TEXT = "The code test runs small programs written by the model on this computer, for up to 5 seconds each.";
  const STRICT_OFF = "Strict protection is off: the model's programs run freely for up to 5 seconds. A badly behaved model could read, change or delete files on this computer. Turn it on to check each program first and block files, the network and other programs. Some good answers are then refused, which can lower the score.";
  const STRICT_ON = "Strict protection is on: each program is checked before it runs and is blocked from files, the network and other programs. This protection is strong but not perfect. Some good answers are refused, which can lower the score.";
  const TESTS = ["reasoning", "code", "pictures"];
  const TEST_NAME = LA.TEST_NAME;
  const TEST_HINT = { reasoning: "short questions on arithmetic, units, electronics and logic", code: "small Python functions, checked by running them", pictures: "questions about simple pictures" };

  /* a word for each score, from the ratio: under 40 % weak, 40 to 75 % average, above 75 % good */
  function scoreWord(sc) {
    const r = sc.total ? sc.score / sc.total : 0;
    return r > 0.75 ? ["Good", "good"] : r >= 0.4 ? ["Average", "warn"] : ["Weak", "bad"];
  }
  /* codeStrict: the protection used for the code test (true / false), or anything else when not known */
  function scoreNode(scores, date, codeStrict) {
    const span = h("span", { class: "scores" });
    TESTS.filter((t) => scores && scores[t]).forEach((t) => {
      const sc = scores[t], [word, cls] = scoreWord(sc);
      span.append(h("span", null, `${TEST_NAME[t]} ${sc.score}/${sc.total} `, h("b", { class: "qw " + cls, text: word })));
    });
    if (date) span.append(h("span", { text: "tested " + date }));
    if (scores && scores.code && typeof codeStrict === "boolean") span.append(h("span", { text: "code protection " + (codeStrict ? "on" : "off") }));
    return span;
  }
  function qualityNode(q) {
    const dates = TESTS.filter((t) => q[t] && q[t].date).map((t) => q[t].date).sort();
    return scoreNode(q, dates.length ? dates[dates.length - 1] : "", (q.code || {}).strict);
  }

  function variantInfo(m) {
    const cat = M.catalog && M.catalog.models.find((x) => x.id === m.model_id);
    const v = cat && cat.variants.find((x) => x.id === m.variant_id);
    return v ? { quant: v.quant, bytes: v.size_bytes + ((v.mmproj || {}).size_bytes || 0) } : { quant: m.variant_id || "", bytes: 0 };
  }

  // The only outside address in the app. Opening it sends nothing: the person writes and posts the report themselves.
  const ISSUES = "https://github.com/NadjibHr/Zenzlai/issues/new?title=" + encodeURIComponent("Problem: ") + "&body=" +
    encodeURIComponent(["What I was doing:", "", "What happened:", "", "What I expected:", "", "Please attach the file zenzlai-report.txt that was just saved to your Downloads folder (drag it into this box). It has no conversations in it.", ""].join(String.fromCharCode(10)));
  function reportProblem() {
    window.open(ISSUES, "_blank", "noopener");   // first, while the click still counts, or the browser blocks the new tab
    exportReport();
  }
  async function exportReport() {
    try {
      const r = await fetch("/api/report");
      if (!r.ok) throw new Error("The report could not be created.");
      const blob = await r.blob();
      const a = h("a", { href: URL.createObjectURL(blob), download: "zenzlai-report.txt" });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      LA.toast("Report saved. It has no conversations in it. Send the file to whoever is helping you.");
    } catch (e) { LA.toast(e.message, true); }
  }

  function build() {
    const b = LA.clear(root());
    M.built = true;
    b.append(h("div", { class: "mv-head" }, h("h1", { text: "Models" }),
      h("div", { class: "spacer" },
        h("button", { class: "btn quiet", type: "button", onclick: reportProblem, title: "Saves the report file, then opens the Zenzlai problems page on GitHub in your browser. Nothing is sent unless you post it there." }, "Report a problem"),
        h("button", { class: "btn", type: "button", onclick: exportReport, title: "Saves a text file about this computer and your settings. It never contains your conversations." }, "Export report"))));
    b.append(h("section", { id: "mvDownloads", "aria-label": "Downloads" }));
    b.append(h("section", { id: "mvProgress", "aria-label": "Work in progress" }));
    b.append(h("section", { id: "mvPrompts", "aria-label": "Optimise new models", "aria-live": "polite" }));
    b.append(h("section", { id: "mvInstalled", "aria-label": "Installed models" }));
    b.append(h("section", { id: "mvAdd", "aria-label": "Get more models" }));
    b.append(h("section", { id: "mvCustom", "aria-label": "Add a model from Hugging Face" }));
    b.append(h("section", { id: "mvComputer" }));
    b.append(h("footer", { class: "made", text: "Made by Zenzlawi" }));
    document.querySelector(".models-view").addEventListener("scroll", LA.closePops);      // an open menu does not move with its row
    buildCustom();
    LA.models.renderComputer();
  }

  /* ---------- add a model from Hugging Face (built once: the page poll never redraws it) ---------- */
  const VERDICT = { fast: "Fast", slow: "Works, slower", no: "Won't fit" };
  const ROLE_CHOICES = [["coder", "Code", "writes, fixes and explains programs"], ["reason", "Reasoning", "maths, electronics, plans"],
    ["chat", "Chat", "everyday questions and texts"], ["vision", "Pictures", "looks at pictures (needs an image file)"]];
  const C = { ctl: null };
  const OFFLINE = "The local server is not running. Start Zenzlai again, then reload this page.";

  function goTop() {
    window.scrollTo(0, 0);
    const v = document.querySelector(".models-view"); if (v) v.scrollTop = 0;
  }

  function buildCustom() {
    const el = LA.$("mvCustom");
    const input = h("input", { type: "text", id: "hfRepo", spellcheck: "false", autocomplete: "off", placeholder: "owner/name or huggingface.co/owner/name",
      "aria-label": "Hugging Face model address", "aria-describedby": "hfHelp" });
    const go = h("button", { class: "btn", type: "button", id: "hfGo" }, "Look it up");
    const out = h("div", { id: "hfOut" });
    const mark = (on) => { input.setAttribute("aria-invalid", on ? "true" : "false"); input.parentNode.classList.toggle("bad", on); };
    C.mark = mark;
    el.append(h("div", { class: "sec-title", text: "Add a model from Hugging Face" }),
      h("p", { class: "caption", id: "hfHelp", text: "For people who already know which model they want. Paste the address of its page on Hugging Face. Only models made of a single GGUF file can be added. They start with safe settings; optimise them afterwards to tune them for this computer." }),
      h("div", { class: "folder-row" }, h("div", { class: "textbox" }, input), go), out);
    go.addEventListener("click", () => lookup(input.value));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") lookup(input.value); });
    input.addEventListener("input", () => mark(false));
  }

  function customError(text, again) {
    LA.clear(LA.$("hfOut")).append(h("div", { class: "error-box", role: "alert" }, h("p", { text }),
      again ? h("button", { class: "btn small", type: "button", onclick: again }, "Try again") : null));
    C.mark(true);
    LA.$("hfRepo").focus();
  }

  async function lookup(text) {
    const out = LA.$("hfOut"), go = LA.$("hfGo");
    if (!String(text || "").trim()) { customError("Paste the address of a model on Hugging Face, for example owner/name."); return; }
    if (C.ctl) C.ctl.abort();
    C.mark(false);
    const ctl = (C.ctl = new AbortController());
    const stop = h("button", { class: "btn small", type: "button", onclick: () => ctl.abort() }, "Cancel");
    LA.clear(out).append(h("div", { class: "loading-box", role: "status" }, h("span", { class: "spinner" }), "Reading the file list from Hugging Face…", stop));
    go.disabled = true;
    setTimeout(() => stop.focus(), 0);
    try {
      let r;
      try { r = await fetch("/api/custom/lookup", { method: "POST", body: JSON.stringify({ repo: text }), signal: ctl.signal }); }
      catch (e) { if (e.name === "AbortError") throw e; const x = new Error(OFFLINE); x.status = 503; throw x; }
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { const x = new Error(j.error || "The local server did not answer."); x.status = r.status; throw x; }
      if (C.ctl === ctl) renderFound(j);
    } catch (e) {
      if (C.ctl !== ctl) return;
      if (e.name === "AbortError") LA.clear(out).append(h("p", { class: "note", role: "status", text: "Look-up cancelled. Nothing was added." }));
      else customError(e.message, e.status >= 429 ? () => lookup(text) : null);      // a typo is not fixed by trying again
    } finally {
      if (C.ctl === ctl) { C.ctl = null; go.disabled = false; }
    }
  }

  function renderFound(d) {
    const out = LA.clear(LA.$("hfOut"));
    const files = d.files || [], projectors = d.projectors || [];
    if (!files.length) { out.append(h("div", { class: "empty-state" }, h("p", { text: "No usable files were found in this repository." }))); return; }
    const free = ((LA.state && LA.state.hardware.disk) || {}).free_mb || 0;
    const fits = (v) => files.filter((f) => f.verdict === v);
    let chosen = ((fits("fast").slice(-1)[0] || fits("slow").slice(-1)[0]) || {}).file || null;
    let mm = (projectors.find((p) => p.default) || {}).file || "";
    const roles = new Set(mm ? ["chat", "vision"] : ["chat"]);
    let uncensored = false, moe = false;

    const box = h("div", { class: "panel hf-found", role: "group", "aria-label": "Files of " + d.repo });
    box.append(h("h2", { text: d.repo }),
      h("p", { class: "caption", text: `${files.length} model file${files.length > 1 ? "s" : ""}, smallest first. Smaller files need less memory and run faster; larger ones usually answer better.` }));
    if (d.split_parts) box.append(h("p", { class: "note warn", text: `${d.split_parts} file${d.split_parts > 1 ? "s" : ""} cut into several parts ${d.split_parts > 1 ? "were" : "was"} left out: those cannot be added here.` }));

    const ul = h("ul", { class: "variants", role: "radiogroup", "aria-label": "Model file" });
    files.forEach((f, i) => {
      const input = h("input", { type: "radio", name: "hfFile", id: "hf-file-" + i, "aria-label": `${f.quant}, ${F.gb(f.size_bytes)}, ${VERDICT[f.verdict] || f.verdict}` });
      input.checked = f.file === chosen;
      input.addEventListener("change", () => { if (input.checked) { chosen = f.file; update(); } });
      const main = h("span", { class: "v-main" }, h("span", { class: "v-q", text: f.quant }), h("span", { class: "v-size", text: F.gb(f.size_bytes) }),
        h("span", { class: "badge " + f.verdict, text: VERDICT[f.verdict] || f.verdict }));
      ul.append(h("li", null, h("label", { class: "variant", for: input.id }, input, main, h("span", { class: "v-reason" }, h("span", { class: "v-file", text: f.file }), " ", f.reason || ""))));
    });
    box.append(h("div", { class: "sec-title", text: "1 · Model file" }), ul);

    const sel = h("select", { id: "hfMm", class: "hf-select", "aria-label": "Image file" },
      h("option", { value: "", text: "No image file (the model will not read pictures)" }),
      projectors.map((p) => h("option", { value: p.file, text: `${p.file} · ${F.gb(p.size_bytes)}` + (p.default ? " · suggested" : "") })));
    sel.value = mm;
    sel.addEventListener("change", () => { mm = sel.value; if (mm) roles.add("vision"); else roles.delete("vision"); update(); });
    if (projectors.length) box.append(h("div", { class: "sec-title", text: "2 · Image file" }),
      h("p", { class: "caption", text: "This repository also has image files. With one, the model can read pictures; it adds a little to the download." }), sel);

    const nameIn = h("input", { type: "text", id: "hfName", maxlength: "60", spellcheck: "false", autocomplete: "off", "aria-label": "Name shown in the app" });
    nameIn.value = d.name || "";
    nameIn.addEventListener("input", update);
    box.append(h("div", { class: "sec-title", text: (projectors.length ? "3" : "2") + " · Name and uses" }),
      h("label", { class: "caption", for: "hfName", text: "Name shown in the app" }), h("div", { class: "textbox" }, nameIn));

    const roleBoxes = {};
    const opts = h("div", { class: "qopts", role: "group", "aria-label": "What the model is for" });
    ROLE_CHOICES.forEach(([r, label, hint]) => {
      const input = h("input", { type: "checkbox", id: "hf-role-" + r });
      input.addEventListener("change", () => { if (input.checked) roles.add(r); else roles.delete(r); update(); });
      roleBoxes[r] = input;
      opts.append(h("label", { class: "qopt", for: input.id }, input, h("b", { text: label }), h("span", { text: hint })));
    });
    const flag = (id, label, hint, set) => {
      const input = h("input", { type: "checkbox", id });
      input.addEventListener("change", () => set(input.checked));
      return h("label", { class: "qopt", for: id }, input, h("b", { text: label }), h("span", { text: hint }));
    };
    opts.append(flag("hf-unc", "Uncensored", "tick if the model was changed to answer everything; it is then picked only when you ask for uncensored answers", (v) => { uncensored = v; }),
      flag("hf-moe", "Mixture-of-experts model (MoE)", "tick only if the model page says it is one; if unsure, leave it off and it is treated as an ordinary model, the cautious choice", (v) => { moe = v; }));
    box.append(h("p", { class: "caption", text: "What is it for? Tick at least one." }), opts);

    const sum = h("p", { class: "note", role: "status" });
    const msg = h("p", { class: "note bad", role: "alert" });
    const confirmBox = h("div");
    const add = h("button", { class: "btn primary", type: "button", onclick: () => install(false) }, "Download and add");
    box.append(sum, msg, confirmBox, h("div", { class: "row-actions" }, add,
      h("button", { class: "btn quiet", type: "button", onclick: () => { LA.clear(LA.$("hfOut")); LA.$("hfRepo").focus(); } }, "Start over")));
    out.append(box);

    function update() {
      const f = files.find((x) => x.file === chosen), p = projectors.find((x) => x.file === mm);
      roleBoxes.vision.disabled = !mm;
      Object.entries(roleBoxes).forEach(([r, input]) => { input.checked = roles.has(r); });
      const bytes = (f ? f.size_bytes : 0) + (p ? p.size_bytes : 0);
      const parts = [];
      if (!f) parts.push("Choose a model file.");
      else {
        parts.push(`Download size: ${F.gb(bytes)}` + (free ? ` · free on this drive: ${F.mb(free)}` : ""));
        if (f.verdict === "no") parts.push("This file is too big for this computer.");
      }
      if (!roles.size) parts.push("Tick at least one thing the model is for.");
      if (!nameIn.value.trim()) parts.push("Give the model a name.");
      sum.textContent = parts.join(" ");
      sum.className = "note" + ((f && f.verdict === "no") || !roles.size || !nameIn.value.trim() ? " warn" : "");
      add.disabled = !f || !roles.size || !nameIn.value.trim();
      LA.clear(confirmBox);
    }

    async function install(confirm) {
      add.disabled = true; msg.textContent = ""; LA.clear(confirmBox);
      try {
        const r = await LA.api("/api/custom/install", { repo: d.repo, file: chosen, mmproj: mm || null, name: nameIn.value,
          roles: ROLE_CHOICES.map((x) => x[0]).filter((x) => roles.has(x)), uncensored, moe, confirm });
        M.ids = M.ids.concat(r.job_ids || []);
        LA.toast(`${r.name} was added. Its download has started; progress is shown at the top of this page.`);
        LA.clear(LA.$("hfOut")); LA.$("hfRepo").value = "";
        M.catalog = null; loadCatalog();
        await LA.kick(); goTop();
      } catch (e) {
        add.disabled = false;
        if (e.status === 409 && e.data && e.data.needs_confirm) {
          const yes = h("button", { class: "btn small danger", type: "button", onclick: () => install(true) }, "Install anyway");
          confirmBox.append(h("div", { class: "confirm", role: "alertdialog", "aria-label": "Confirm a model that will not fit" },
            h("span", { text: e.message }), yes,
            h("button", { class: "btn small", type: "button", onclick: () => { LA.clear(confirmBox); const c = ul.querySelector("input:checked"); if (c) c.focus(); } }, "Choose another file")));
          setTimeout(() => yes.focus(), 0);
        } else msg.textContent = e.message;
      }
    }
    update();
    setTimeout(() => { const c = ul.querySelector("input:checked") || ul.querySelector("input"); if (c) c.focus(); }, 0);
  }

  async function forget(m) {
    try { await LA.api("/api/models/remove", { model_id: m.id }); LA.undoFocus = m.id; M.catalog = null; await LA.refresh(); loadCatalog(); }
    catch (e) { LA.toast(e.message, true); }
  }

  M.renderComputer = function () {
    const el = LA.$("mvComputer"); if (!el || !LA.state) return;
    const hw = LA.state.hardware, gpu = hw.gpu || {};
    LA.clear(el).append(h("div", { class: "sec-title", text: "This computer" }),
      h("p", { class: "caption", text: [LA.osName(hw), (hw.cpu || {}).name, F.mb(hw.ram_mb || 0) + " memory", gpu.vendor === "none" ? "no graphics card" : gpu.name, F.mb((hw.disk || {}).free_mb || 0) + " free on the storage drive"].filter(Boolean).join(" · ") }),
      h("p", { class: "caption", text: "Storage folder: " + (LA.state.data_root || "") }));
  };

  /* ---------- quality test panel ---------- */
  function quizTable(results) {
    const body = h("tbody");
    results.forEach((r) => body.append(h("tr", null,
      h("td", { text: TEST_NAME[r.test] || r.test }),
      h("td", { text: r.question }),
      h("td", { class: r.ok ? "okc" : "badc" }, h("span", { class: r.ok ? "qw" : "qw bad", text: r.ok ? "Right" : "Wrong" }), !r.ok && r.note ? " · " + r.note : null))));
    const wrap = h("div", { class: "trials-wrap" }, h("table", { class: "trials" },
      h("thead", null, h("tr", null, h("th", { text: "Test" }), h("th", { text: "Question" }), h("th", { text: "Result" }))), body));
    setTimeout(() => { wrap.scrollTop = wrap.scrollHeight; }, 0);
    return wrap;
  }
  function quizPanel(j) {
    const m = LA.model(j.model_id) || { name: LA.name(j.model_id) };
    const live = j.state === "running" || j.state === "queued";
    const word = { queued: "Waiting", running: "Testing quality", done: "Test finished", error: "Failed", cancelled: "Stopped" }[j.state] || j.state;
    const box = h("div", { class: "tune" + (live ? " live" : ""), role: "region", "aria-label": "Quality test of " + m.name });
    const head = h("div", { class: "tune-head" }, h("span", { class: "job-name" }, m.name, h("span", { class: "state-word", text: word })));
    if (live && j.steps_total) head.append(h("span", { class: "note", text: `Question ${Math.min(j.step + 1, j.steps_total)} of ${j.steps_total}` }));
    box.append(head);
    if (live) {
      box.append(h("p", { class: "tune-msg", text: j.message || "Working…" }));
      const pct = j.steps_total ? Math.min(100, (j.step / j.steps_total) * 100) : 0;
      box.append(h("div", { class: "track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": "Quality test of " + m.name }, h("i", { style: { width: pct.toFixed(1) + "%" } })));
    }
    if ((j.results || []).length) box.append(quizTable(j.results));
    if (j.state === "done") box.append(h("p", { class: "tune-result" }, scoreNode(j.scores, "", j.strict)), h("p", { class: "q-note", text: ROUGH }));
    else if (j.state === "cancelled") box.append(h("p", { class: "tune-msg", text: "The test was stopped. Tests that had finished were saved." }));
    else if (j.state === "error") box.append(h("p", { class: "note bad", role: "alert", text: "The test stopped: " + (j.error || "an error occurred.") }));
    box.append(h("div", { class: "row-actions" }, live
      ? h("button", { class: "btn small danger", type: "button", "data-k": "quiz-stop", onclick: () => LA.api("/api/jobs/cancel", { job_id: j.id }).then(LA.kick).catch((e) => LA.toast(e.message, true)) }, "Stop the test")
      : h("button", { class: "btn small", type: "button", "data-k": "quiz-close", onclick: () => { M.quizId = null; renderProgress(); } }, "Close")));
    return box;
  }

  /* ---------- "Optimise it now?" prompt: one per model, shown after a download from this page finishes ---------- */
  const listGet = (k) => { try { const v = JSON.parse(LA.store.get(k) || "[]"); return Array.isArray(v) ? v : []; } catch { return []; } };
  const listSet = (k, v) => LA.store.set(k, JSON.stringify(v));
  const PENDING = "la.optPending", ANSWERED = "la.optAnswered";
  function pendingAdd(id) {
    listSet(ANSWERED, listGet(ANSWERED).filter((x) => x !== id));     // a fresh download is a new question
    const p = listGet(PENDING); if (!p.includes(id)) listSet(PENDING, p.concat(id));
  }
  function answer(id) {
    listSet(PENDING, listGet(PENDING).filter((x) => x !== id));
    const a = listGet(ANSWERED); if (!a.includes(id)) listSet(ANSWERED, a.concat(id));
    delete M.promptErr[id]; M.promptSig = "";
  }
  function watchDownloads() {
    LA.jobs.forEach((j) => {
      if (j.kind !== "model" || j.state !== "done" || !M.ids.includes(j.id) || M.seenDone.has(j.id)) return;
      const id = String(j.target || "").split("/")[0];
      const m = LA.model(id);
      if (!m) return;                                                 // not registered yet: look again on the next poll
      M.seenDone.add(j.id);
      if (!m.tuned) pendingAdd(id);
    });
  }
  function chipWord() {
    const g = ((LA.state.hardware || {}).gpu || {});
    return g.vendor === "none" ? "the processor" : g.vendor === "apple" ? "the graphics chip" : "the graphics card";
  }
  async function optimiseNow(id) {
    M.promptBusy = id; M.promptSig = ""; renderPrompts();
    try {
      const r = await LA.api("/api/tune", { model_ids: [id] });
      M.tuneId = r.job_id; answer(id);
    } catch (e) { M.promptErr[id] = e.message; LA.toast(e.message, true); }
    M.promptBusy = null; M.promptSig = "";
    await LA.kick(); renderPrompts();
    const p = LA.$("mvProgress"); if (p && p.scrollIntoView) p.scrollIntoView({ block: "nearest" });
  }
  function renderPrompts() {
    const el = LA.$("mvPrompts"); if (!el || !LA.state) return;
    const st = LA.state, done = listGet(ANSWERED);
    const ids = listGet(PENDING).filter((id) => {
      const m = LA.model(id);
      if (m && m.tuned) answer(id);                                   // optimised some other way: nothing left to ask
      return !!m && !m.tuned && !done.includes(id);
    });
    const show = st.busy || st.loading ? [] : ids;                    // wait until "Optimise model now" can start
    if ((st.busy || st.loading) && Object.keys(M.promptErr).length) M.promptErr = {};   // what blocked the start has changed: drop the old message
    const sig = JSON.stringify([show.map((id) => [id, LA.name(id)]), M.promptBusy, M.promptErr, chipWord()]);
    if (sig === M.promptSig) return;
    M.promptSig = sig;
    const had = el.contains(document.activeElement) ? (document.activeElement.dataset || {}).k : null;
    LA.clear(el);
    show.forEach((id) => {
      const name = LA.name(id), err = M.promptErr[id], busy = M.promptBusy === id;
      const go = h("button", { class: "btn small primary", type: "button", "data-k": "opt-go-" + id, disabled: busy, onclick: () => optimiseNow(id) }, "Optimise model now");
      const skip = h("button", { class: "btn small", type: "button", "data-k": "opt-skip-" + id, disabled: busy, onclick: () => { answer(id); renderPrompts(); } }, "Skip for now");
      el.append(h("div", { class: "panel opt-prompt", role: "group", "aria-label": "Optimise " + name },
        h("p", { text: `${name} is installed. Optimise it for this computer now? This takes a few minutes and uses ${chipWord()}. Until then it runs with safe default settings.` }),
        err ? h("p", { class: "note bad", role: "alert", text: err }) : null,
        h("div", { class: "row-actions" }, go, skip)));
    });
    if (had) { const again = el.querySelector(`[data-k="${had}"]`); if (again) again.focus(); }
  }

  function downloads() { return LA.jobs.filter((j) => j.kind !== "tune" && j.kind !== "quiz" && (["running", "paused", "error"].includes(j.state) || M.ids.includes(j.id))); }
  function failedModels() {                                            // a forgotten custom model cannot be retried
    const known = (id) => !M.catalog || M.catalog.models.some((x) => x.id === id);
    return downloads().filter((j) => j.state === "error" && j.kind === "model" && known(String(j.target || "").split("/")[0]));
  }
  async function tryAgain() {
    try {
      const r = await LA.api("/api/install", { models: failedModels().map((j) => { const [model_id, variant_id] = j.target.split("/"); return { model_id, variant_id }; }) });
      M.ids = M.ids.concat(r.job_ids || []);
    } catch (e) { LA.toast(e.message, true); }
    LA.kick();
  }
  function renderDownloads() {
    const el = LA.$("mvDownloads"), jobs = downloads();
    if (!jobs.length) { LA.clear(el); return; }
    if (!el.firstChild) el.append(h("h2", { class: "sec-title", text: "Downloads" }), h("div", { class: "dls" }), h("div", { class: "row-actions" }, h("button", { class: "btn small", type: "button", onclick: tryAgain }, "Try the failed download again")));
    LA.Catalog.jobList(el.children[1], jobs, M.catalog && M.catalog.models, (j) => { if (!M.ids.includes(j.id)) M.ids.push(j.id); });     // from now on it belongs to this page: stays in the list, and is offered for optimising when done
    el.children[2].hidden = !failedModels().length;
  }

  function renderProgress() {
    const el = LA.$("mvProgress"); if (!el) return;
    const tj = LA.jobs.filter((j) => j.kind === "tune").slice(-1)[0];
    const showTune = tj && (tj.state === "running" || tj.id === M.tuneId);
    const qj = LA.jobs.filter((j) => j.kind === "quiz").slice(-1)[0];
    const showQuiz = qj && (qj.state === "running" || qj.state === "queued" || qj.id === M.quizId);
    const look = JSON.stringify([showTune && [tj, LA.model(tj.model_id)], showQuiz && [qj, LA.model(qj.model_id)]]);
    if (look === el.look) return;
    el.look = look;
    const focused = el.contains(document.activeElement) && document.activeElement.dataset ? document.activeElement.dataset.k : null;
    LA.clear(el);
    if (showQuiz) {
      el.append(h("div", { class: "sec-title", text: "Quality test" }), quizPanel(qj));
    }
    if (showTune) el.append(h("div", { class: "sec-title", text: tj.state === "running" ? "Optimising" : "Optimising has ended" }), h("div", { class: "jobs" }, tuneBox(tj)));
    if (focused) { const again = el.querySelector(`[data-k="${focused}"]`); if (again) again.focus(); }
  }
  function tuneBox(tj) {
    const m = LA.model(tj.model_id) || { model_id: tj.model_id, name: LA.name(tj.model_id), tuned: false };
    const panel = LA.Catalog.tunePanel(m, tj, { trials: tj.trials });
    if (tj.state === "cancelled") panel.append(h("p", { class: "tune-msg", text: "Optimising was stopped. This model keeps the settings it had." }));
    else if (tj.state === "error") panel.append(h("p", { class: "tune-msg", text: "Optimising stopped: " + (tj.error || "an error occurred") + " This model keeps the settings it had." }));
    panel.append(h("div", { class: "row-actions" }, tj.state === "running"
      ? h("button", { class: "btn small danger", type: "button", "data-k": "tune", onclick: () => LA.api("/api/jobs/cancel", { job_id: tj.id }).then(LA.kick).catch((e) => LA.toast(e.message, true)) }, "Stop optimising")
      : h("button", { class: "btn small", type: "button", "data-k": "tune", onclick: () => { M.tuneId = null; renderProgress(); } }, "Close")));
    return panel;
  }

  function quizChooser(m, busy) {
    const pick = M.quizPick[m.model_id] || (M.quizPick[m.model_id] = new Set(["reasoning"]));
    const offered = ((m.quiz_tests || {}).offered) || ["reasoning", "code"];
    const hasCode = offered.includes("code");
    const refresh = () => { start.disabled = !pick.size || !!busy; };
    const boxes = offered.filter((t) => t !== "code").map((t) => {
      const input = h("input", { type: "checkbox", id: `qt-${m.model_id}-${t}` });
      input.checked = pick.has(t);
      input.addEventListener("change", () => { if (input.checked) pick.add(t); else pick.delete(t); refresh(); });
      return h("label", { class: "qopt", for: input.id }, input, h("b", { text: TEST_NAME[t] }), h("span", { text: TEST_HINT[t] }));
    });
    let codeBlock = null;
    if (hasCode) {
      const input = h("input", { type: "checkbox", id: `qt-${m.model_id}-code` });
      input.checked = pick.has("code");
      // strict protection: off unless switched on for this run; only usable while the code test is ticked
      const sw = h("input", { type: "checkbox", role: "switch", id: `qs-${m.model_id}`, "aria-describedby": `qs-${m.model_id}-note` });
      sw.checked = !!M.quizStrict[m.model_id];
      sw.disabled = !input.checked;
      const state = h("p", { id: `qs-${m.model_id}-note`, "aria-live": "polite" });
      const showState = () => { state.className = "note" + (sw.checked ? "" : " warn"); state.textContent = sw.checked ? STRICT_ON : STRICT_OFF; };
      showState();
      input.addEventListener("change", () => { if (input.checked) pick.add("code"); else pick.delete("code"); sw.disabled = !input.checked; refresh(); });
      sw.addEventListener("change", () => { M.quizStrict[m.model_id] = sw.checked; showState(); });
      codeBlock = h("div", { class: "quiz-code" },
        h("label", { class: "qopt", for: input.id }, input, h("b", { text: "Also run the code test" }), h("span", { text: TEST_HINT.code })),
        h("p", { class: "note", text: CODE_TEXT }),
        h("label", { class: "switch", for: sw.id }, sw, h("span", { text: "Strict protection" })),
        state);
    }
    const start = h("button", { class: "btn small primary", type: "button", disabled: !pick.size || !!busy, onclick: async () => {
      start.disabled = true;
      // built from what is ticked now, and always sent, with the protection chosen for this run
      const tests = TESTS.filter((t) => pick.has(t) && (t !== "code" || hasCode));
      const strict = tests.includes("code") && !!M.quizStrict[m.model_id];
      try {
        const r = await LA.api("/api/quiz", { model_id: m.model_id, tests, strict });
        M.quizStrict[m.model_id] = false;                            // the switch is not remembered for the next run
        M.quizId = r.job_id; M.quizAsk = null; M.sig = "";
        await LA.kick();
        const p = LA.$("mvProgress"); if (p && p.scrollIntoView) p.scrollIntoView({ block: "nearest" });
      } catch (e) { LA.toast(e.message, true); start.disabled = false; }
    } }, "Start the test");
    const box = h("div", { class: "quiz-ask", role: "group", "aria-label": "Quality test of " + m.name },
      h("p", { text: `The model is loaded and answers a few short questions with known answers. This takes from a few minutes to about half an hour on a slow computer. You can stop it at any time.` }),
      h("div", { class: "qopts" }, boxes), codeBlock,
      h("div", { class: "row-actions" }, start, h("button", { class: "btn small", type: "button", onclick: () => { M.quizAsk = null; M.sig = ""; renderInstalled(); } }, "Cancel")));
    if (M.opened) setTimeout(() => { const f = box.querySelector("input"); if (f && !box.contains(document.activeElement)) f.focus(); }, 0);
    M.opened = false;                                                // built again later, it must not take the keyboard
    return box;
  }

  function toMenu(m) { const b = LA.$("mvInstalled").querySelector(`[data-k="more-${m.model_id}"]`); if (b) b.focus(); }
  async function showTried(m) {
    M.triedAsk = M.triedAsk === m.model_id ? null : m.model_id; M.tried = null; M.quizAsk = M.sizeAsk = null; M.opened = !!M.triedAsk; M.sig = ""; renderInstalled();
    if (!M.triedAsk) return;
    let got;
    try { got = await LA.api("/api/tried/" + encodeURIComponent(m.model_id)); } catch (e) { got = { model_id: m.model_id, error: e.message }; }
    if (M.triedAsk !== m.model_id) return;                           // closed meanwhile, or another one is open
    M.tried = got; M.sig = ""; renderInstalled();
  }
  function triedBox(m) {
    const got = M.tried, shut = h("button", { class: "btn small", type: "button", "data-k": "tried-close", onclick: () => { M.triedAsk = null; M.sig = ""; renderInstalled(); toMenu(m); } }, "Close");
    if (M.opened) setTimeout(() => { const b = LA.$("mvInstalled").querySelector('[data-k="tried-close"]'); if (b) { b.focus({ preventScroll: true }); b.parentElement.scrollIntoView({ block: "nearest" }); } }, 0);      // looked up: the answer may have come and the box been built again
    if (got) M.opened = false;
    return h("div", { class: "size-ask", role: "group", "aria-label": "What was tried for " + m.name },
      !got ? h("p", { text: "Reading what was tried…" }) : got.error ? h("p", { class: "note bad", role: "alert", text: got.error }) : [LA.Catalog.tried(m, got.trials), got.date ? h("p", { class: "caption", text: `Measured on ${got.date}.` }) : null], shut);
  }

  function sizeChooser(m, known) {
    const opened = M.opened; M.opened = false;
    const close = () => { M.sizeAsk = null; M.sig = ""; renderInstalled(); toMenu(m); };
    const shut = h("button", { class: "btn small quiet", type: "button", onclick: close }, "Close");
    if (!known || known.variants.length < 2) {
      if (opened) setTimeout(() => shut.focus(), 0);
      return h("div", { class: "size-ask" }, h("p", { text: !M.catalog ? "Checking which sizes fit this computer…" : `${m.name} has no other size.` }), shut);
    }
    const p = (M.size = LA.Catalog.picker(M.catalog, known, { word: "Change", at: M.sizeAt, onPick: (v) => { M.sizeAt = v; }, onGet: async (sel) => { await get(sel); M.sizeAsk = null; M.sig = ""; renderInstalled(); } }));      // the keyboard stays at the progress, where get() put it
    p.id = m.model_id;
    if (opened) setTimeout(() => p.select.focus(), 0);
    return h("div", { class: "size-ask", role: "group", "aria-label": "Another size of " + m.name },
      h("p", { text: "Choose another size of this model. It takes the place of the one you have once it is downloaded." + (LA.state.running === m.model_id ? " This model is loaded now: it stops when the download starts." : "") }), p.select, p.fit, h("div", { class: "row-actions" }, p.button, shut), p.ask);
  }

  async function remove(m, button) {
    button.disabled = true;
    LA.undoFocus = m.model_id;                                      // the button is in a menu that has closed
    try { await LA.api("/api/models/remove", { model_id: m.model_id }); M.catalog = null; M.catSig = ""; await LA.refresh(); loadCatalog(); }
    catch (e) { LA.undoFocus = null; LA.toast(e.message, true); button.disabled = false; }
  }

  /* What is missing before this model can read pictures. */
  function eyes(m, busy) {
    if (m.pictures === "engine") return ["Can read pictures with a newer engine. Update it in Settings."];
    const job = LA.jobs.find((j) => j.kind === "model" && String(j.target).split("/")[0] === m.model_id && ["running", "paused"].includes(j.state));
    if (job) return [job.state === "paused" ? "Its picture part is paused." : "Its picture part is on its way."];
    return ["Can read pictures too. ", h("button", { class: "btn small", type: "button", "data-k": "eyes-" + m.model_id, disabled: busy === "tuning" || busy === "testing",
      onclick: async () => { try { const r = await LA.api("/api/models/pictures", { model_id: m.model_id }); M.ids = M.ids.concat(r.job_ids || []); await LA.kick(); goTop(); } catch (e) { LA.toast(e.message, true); } } }, `Add pictures, ${F.gb(m.pictures_bytes)}`)];
  }
  function renderInstalled() {
    const el = LA.$("mvInstalled"); if (!el) return;
    const st = LA.state, busy = st.busy;
    if (busy === "tuning") M.triedAsk = null;                        // it will be out of date
    const sig = JSON.stringify([st.installed, st.running, busy, st.installed.map((m) => m.pictures === "add" && eyes(m)[0]), M.quizAsk, M.sizeAsk, M.triedAsk, !!M.catalog]);
    if (sig === M.sig || (M.sig && el.querySelector(":popover-open"))) return;      // an open menu is not taken away by the poll: the next one after it closes paints
    M.sig = sig; M.size = null;
    const had = el.contains(document.activeElement) && document.activeElement.dataset.k;
    LA.clear(el).append(h("div", { class: "sec-title", text: "On this computer · " + st.installed.length }));
    if (!st.installed.length) el.append(h("div", { class: "empty-state" }, h("p", { text: "No models are installed." })));
    const speeds = st.installed.filter((m) => m.tuned && m.gen_tps).map((m) => m.gen_tps), fastest = Math.max(...speeds);
    const list = h("ul", { class: "mine-list" });
    const fact = (name, ...value) => h("div", null, h("dt", { text: name }), h("dd", null, ...value));
    st.installed.forEach((m) => {
      const info = variantInfo(m);
      const speed = !m.tuned || !m.gen_tps ? ["Not measured yet"] : [`${Math.round(m.gen_tps)} tokens/s · ${F.speedWord(m.gen_tps)}`,
        speeds.length > 1 ? h("span", { class: "spd", title: "Compared with your fastest model" }, h("i", { style: { width: Math.round(m.gen_tps / fastest * 100) + "%" } })) : null];
      const wait = busy === "tuning" || busy === "testing", known = M.catalog && M.catalog.models.find((x) => x.id === m.model_id);
      const item = (text, off, onclick, title) => h("button", { class: "opt act", type: "button", disabled: off, title: off ? "Wait for the current work to finish." : title, onclick }, text);
      const more = h("button", { class: "icon-btn", type: "button", popovertarget: "more-" + m.model_id, "data-k": "more-" + m.model_id, "aria-label": "More for " + m.name, title: "More" }, LA.icon("more"));
      const menu = h("div", { popover: true, role: "dialog", id: "more-" + m.model_id, class: "pop small", "aria-label": "More for " + m.name },
        item(m.tuned ? "Optimise again" : "Optimise", !!busy, async () => { try { const r = await LA.api("/api/tune", { model_ids: [m.model_id] }); M.tuneId = r.job_id; answer(m.model_id); LA.kick(); } catch (e) { LA.toast(e.message, true); } }, "Test this model again on this computer"),
        m.tried ? item("What was tried", busy === "tuning", () => showTried(m), "The settings the last optimising tried, and why one was kept") : null,
        item("Test quality", !!busy, () => { M.quizAsk = M.quizAsk === m.model_id ? null : m.model_id; M.sizeAsk = null; M.quizPick[m.model_id] = new Set(((m.quiz_tests || {}).default) || ["reasoning"]); M.quizStrict[m.model_id] = false; M.opened = true; M.sig = ""; renderInstalled(); }, "Ask this model a few questions with known answers and count the right ones"),
        item("Change size", wait, () => { M.sizeAsk = M.sizeAsk === m.model_id ? null : m.model_id; M.sizeAt = ""; M.quizAsk = null; M.opened = true; M.sig = ""; renderInstalled(); }, "Download a larger or smaller version of this model in its place"),
        h("div", { class: "pop-end" }, item("Remove" + (info.bytes ? `, frees ${F.gb(info.bytes)}` : ""), wait, (e) => remove(m, e.currentTarget || e.target), "It can come back for 30 seconds")));
      LA.bindPop(menu, more);
      const actions = h("div", { class: "ic-actions" },
        h("button", { class: "btn small", type: "button", disabled: wait, title: wait ? "Wait for the current work to finish." : "Load this model and go to the chat", "aria-label": "Chat with " + m.name, onclick: () => LA.chat.use(m.model_id) }, "Chat"), more, menu);
      const row = h("li", { class: "own" }, LA.sign(m, 40),
        h("div", { class: "own-name" },
          h("div", { class: "ic-name" }, h("h3", { class: "mname", text: m.name }),
            st.running === m.model_id ? h("span", { class: "loaded", text: "Loaded" }) : null,
            m.uncensored ? h("span", { class: "badge unc", text: "Uncensored" }) : null,
            m.custom ? h("span", { class: "badge custom", text: "Custom" }) : null,
            m.tuned ? null : h("span", { class: "badge notopt", tabindex: "0", title: "Not optimised yet: this model runs with safe default settings. Open its menu and press Optimise to tune it for this computer.", text: "Not optimised" })),
          h("p", { class: "own-use", text: LA.roleWords(m) }),
          m.ram_note ? h("p", { class: "ram-note", text: m.ram_note }) : null,
          m.pictures ? h("p", { class: "own-eyes" }, ...eyes(m, busy)) : null,
          info.quant ? h("span", { class: "v-line", text: info.quant + (info.bytes ? " · " + F.gb(info.bytes) : "") }) : null,
          m.custom && m.repo ? h("p", { class: "repo-line", text: "huggingface.co/" + m.repo }) : null),
        h("dl", { class: "facts" }, fact("Speed", ...speed),
          m.ctx ? fact("Context", m.ctx.toLocaleString("en-US") + " tokens", h("span", { class: "sub", title: F.pagesText(m.ctx), text: `about ${F.pages(m.ctx)} pages` })) : fact("Context", "Not known"),
          fact("Quality", m.quality ? qualityNode(m.quality) : "Not tested yet")),
        actions);
      list.append(row);
      const sub = (node) => row.append(h("div", { class: "own-more" }, node));
      if (M.quizAsk === m.model_id) sub(quizChooser(m, busy));
      if (M.sizeAsk === m.model_id) sub(sizeChooser(m, known));
      if (M.triedAsk === m.model_id) sub(triedBox(m));
    });
    if (st.installed.length) el.append(h("div", { class: "mine" }, list));
    const untuned = st.installed.filter((m) => !m.tuned);
    const after = h("div", { class: "row-actions under-table" });
    if (untuned.length) after.append(h("button", { class: "btn small", type: "button", disabled: !!busy,
      onclick: async () => { try { const r = await LA.api("/api/tune", { model_ids: [] }); M.tuneId = r.job_id; LA.kick(); } catch (e) { LA.toast(e.message, true); } } }, `Optimise ${untuned.length} model${untuned.length > 1 ? "s" : ""} not yet optimised`));
    if (st.installed.some((m) => m.quality)) after.append(h("p", { class: "q-note", text: ROUGH }));
    if (after.childNodes.length) el.append(after);
    const again = had && el.querySelector(`[data-k="${had}"]`);
    if (again) again.focus({ preventScroll: true });
  }

  const haveSig = () => LA.state.installed.map((m) => m.model_id + ":" + m.variant_id).join("|") + "|" + LA.state.voice.installed + "|" + (LA.state.removed || []).map((m) => m.model_id).join("|");      // one that was forgotten comes back to the list with Undo
  async function get(sel) {
    const r = await LA.api("/api/install", sel);
    M.ids = M.ids.concat(r.job_ids || []);
    LA.toast(r.job_ids && r.job_ids.length ? "Download started. Progress is shown at the top of this page." : "This is already installed.");
    await LA.kick(); goTop();
    const row = [...root().querySelectorAll(".dl")].pop();
    if (row) row.focus({ preventScroll: true });                    // the button that was pressed is off now
  }
  async function loadCatalog(quiet) {
    const el = LA.$("mvAdd"); if (!el || M.loadingCat) return;
    const view = document.querySelector(".models-view"), top = view ? view.scrollTop : 0, title = () => h("div", { class: "sec-title", text: "Get more" });
    if (!quiet) LA.clear(el).append(title(), h("div", { class: "loading-box" }, h("span", { class: "spinner" }), "Checking which models fit this computer…"));
    M.loadingCat = true;
    try { M.catalog = await LA.api("/api/catalog"); }
    catch (e) {
      M.loadingCat = false;
      if (quiet) return;                                          // keep what is on screen; the next change tries again
      LA.clear(el).append(title(), h("div", { class: "error-box" }, h("p", { text: e.message }), h("button", { class: "btn", type: "button", onclick: () => loadCatalog() }, "Try again")));
      return;
    }
    M.loadingCat = false;
    M.catSig = haveSig();
    M.sig = "";
    const had = el.contains(document.activeElement) && document.activeElement.dataset.k;
    LA.clear(el).append(title(), h("p", { class: "caption", text: "Each model starts with the size that suits this computer best." }));
    M.cat = LA.Catalog.shop(el, M.catalog, { keep: M.keep, onGet: get, onForget: forget });
    if (had) { const again = el.querySelector(`[data-k="${had}"]`); if (again) again.focus(); }
    if (view) view.scrollTop = top;
  }

  LA.models.show = function () {
    if (!M.built) build();
    LA.needJobs = true;
    LA.kick();
    if (!M.catalog) loadCatalog();
  };
  LA.models.hide = function () { LA.needJobs = false; };
  LA.models.onState = function () {
    if (!M.built || !LA.state) return;
    watchDownloads(); renderDownloads(); renderProgress(); renderPrompts(); renderInstalled(); LA.models.renderComputer();
    if (M.cat) M.cat.update();
    if (M.size) {
      const job = downloads().find((j) => j.kind === "model" && ["running", "paused"].includes(j.state) && String(j.target).split("/")[0] === M.size.id) || null, look = job ? job.state : "";
      if (M.size.look !== look) { M.size.look = look; M.size.paint(job); }
    }
    if (M.catalog && M.catSig && haveSig() !== M.catSig && !LA.state.busy && !(M.cat && M.cat.asking())) loadCatalog(true);     // an open question is answered first
  };
})();
