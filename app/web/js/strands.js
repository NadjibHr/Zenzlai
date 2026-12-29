/* The strands: lines that show what the model is doing, and the model's sign. Nothing runs while the lines are at rest. */
(function () {
  "use strict";
  const LA = (window.LA = window.LA || {}), STILL = matchMedia("(prefers-reduced-motion: reduce)");
  LA.HUE = { coder: 245, reason: 298, chat: 350, vision: 195 };       // what a model does best, by its first role
  LA.hue = (m) => LA.HUE[((m && m.roles) || [])[0]] || 298;
  LA.strandsOf = (m) => Math.max(1, Math.min(6, Math.round((m && m.intelligence) || 3)));

  // A height, L length of a wave, d shift from line to line, v speed, dash: broken lines that flow
  const MOVES = {
    sleep: { A: 0, L: 420, d: 0.3, v: 0, dash: 0 },
    rest: { A: 0.5, L: 520, d: 0.46, v: 0, dash: 0 },
    wake: { A: 0.5, L: 420, d: 0.5, v: 1.1, dash: 0 },
    listen: { A: 0.5, L: 90, d: 0.22, v: 9, dash: 0 },
    read: { A: 0.3, L: 150, d: 0.5, v: -7, dash: 0 },
    think: { A: 0.95, L: 260, d: 1.05, v: 2.2, dash: 0 },
    write: { A: 0.4, L: 210, d: 0.26, v: 5, dash: 1 },
    search: { A: 0.9, L: 330, d: 0.8, v: 1.8, dash: 0 },
  };

  LA.Strands = class {
    /* n lines of the hue h; wide: the large drawing of the empty page, which also bends towards the mouse */
    constructor(canvas, o) {
      Object.assign(this, { n: 3, h: 298, width: 1.5, gap: 3.2, spread: 22, wide: false }, o);
      this.canvas = canvas; this.pen = canvas.getContext("2d");
      this.state = "rest"; this.now = { ...MOVES.rest }; this.goal = MOVES.rest;
      this.time = 1.7; this.flow = 0; this.level = 1; this.at = null; this.over = false; this.pull = 0; this.on = false;
      new ResizeObserver(() => { this.draw(); this.run(); }).observe(canvas);      // also when a hidden page is shown again
      addEventListener("la-theme", () => { this.ink = null; this.draw(); });
    }
    set(state, o) {
      this.state = state; this.goal = MOVES[state]; Object.assign(this, o);
      if (STILL.matches) { this.now = { ...this.goal }; this.draw(); } else this.run();
    }
    pointer(at) { if (STILL.matches) return; if (at) this.at = at; this.over = !!at; this.run(); }
    run() {
      if (this.on || STILL.matches) return;
      this.on = true; this.last = performance.now(); requestAnimationFrame((t) => this.step(t));
    }
    step(t) {
      const dt = Math.min(0.05, Math.max(0, t - this.last) / 1000), p = this.now, want = this.over ? 1 : 0;
      this.last = t;
      if (STILL.matches) { this.on = false; this.now = { ...this.goal }; this.draw(); return; }      // switched on while the lines were moving
      let moving = Math.abs(this.goal.v) > 0.01 || Math.abs(p.v) > 0.02;
      for (const k in this.goal) {
        const gap = this.goal[k] - p[k];
        p[k] += gap * Math.min(1, dt * 5);
        if (Math.abs(gap) > 0.004 * (Math.abs(this.goal[k]) + 1)) moving = true;
      }
      this.pull += (want - this.pull) * Math.min(1, dt * 6);
      if (Math.abs(want - this.pull) > 0.01) moving = true;
      this.time += dt * p.v; this.flow += dt * 90; this.draw();
      if (moving && this.canvas.isConnected && this.canvas.offsetWidth) requestAnimationFrame((x) => this.step(x)); else this.on = false;
    }
    draw() {
      const c = this.canvas, g = this.pen, p = this.now, W = c.clientWidth, H = c.clientHeight;
      if (!W || !H) return;
      const r = devicePixelRatio || 1, w = Math.round(W * r), h = Math.round(H * r);
      if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
      if (!this.ink) { const css = getComputedStyle(c); this.ink = { l: css.getPropertyValue("--ml"), c: css.getPropertyValue("--mc"), grey: css.getPropertyValue("--edge") }; }
      const { l: L, c: C, grey } = this.ink, big = this.wide ? 2.6 : 1, k = 2 * Math.PI / p.L / big;
      const gap = this.wide ? Math.min(this.gap * big, H * 0.5 / this.n) : this.gap;
      const high = Math.max(2, (H - gap * (this.n - 1)) / 2 - this.width) * p.A * this.level;
      g.setTransform(r, 0, 0, r, 0, 0); g.clearRect(0, 0, W, H); g.lineWidth = this.width; g.lineCap = g.lineJoin = "round";
      for (let i = 0; i < this.n; i++) {
        const s = i - (this.n - 1) / 2;
        g.beginPath();
        for (let x = 0; x <= W + 3; x += 4) {
          const u = Math.min(1, x / W), env = this.wide ? 0.35 + 0.65 * Math.sin(Math.PI * u) ** 2 : Math.sin(Math.PI * u) ** 0.8;
          let y = H / 2 + s * gap + high * env * (0.66 * Math.sin(k * x + this.time + i * p.d) + 0.34 * Math.sin(k * 0.57 * x - this.time * 0.7 + i * p.d * 1.7 + 1.1));
          if (this.pull > 0.01 && this.at) y += (this.at.y - y) * 0.55 * Math.exp(-(((x - this.at.x) / 110) ** 2)) * this.pull * (1 - Math.abs(s) * 0.1);
          if (x) g.lineTo(x, y); else g.moveTo(x, y);
        }
        const hue = this.h + (this.n > 1 ? (i / (this.n - 1) - 0.5) * 2 * this.spread : 0);
        if (this.state === "sleep") g.strokeStyle = grey;
        else if (this.wide) {
          const mix = g.createLinearGradient(0, 0, W, 0);
          [[0, -45], [0.35, -12], [0.65, 14], [1, 52]].forEach(([at, turn]) => mix.addColorStop(at, `oklch(${L} ${C} ${hue + turn})`));
          g.strokeStyle = mix;
        } else g.strokeStyle = `oklch(${L} ${C} ${hue})`;
        if (p.dash > 0.5) { g.setLineDash([7, 6]); g.lineDashOffset = -this.flow - i * 4; } else g.setLineDash([]);
        g.stroke();
      }
    }
  };

  /* One wave as an SVG path. */
  LA.wave = function (from, to, y, height, length, shift) {
    let d = "";
    for (let x = from; x <= to; x++) d += (x > from ? "L" : "M") + x + " " + (y + height * Math.sin((x - from) / length * Math.PI * 2 + shift)).toFixed(2);
    return d;
  };
  /* A model's sign: as many lines as it is smart (1 to 6), dashed when that is not known, in the colour of what it does best.
     Without a model: the sign of Auto, one line in each colour. */
  LA.sign = function (m, size) {
    const n = m ? LA.strandsOf(m) : 4, gap = n > 4 ? 3.6 : n > 2 ? 4.6 : 6.4, hues = Object.values(LA.HUE);
    const lines = Array.from({ length: n }, (_, i) => {
      const hue = m ? LA.hue(m) + (n > 1 ? (i / (n - 1) - 0.5) * 36 : 0) : hues[i];
      const attrs = { d: LA.wave(5, 27, 16 + (i - (n - 1) / 2) * gap, 2.5, 22, i * 0.42), "stroke-width": n > 4 ? 1.7 : 2, style: `stroke:oklch(var(--ml) var(--mc) ${hue})` };
      if (m && !m.intelligence) attrs["stroke-dasharray"] = "2.6 3.4";
      return LA.svg("path", attrs);
    });
    return LA.svg("svg", { class: "sign" + (m ? "" : " auto"), style: `--h:${LA.hue(m)}`, width: size, height: size, viewBox: "0 0 32 32", "aria-hidden": "true" }, ...lines);
  };
})();
