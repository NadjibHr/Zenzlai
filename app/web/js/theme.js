/* Dark or light. Loaded in the head, before the styles, so that the first picture already has the right colours. */
(function () {
  "use strict";
  const KEY = "la.theme", CHOICES = ["system", "dark", "light"], dark = matchMedia("(prefers-color-scheme: dark)");
  let choice = "system";
  try { const v = localStorage.getItem(KEY); if (CHOICES.includes(v)) choice = v; } catch { /* private window: follow the system */ }
  function paint() {
    document.documentElement.dataset.theme = choice !== "system" ? choice : dark.matches ? "dark" : "light";
    dispatchEvent(new Event("la-theme"));                           // drawings read their colours only while drawing
  }
  window.LA = Object.assign(window.LA || {}, {
    theme: {
      get: () => choice,
      set(v) { choice = CHOICES.includes(v) ? v : "system"; try { localStorage.setItem(KEY, choice); } catch { /* kept for this page only */ } paint(); },
    },
  });
  dark.addEventListener("change", paint);
  paint();
})();
