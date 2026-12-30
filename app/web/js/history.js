/* Kept conversations in the side bar: the question whether to keep them, the list with search, delete with Undo, and the switch in Settings. */
(function () {
  "use strict";
  const LA = window.LA, $ = LA.$, h = LA.h;
  const T = { list: [], stamp: null, mode: null, sig: "", loading: false, saving: false, removing: false, ask: false, gone: [] };
  const choice = () => (LA.state && LA.state.conversations ? LA.state.conversations.keep : false);
  const account = () => ((LA.state.hardware || {}).os === "windows" ? "this Windows account" : "your account on this computer");
  const folder = () => { const root = LA.state.data_root || ""; return root + (root.includes("\\") ? "\\" : "/") + "conversations"; };
  const many = (n) => (n === 1 ? "1 conversation" : `${n} conversations`);

  /* ---------- writing: one save at a time and always the newest copy. The chat never waits for it ---------- */
  let line = Promise.resolve();
  function keep(conv, copy) {
    if (choice() !== true || conv.off || !copy.shown.some((x) => x.k === "me")) return;
    const waits = conv.next;
    conv.next = copy;
    if (!waits) line = line.then(() => write(conv));
  }
  async function write(conv) {
    const copy = conv.next;
    conv.next = null;
    try {
      const r = await LA.api("/api/conversations/save", { ...copy, id: conv.id, rev: conv.rev });
      Object.assign(conv, { id: r.id, rev: r.rev, trouble: "" });
      T.list = [{ id: r.id, title: r.title, updated: r.updated, model_id: copy.model_id }].concat(T.list.filter((c) => c.id !== r.id));
    } catch (e) {
      if (e.data && e.data.not_kept) LA.refresh();                  // switched off in another window: a choice, not a fault
      else { conv.trouble = e.message; conv.off = e.status === 413; }
    }
    paint();
  }

  /* ---------- the choice ---------- */
  async function choose(yes) {
    if (T.saving) return;
    T.saving = true; paint();
    try {
      const r = await LA.api("/api/conversations/keep", { keep: yes });
      LA.state.conversations = { ...LA.state.conversations, keep: r.keep };
      LA.toast(yes ? "Conversations are kept from now on." : "Nothing more is written. You can change this in Settings.");
      if (yes) { LA.chat.keep(); load(); }
    } catch (e) { LA.toast(e.message, true); }
    T.saving = false; paint();
  }
  function card() {
    const answer = (text, yes) => h("button", { class: "btn small", type: "button", onclick: async () => {
      await choose(yes);
      if (choice() === null) return;
      openBox(false); (document.body.dataset.view === "chat" ? $("input") : $("navModels")).focus();
    } }, text);
    return h("div", { class: "talk-ask", role: "group", "aria-labelledby": "talkAsk" },
      h("div", { class: "talk-say", tabindex: "0", role: "group", "aria-labelledby": "talkAsk" },
        h("h2", { id: "talkAsk", text: "Keep your conversations?" }),
        h("p", { text: "Zenzlai can keep them on this computer, so that you can open them again. It would write your questions, the answers, the thoughts of the model, pictures and the text of attached files." }),
        h("p", { text: `They would be in ${folder()}. Anyone who can use ${account()} can read them. Nothing leaves this computer.` }),
        h("p", { text: "Until you choose, nothing is kept. You can change it at any time in Settings." })),
      h("div", { class: "env-actions" }, answer("Keep them", true), answer("Don't keep", false)));
  }

  /* ---------- the list ---------- */
  const find = h("input", { type: "search", id: "talkFind", "aria-label": "Search conversations", placeholder: "Search conversations", autocomplete: "off", spellcheck: "false", oninput: paintList });
  const rows = h("div", { class: "talk-rows" }), note = h("p", { class: "talk-note", role: "status" });
  function group(sec) {
    const start = new Date(); start.setHours(0, 0, 0, 0);
    const days = (start - sec * 1000) / 86400000;
    return days <= 0 ? "Today" : days <= 1 ? "Yesterday" : days <= 7 ? "Last week" : "Older";
  }
  function paintList() {
    const q = find.value.trim().toLowerCase(), hits = T.list.filter((c) => c.title.toLowerCase().includes(q)), open = LA.chat.conv().id;
    const sig = JSON.stringify([q, open, new Date().toDateString(), hits, LA.state.installed.map((m) => m.model_id)]);
    if (sig === T.sig) return;
    T.sig = sig;
    const had = rows.contains(document.activeElement) ? document.activeElement.dataset.k : null, top = rows.scrollTop;
    LA.clear(rows);
    let name = "", ul = null;
    hits.forEach((c) => {
      const g = group(c.updated);
      if (g !== name) { name = g; ul = h("ul", { "aria-label": g }); rows.append(h("h2", { text: g }), ul); }
      ul.append(h("li", { class: "talk" },
        h("button", { class: "talk-open", type: "button", "data-k": "open-" + c.id, title: c.title, "aria-current": c.id === open ? "true" : null, onclick: () => { openBox(false); LA.chat.open(c.id); } }, LA.sign(LA.model(c.model_id), 20), h("span", { text: c.title })),
        h("button", { class: "icon-btn", type: "button", "data-k": "del-" + c.id, "aria-label": `Delete the conversation “${c.title}”`, title: "Delete", onclick: () => remove(c) }, LA.icon("x"))));
    });
    rows.scrollTop = top;
    find.parentElement.hidden = !T.list.length;
    note.textContent = !T.list.length ? "No conversations yet. The next one is kept here." : hits.length ? "" : "No conversation matches.";
    if (had) ([...rows.querySelectorAll("button")].find((b) => b.dataset.k === had) || (T.list.length ? find : $("newBtn"))).focus();
  }
  async function load() {
    if (T.loading) return;
    T.loading = true;
    const stamp = LA.state.conversations ? LA.state.conversations.stamp : null;
    try { T.list = (await LA.api("/api/conversations")).conversations || []; T.stamp = stamp; } catch { T.stamp = null; }
    T.loading = false; paint();
  }
  function paint() {
    if (!LA.state) return;
    const k = choice(), mode = k === null ? (LA.state.data_root ? "ask" : "") : k ? "list" : "", box = $("talks"), look = mode + folder();
    if (look !== T.mode) {                                          // the question names the folder, and the first setup chooses it
      T.mode = look; T.sig = "";
      LA.clear(box).append(...(mode === "ask" ? [card()] : mode ? [h("div", { class: "find" }, LA.icon("find"), find), rows, note] : []));
      box.hidden = $("talksBtn").hidden = !mode;
      if (!mode) openBox(false);
    }
    if (mode === "list") paintList();
    if (mode === "ask") box.querySelectorAll("button").forEach((b) => b.setAttribute("aria-disabled", String(T.saving)));      // not disabled: that would lose the keyboard
    const c = LA.chat.conv(), say = c.trouble && k ? "This conversation is not being saved: " + c.trouble : "";
    if ($("keepSay").textContent !== say) $("keepSay").textContent = say;
    paintSettings();
  }

  /* a small window has no side bar: there the list opens under the strip at the top */
  function openBox(open) { $("talks").classList.toggle("open", open); $("talksBtn").setAttribute("aria-expanded", String(open)); }
  $("talksBtn").addEventListener("click", () => openBox(!$("talks").classList.contains("open")));
  $("talks").addEventListener("keydown", (e) => { if (e.key === "Escape" && $("talks").classList.contains("open")) { openBox(false); $("talksBtn").focus(); } });

  /* ---------- delete, and Undo for 30 seconds: the page holds the conversation meanwhile ---------- */
  const answering = () => { if (!LA.chat.busy()) return false; LA.toast("Stop the answer first, then delete.", true); return true; };
  async function remove(c) {
    if (T.removing || (LA.chat.conv().id === c.id && answering())) return;
    T.removing = true;
    try {
      await line;                                                   // a save under way would bring it back
      const whole = await LA.api("/api/conversations/" + c.id);
      if (LA.chat.conv().id === c.id && answering()) return;
      await LA.api("/api/conversations/delete", { id: c.id });
      T.list = T.list.filter((x) => x.id !== c.id);
      if (LA.chat.conv().id === c.id) LA.chat.fresh();
      const one = { whole, id: c.id, title: c.title };
      T.gone.push(one); setTimeout(() => drop(one), 30000);
      paint(); paintGone(c.id);
    } catch (e) { LA.toast(e.message, true); load(); } finally { T.removing = false; }
  }
  function drop(one) { T.gone = T.gone.filter((x) => x !== one); paintGone(); }
  async function undo(one) {
    if (one.busy) return;
    one.busy = true;
    try {
      const r = await LA.api("/api/conversations/save", { ...one.whole, id: "", rev: 0 });
      T.gone = T.gone.filter((x) => x !== one);
      T.list = T.list.concat({ id: r.id, title: r.title, updated: r.updated, model_id: one.whole.model_id }).sort((a, b) => b.updated - a.updated);
      LA.toast(`“${one.title}” is back.`);
      paint(); paintGone();
    } catch (e) { one.busy = false; LA.toast(e.message, true); }
  }
  function paintGone(focus) {
    const box = $("talkUndo"), had = box.contains(document.activeElement);
    LA.clear(box).append(...T.gone.map((x) => h("div", { class: "notice" }, h("div", { text: `“${x.title}” was deleted.` }),
      h("button", { class: "btn small", type: "button", "data-k": x.id, "aria-label": `Undo, bring back “${x.title}”`, onclick: () => undo(x) }, "Undo"))));
    box.hidden = !T.gone.length;
    const next = focus && [...box.querySelectorAll("button")].find((b) => b.dataset.k === focus);
    if (next) next.focus(); else if (had) (box.querySelector("button") || $("newBtn")).focus();
  }

  /* ---------- Settings ---------- */
  $("keepSwitch").addEventListener("change", () => choose($("keepSwitch").checked));
  $("popSettings").addEventListener("toggle", (e) => { T.ask = false; if (e.newState === "open") load(); else paintSettings(); });
  function paintSettings() {
    const k = choice(), n = T.list.length, box = $("keepAll");
    $("keepSwitch").checked = k === true; $("keepSwitch").disabled = T.saving;
    const say = k ? `Your questions, answers and pictures are kept in ${folder()}. Anyone who can use ${account()} can read them.` : "Off. Nothing of a conversation is written to this computer.";
    if ($("keepHint").textContent !== say) $("keepHint").textContent = say;
    const sig = n + ":" + T.ask + ":" + k;
    if (sig === T.all) return;
    T.all = sig;
    const had = box.contains(document.activeElement);
    box.hidden = !n;
    LA.clear(box);
    if (!n) { if (had) $("keepSwitch").focus(); return; }
    // these buttons stay inside the pop-up, and the pop-up closes on every button that lets its click through
    const btn = (text, more, go) => h("button", { class: "btn small" + more, type: "button", onclick: (e) => { e.stopPropagation(); go(); } }, text);
    if (T.ask) box.append(h("div", { class: "confirm", role: "alertdialog", "aria-label": "Confirm deleting all conversations", "aria-describedby": "keepAllText" },
      h("span", { id: "keepAllText", text: `Delete ${n === 1 ? "the kept conversation" : `all ${n} conversations`}? This cannot be undone.` }),
      h("div", { class: "env-actions" }, btn("Delete", " danger", removeAll), btn("Cancel", "", () => { T.ask = false; paintSettings(); }))));
    else box.append(h("p", { text: `${many(n)} ${n === 1 ? "is" : "are"} kept on this computer.${k ? "" : " Switching off does not delete them."}` }), btn("Delete all conversations", " danger", () => { T.ask = true; paintSettings(); }));
    if (had) box.querySelector("button").focus();
  }
  async function removeAll() {
    if (T.removing || answering()) return;
    T.removing = true;
    try {
      await line;
      if (answering()) return;
      const n = (await LA.api("/api/conversations/delete_all", {})).deleted;
      T.gone = []; paintGone();
      if (LA.chat.conv().id) LA.chat.fresh();
      LA.toast(`${many(n)} deleted.`);
    } catch (e) { LA.toast(e.message, true); } finally { T.removing = false; T.ask = false; await load(); }
  }

  LA.talks = { keep, paint, settled: () => line, reload: load };
  LA.on(() => {
    if (!LA.state || !LA.chat) return;
    paint();
    if (choice() === true && !LA.offline && LA.state.conversations.stamp !== T.stamp) load();
  });
})();
