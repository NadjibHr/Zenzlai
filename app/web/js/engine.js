/* The engine that runs the models: the card that proposes a newer version, and its part of Settings. */
(function () {
  "use strict";
  const LA = window.LA, $ = LA.$, h = LA.h, gb = (n) => LA.fmt.gb(n);
  const E = { tag: null, sig: "", waiting: false, heard: null, from: null };
  const named = (o) => o.tag + (o.date ? " of " + new Date(o.date).toLocaleDateString("en-GB", { day: "numeric", month: "long" }) : "");
  const number = (tag) => parseInt(String(tag).slice(1), 10) || 0;

  async function ask(what, body) {
    if (E.waiting) return;
    E.waiting = true; paint();
    try {
      const r = await LA.api("/api/engine/" + what, body || {});
      if (r && r.tag) LA.state.engine_update = r;
    } catch (e) { LA.toast(e.message, true); }
    E.waiting = false; paint();
    await LA.kick();
  }
  const btn = (text, more, go) => h("button", { class: "btn small" + more, type: "button", disabled: E.waiting, onclick: (e) => { e.stopPropagation(); go(); } }, text);      // Settings closes on every button that lets its click through

  function paintCard(e) {
    const card = $("engineCard"), o = e.offer;
    card.hidden = !o || !!e.job || (o.quiet && (!e.error || E.heard === e.error));
    LA.clear(card);
    if (card.hidden) return;
    const eyes = LA.state.installed.find((m) => m.pictures === "engine");
    card.append(h("p", null, h("b", { text: "A newer engine is available" }),
      e.error ? `The update to ${o.tag} did not work. ${e.error}` : `${named(o)}, ${gb(o.size_bytes)}. It is the program that runs your models.${eyes ? ` ${eyes.name} can read pictures with it.` : ""} You can go back at any time.`),
      h("div", { class: "env-actions" }, btn(e.error ? "Try again" : "Update", " primary", () => ask("update", { tag: o.tag })),
        btn("Not now", "", () => { E.heard = e.error; ask("not_now", { tag: o.tag }); })));
  }
  function paintBox(e) {
    const acts = $("engineActs"), o = e.offer;
    const day = e.at && new Date(e.at * 1000).toLocaleString("en-GB", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
    $("engineHint").textContent = `${e.tag} runs your models. ` + (e.job ? `A newer one is ${e.job === "paused" ? "paused on the Models page" : "being downloaded"}.`
      : o ? `${named(o)} is available, ${gb(o.size_bytes)}.` : e.failed ? "GitHub could not be reached, so it is not known whether there is a newer one." : day ? `Nothing newer was found on ${day}.` : "");
    LA.clear(acts);
    if (!e.job) acts.append(o ? btn("Update", "", () => ask("update", { tag: o.tag })) : btn(e.checking || E.waiting ? "Looking…" : "Look now", "", () => ask("look")));
    if (!e.job && e.back) acts.append(btn(`${number(e.back) < number(e.tag) ? "Go back" : "Change"} to ${e.back}`, "", () => ask("back")));
  }
  /* Painting takes the pressed button away, so the keyboard goes on from what came in its place. */
  function refocus() {
    if (E.waiting || !E.from) return;
    const box = $(E.from), at = document.activeElement;
    if (!at || at === document.body) ((!box.hidden && box.querySelector("button")) || $(E.from === "engineCard" ? "settingsBtn" : "engineSwitch")).focus();
    E.from = null;
  }
  function paint() {
    const e = LA.state && LA.state.engine_update;
    $("engineBox").hidden = !e || !e.tag;
    if (!e || !e.tag) { $("engineCard").hidden = true; return; }
    if (E.tag && e.tag !== E.tag) LA.toast(`The engine is now ${e.tag}. A model that is loaded changes to it with your next message.`);
    E.tag = e.tag;
    $("engineSwitch").checked = e.check;
    const sig = JSON.stringify([e, E.waiting, LA.state.installed.map((m) => m.pictures)]);
    if (sig === E.sig) return;
    E.sig = sig;
    E.from = ["engineCard", "engineActs"].find((id) => $(id).contains(document.activeElement)) || E.from;
    paintCard(e); paintBox(e); refocus();
  }
  $("engineSwitch").addEventListener("change", () => ask("check", { on: $("engineSwitch").checked }));
  LA.on(paint);
})();
