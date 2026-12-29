/* Start-up and routing: setup wizard while the app is not set up, otherwise chat or the Models page. */
(function () {
  "use strict";
  const LA = window.LA, $ = LA.$;
  let view = null;

  function pick() {
    const st = LA.state;
    const flagged = LA.store.get("la.wizard") === "1";
    if (st.phase === "setup") return "wizard";
    // a set-up tool on a fresh tab goes to the chat; the wizard only continues in the tab where it was started
    if (flagged && LA.store.get("la.wz.active", true) === "1") return "wizard";
    if (flagged) LA.store.del("la.wizard");
    return location.hash === "#/models" ? "models" : "chat";
  }
  function setView(next) {
    if (next === view) return;
    if (view === "wizard") LA.wizard.leave();
    if (view === "models") LA.models.hide();
    view = next;
    document.body.dataset.view = next;
    $("wizard").hidden = next !== "wizard";
    $("shell").hidden = next === "wizard";
    $("chatView").hidden = next !== "chat";
    $("modelsView").hidden = next !== "models";
    $("navChat").setAttribute("aria-current", next === "chat" ? "page" : "false");
    $("navModels").setAttribute("aria-current", next === "models" ? "page" : "false");
    if (next === "wizard") LA.wizard.enter();
    else if (next === "chat") LA.chat.show();
    else LA.models.show();
    document.title = next === "wizard" ? "Zenzlai · Setup" : next === "models" ? "Zenzlai · Models" : "Zenzlai";
  }
  LA.route = function () { if (LA.state) setView(pick()); };

  LA.on(() => {
    if (!LA.state) return;
    LA.route();
    if (view === "wizard") LA.wizard.tick();
    else if (view === "chat") LA.chat.onState();
    else if (view === "models") { LA.models.onState(); LA.chat.paintVoice(); LA.paintRail(); }
  });
  window.addEventListener("hashchange", LA.route);

  document.querySelectorAll('#themeGroup input[name="theme"]').forEach((r) => {
    r.checked = r.value === LA.theme.get();
    r.addEventListener("change", () => LA.theme.set(r.value));
  });

  LA.start().then(() => {
    if (!LA.state) {
      document.body.dataset.view = "chat";
      $("wizard").hidden = true; $("shell").hidden = true;
      LA.toast("The local server is not running. Start Zenzlai again, then reload this page.", true);
    }
  });
})();
