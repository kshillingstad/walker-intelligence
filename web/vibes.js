// The animation layer: one full-screen canvas behind the page. It never reads or sends anything; app.js tells it what
// the assistant is doing. Light is added ("lighter") over a dark base so text stays readable on top of it.
//
//   start(canvas, orbAnchor)  begin; plays the arrival sweep once
//   setWorking(bool)          the perimeter light breathes while true
//   setVoice(tone)            "off" | "listening" | "thinking" | "error": the filament orb
//   setLevel(0..1)            the microphone level the orb follows
//   dissolve(rects)           dust and vapour rising from these client rectangles

const TAU = Math.PI * 2;
const ARRIVAL = 1.15;                 // seconds the opening sweep takes
const DISSOLVE = 0.9;                 // seconds a closing conversation takes to blow away
const IDLE_FPS = 20;                  // nothing urgent moves: the slow drift does not need 60 frames a second
const MAX_DUST = 1200;

const smooth = (x) => { x = Math.min(1, Math.max(0, x)); return x * x * (3 - 2 * x); };
const progress = (age, from, to) => smooth((age - from) / (to - from));
const clamp01 = (x) => Math.min(1, Math.max(0, Number.isFinite(x) ? x : 0));

// A fixed seed: the backdrop's dust is the same on every resize, so nothing seems to jump.
function random(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const reduced = matchMedia("(prefers-reduced-motion: reduce)");
let canvas = null, ctx = null, anchor = null, backdrop = null;
let width = 0, height = 0, ratio = 1, raf = 0, lastTime = 0, lastDraw = 0, rebuild = 0;
let colors = null, orbBox = null;
const state = {
  working: false, work: 0, phase: 0,
  tone: "off", form: 0, target: 0, level: 0, shown: 0,
  arrival: null, dust: [], puffs: [],
};

// ---- colors: WI's palette from the CSS variables, so a user theme reaches the canvas too

function hex(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const m = /^#([0-9a-f]{6})$/i.exec(value) || /^#([0-9a-f]{6})$/i.exec(fallback);
  const n = parseInt(m[1], 16);
  return [n >> 16, (n >> 8) & 255, n & 255];
}

function palette() {
  return {
    base: hex("--wi-base00", "#2e3440"), deep: hex("--wi-base01", "#3b4252"),
    aqua: hex("--wi-base0C", "#88c0d0"), blue: hex("--wi-base0D", "#5e81ac"), iris: hex("--wi-base0E", "#b48ead"),
    mint: hex("--wi-base07", "#8fbcbb"), ink: hex("--wi-base06", "#eceff4"),
    red: hex("--wi-base08", "#bf616a"), orange: hex("--wi-base09", "#d08770"),
  };
}

const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, Math.min(1, a)).toFixed(4)})`;
const mix = (a, b, f) => [0, 1, 2].map((i) => Math.round(a[i] + (b[i] - a[i]) * f));

function haze(c, x, y, rx, ry, color, power) {
  if (power <= 0.001 || rx <= 0 || ry <= 0) return;
  c.save();
  c.translate(x, y);
  c.scale(rx, ry);
  const g = c.createRadialGradient(0, 0, 0, 0, 0, 1);
  g.addColorStop(0, rgba(color, power));
  g.addColorStop(0.2, rgba(color, power * 0.8));
  g.addColorStop(0.45, rgba(color, power * 0.38));
  g.addColorStop(0.72, rgba(color, power * 0.11));
  g.addColorStop(1, rgba(color, 0));
  c.fillStyle = g;
  c.fillRect(-1, -1, 2, 2);
  c.restore();
}

// ---- edge space: each side is drawn in a 160 x 1000 strip, the right one turned around so the two balance diagonally

function edge(c, right) {
  if (right) {
    c.translate(width, height);
    c.scale(-1, -1);
  }
  const across = Math.min(width / 1760, height / 980);
  c.scale(across, height / 1000);
  return across;
}

// One current of light down the edge: a slow wave whose spread opens into two fans with narrow waists between them.
function current(c, u, phase) {
  for (let i = 0; i <= 48; i++) {
    const y = -40 + i * 22.5;
    const v = y / 1000;
    const fan = 0.22 + 0.78 * Math.pow(0.5 - 0.5 * Math.cos(TAU * v * 1.6 + 0.9 + 0.25 * Math.sin(phase * 0.6)), 1.4);
    const drift = 36 + 20 * Math.sin(v * 5.1 + phase) + 13 * Math.sin(v * 12.7 - phase * 0.72) + 18 * v;
    const x = drift + u * 44 * fan + 5 * Math.sin(v * 21 + phase * 1.3 + u * 2.1);
    if (i) c.lineTo(x, y); else c.moveTo(x, y);
  }
}

function paintBackdrop() {
  const image = document.createElement("canvas");
  image.width = Math.max(1, Math.round(width));
  image.height = Math.max(1, Math.round(height));
  const c = image.getContext("2d");
  haze(c, width * 0.5, height * 0.45, width * 0.6, height * 0.75, colors.blue, 0.05);
  for (const right of [false, true]) {
    c.save();
    edge(c, right);
    const tint = right ? colors.iris : colors.aqua;
    haze(c, -60, 290, 460, 520, colors.blue, 0.1);
    haze(c, -30, 705, 400, 395, tint, 0.13);
    haze(c, 60, 690, 220, 270, colors.blue, 0.08);
    haze(c, 20, 145, 140, 215, tint, 0.07);
    haze(c, 190, 1100, 680, 320, colors.blue, 0.1);
    c.restore();
  }
  // Sparse dust catches the light along the edges, thinning towards the text.
  const next = random(142);
  const band = Math.min(width / 1760, height / 980) * 400;
  for (const right of [false, true]) {
    for (let i = 0; i < 180; i++) {
      const x = band * next() ** 2, y = height * next();
      const glow = next() ** 3 * (1 - x / band);
      c.fillStyle = rgba(right ? mix(colors.iris, colors.ink, 0.5) : mix(colors.aqua, colors.ink, 0.4), 0.08 + 0.45 * glow);
      c.beginPath();
      c.arc(right ? width - x : x, y, 0.4 + 1.1 * glow, 0, TAU);
      c.fill();
    }
  }
  return image;
}

// ---- the perimeter light

function perimeter(t) {
  // Idle it is a faint, slow drift; working it brightens and breathes about every three seconds.
  const breath = 0.5 + 0.5 * Math.sin(t * TAU / 3.1);
  const strength = (0.36 + 0.08 * state.form) * (1 - state.work) + (0.5 + 0.34 * breath) * state.work + 0.1 * state.shown * state.form;
  for (const right of [false, true]) {
    ctx.save();
    const across = edge(ctx, right);
    const tint = right ? colors.iris : colors.aqua;
    const phase = state.phase + (right ? 2.35 : 0);
    ctx.beginPath();
    ctx.rect(-10, -50, 170, 1100);
    ctx.clip();
    const spectrum = ctx.createLinearGradient(0, 0, 0, 1000);
    for (const [at, color, alpha] of [[0, colors.blue, 0], [0.16, tint, 0.32], [0.33, colors.blue, 0.2], [0.45, colors.blue, 0.42],
      [0.6, tint, 0.95], [0.75, colors.blue, 0.7], [0.9, tint, 0.36], [1, colors.blue, 0]]) {
      const shimmer = 0.9 + 0.1 * Math.cos(t * 0.94 - 9 * at);
      spectrum.addColorStop(at, rgba(color, strength * alpha * shimmer));
    }
    ctx.strokeStyle = spectrum;
    ctx.lineJoin = ctx.lineCap = "round";
    // Many fine threads, a few stronger ones, one bright lead; lines are set in screen pixels.
    for (const [count, line, power] of [[11, 0.8, 0.22], [3, 1, 0.36], [1, 1.3, 0.55]]) {
      ctx.globalAlpha = power;
      ctx.lineWidth = line / across;
      ctx.beginPath();
      for (let i = 0; i < count; i++) current(ctx, count === 1 ? -0.6 : (i * 2) / (count - 1) - 1, phase);
      ctx.stroke();
    }
    ctx.restore();
  }
  ctx.globalAlpha = 1;
}

// ---- the arrival sweep: two fronts meet on the page's axis and leave a short afterglow

function sweep(age) {
  const p = age / ARRIVAL;
  if (p >= 1) return;
  const cx = width / 2, cy = height * 0.45;
  const energy = 1 - progress(p, 0.35, 0.85);
  const pulse = progress(p, 0.18, 0.4) * (1 - progress(p, 0.4, 1));
  for (const [side, span, tint] of [[-1, cx, colors.aqua], [1, width - cx, colors.iris]]) {
    ctx.save();
    ctx.translate(cx, cy);
    ctx.scale(side, 1);
    const x = span * (1 - progress(p, 0, 0.42));
    haze(ctx, x, 0, 210, 52, tint, 0.24 * energy);
    haze(ctx, x, 0, 110, 6, tint, 0.5 * energy);
    const trail = ctx.createLinearGradient(x, 0, x + span * 0.95, 0);
    trail.addColorStop(0, rgba(mix(tint, colors.ink, 0.6), 0.8 * energy));
    trail.addColorStop(0.1, rgba(tint, 0.6 * energy));
    trail.addColorStop(0.5, rgba(tint, 0.18 * energy));
    trail.addColorStop(1, rgba(tint, 0));
    ctx.strokeStyle = trail;
    for (let i = -7; i <= 7; i++) {
      const u = i / 7, open = 1 - pulse;
      ctx.lineWidth = i === 0 ? 1.5 : 0.4 + 0.45 * Math.cos(i * 1.7) ** 2;
      ctx.beginPath();
      ctx.moveTo(x + (1 - Math.cos(7.4 * i)) * 40 * open, u * (1 + 6 * open));
      ctx.bezierCurveTo(x + span * 0.26, u * 4, x + span * 0.6, u * 100 + 30, x + span, u * 190 - 50);
      ctx.stroke();
    }
    ctx.restore();
  }
  haze(ctx, cx, cy, 380, 80, colors.blue, 0.36 * pulse);
  haze(ctx, cx, cy, 250, 7, mix(colors.aqua, colors.ink, 0.5), 0.5 * pulse);
}

// ---- the filament orb: a bundle of light threads twisted around a figure of eight, opening with the voice

const SAMPLES = 72, THREADS = 28;
const motes = Array.from({ length: 90 }, (_, i) => [i * 2.39996, ((i * 19) % 89) / 89, ((i * 37) % 89) / 89]);

function toneColors() {
  const { aqua, blue, iris, mint, red, orange } = colors;
  if (state.tone === "thinking") return [blue, iris, mix(iris, colors.ink, 0.2)];
  if (state.tone === "error") return [orange, red, mix(red, iris, 0.4)];
  return [aqua, mix(blue, mint, 0.3), iris];
}

function orb(t) {
  if (!orbBox || orbBox.width < 40 || orbBox.height < 40) return;
  const form = smooth(state.form), amount = state.shown, phase = 1.1 * t;
  const [left, middle, right] = toneColors();
  ctx.save();
  ctx.translate(orbBox.x + orbBox.width / 2, orbBox.y + orbBox.height / 2);
  const zoom = Math.min(orbBox.width / 560, orbBox.height / 300) * (1 + 0.008 * Math.sin(t * 1.5) + 0.05 * amount);
  ctx.scale(zoom, zoom);
  const glow = (0.11 + 0.08 * amount) * form;
  haze(ctx, -125, 0, 135, 135, left, glow);
  haze(ctx, 122, 0, 136, 136, right, glow);
  haze(ctx, 0, 0, 120, 120, middle, glow * 0.9);

  for (const [a, d, size] of motes) {
    const turn = a + 0.045 * phase * (1 + size * 0.5);
    let x = (205 + d * 55) * Math.sin(turn);
    let y = (86 + d * 36) * Math.sin(turn * 2 + d * 0.6) + 10 * Math.sin(a * 4 + phase * 0.5);
    x *= 1 + 0.3 * (1 - form) ** 2;
    y *= 1 - (1 - form) ** 2;
    const twinkle = 0.55 + 0.45 * Math.sin(a * 5.6 + phase * 1.4);
    ctx.fillStyle = rgba(x < 0 ? left : right, (0.12 + size * 0.6) * twinkle * form);
    ctx.beginPath();
    ctx.arc(x, y, 0.4 + 0.8 * size ** 4, 0, TAU);
    ctx.fill();
  }

  // The spine, its tangent frame and the tube's radius at each sample; the cross-sections turn as the clock runs.
  const spine = [];
  const open = 1 - form, last = SAMPLES * 2;
  for (let k = 0; k <= last; k++) {
    const a = (k / last) * TAU;
    const s = Math.sin(a), c = Math.cos(a), den = 1 + s * s;
    const spread = 1 + 1.6 * open * open * (0.6 + 0.4 * Math.abs(c));
    const x = ((205 * c) / den + 4 * Math.sin(3 * a + 0.67 * phase)) * spread * (0.6 + 0.4 * form);
    const y = ((277 * s * c) / den + 7 * Math.sin(2 * a + 0.41 * phase) + 5 * Math.cos(3 * a - 0.34 * phase)) * form;
    const r = (28 + 5 * Math.sin(4 * a - 0.57 * phase) + 3 * Math.sin(3 * a + 0.67 * phase) + amount * (7 + 5 * Math.sin(9 * a - 6 * t)))
      * (0.15 + 0.85 * form);
    spine.push([x, y, 0, 0, 0, 0, r, 2 * a - 0.63 * phase + 0.3 * Math.cos(3 * a + 0.33 * phase)]);
  }
  // The tangent from the neighbours (the curve is closed), and the normal across it.
  for (let k = 0; k <= last; k++) {
    const before = spine[k === 0 ? last - 1 : k - 1], after = spine[k === last ? 1 : k + 1];
    const dx = after[0] - before[0], dy = after[1] - before[1], norm = Math.hypot(dx, dy) || 1;
    spine[k][2] = -dy / norm; spine[k][3] = dx / norm; spine[k][4] = dx / norm; spine[k][5] = dy / norm;
  }
  const point = (p, angle) => {
    const turn = angle + p[7], across = Math.cos(turn), depth = Math.sin(turn);
    return [p[0] + p[2] * p[6] * across + p[4] * p[6] * 0.3 * depth, p[1] + p[3] * p[6] * across + p[5] * p[6] * 0.3 * depth];
  };
  const spectrum = ctx.createLinearGradient(-215, 0, 215, 0);
  for (const [at, tint] of [[0, left], [0.14, left], [0.3, middle], [0.46, left], [0.6, middle], [0.82, right], [1, right]]) {
    spectrum.addColorStop(at, rgba(tint, (0.6 + 0.4 * (0.5 + 0.5 * Math.cos(2 * TAU * at - phase * 0.23))) * Math.min(1, 4 * form)));
  }
  ctx.strokeStyle = spectrum;
  ctx.lineJoin = ctx.lineCap = "round";
  for (let n = 0; n < THREADS; n++) {
    const angle = (n * TAU) / THREADS;
    const lead = n % 7 === 0;
    ctx.globalAlpha = lead ? 0.9 : 0.2 + 0.6 * ((1 + Math.cos(3 * angle - 0.8)) * 0.5) ** 4;
    ctx.lineWidth = lead ? 1.15 : 0.8;
    ctx.beginPath();
    spine.forEach((p, i) => { const [x, y] = point(p, angle); if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  // Bright runners follow the same curves, so the light travels along the threads instead of sliding over them.
  for (let seed = 0; seed < 3; seed++) {
    const head = (((phase * (0.36 + 0.055 * seed) + seed * 2.4) % TAU) / TAU) * SAMPLES * 2;
    const angle = seed * 2.2;
    let pen = null, tip = null;
    for (let i = 12; i >= 0; i--) {
      const j = head - 0.6 * i;
      if (j < 0) continue;
      const a = Math.floor(j), f = j - a, b = Math.min(a + 1, SAMPLES * 2);
      const p = spine[a].map((v, k) => v + (spine[b][k] - v) * f);
      const at = point(p, angle), spark = (1 - i / 12) ** 2 * form;
      if (pen) {
        ctx.strokeStyle = rgba(mix(middle, colors.ink, 0.5), spark * 0.9);
        ctx.lineWidth = 0.8 + 0.6 * spark;
        ctx.beginPath();
        ctx.moveTo(pen[0], pen[1]);
        ctx.lineTo(at[0], at[1]);
        ctx.stroke();
      }
      pen = tip = at;
    }
    if (tip) {
      haze(ctx, tip[0], tip[1], 14, 14, tip[0] < 0 ? left : right, 0.4 * form);
      ctx.fillStyle = rgba(colors.ink, 0.9 * form);
      ctx.beginPath();
      ctx.arc(tip[0], tip[1], 1.35, 0, TAU);
      ctx.fill();
    }
  }
  ctx.restore();
}

// ---- the dissolve: what was on screen rises as fine dust and a little vapour

function scatter(rects) {
  const next = random((performance.now() * 1000) | 0);
  const gauss = () => (next() + next() + next() - 1.5) * 1.2;
  const area = rects.reduce((sum, r) => sum + r.width * r.height, 0) || 1;
  const budget = Math.min(MAX_DUST - state.dust.length, Math.round(area / 700));
  for (const r of rects) {
    const count = Math.round((budget * r.width * r.height) / area);
    for (let i = 0; i < count; i++) {
      const x = r.left + next() * r.width, y = r.top + next() * r.height;
      const swirl = Math.sin((x / width) * 27 + (y / height) * 10);
      state.dust.push({
        x, y, phase: next(), light: 0.4 + 0.6 * next(),
        vx: ((x - width / 2) / width) * 220 + 40 * swirl + gauss() * 30,
        vy: -60 + 50 * Math.cos((y / height) * 22 - (x / width) * 17) + gauss() * 35,
      });
    }
    for (let i = 0; i < 4 && state.puffs.length < 40; i++) {
      state.puffs.push({ x: r.left + next() * r.width, y: r.top + next() * r.height, size: 60 + next() * Math.min(220, r.width / 2) });
    }
  }
}

function dust(age) {
  const p = age / DISSOLVE;
  const veil = progress(p, 0, 0.28) * (1 - progress(p, 0.34, 1));
  for (const puff of state.puffs) {
    const f = puff.x / Math.max(1, width);
    haze(ctx, puff.x, puff.y - 40 * p, puff.size * (1 + 0.4 * p), puff.size * 0.6 * (1 + 0.3 * p),
      f < 0.5 ? mix(colors.aqua, colors.blue, f * 2) : mix(colors.blue, colors.iris, f * 2 - 1), 0.12 * veil);
  }
  const scale = Math.max(0.6, Math.min(width / 1920, height / 1080) * 1.2);
  for (const d of state.dust) {
    const drift = progress(p, d.phase * 0.19, 1.05);
    const strength = progress(p, 0.02, 0.29) * (1 - progress(p, 0.29 + d.phase * 0.29, 1));
    if (strength <= 0) continue;
    const f = d.x / Math.max(1, width);
    ctx.fillStyle = rgba(mix(colors.aqua, colors.iris, f), strength * (0.35 + 0.6 * d.light));
    ctx.beginPath();
    ctx.arc(d.x + d.vx * drift * DISSOLVE + 12 * drift * Math.sin(d.y * 0.03 + d.phase + 6 * p),
      d.y + d.vy * drift * DISSOLVE - 90 * drift * drift, (0.55 + d.phase * 1.2) * scale, 0, TAU);
    ctx.fill();
  }
}

// ---- frames

function measure() {
  if (!canvas) return;
  ratio = Math.min(window.devicePixelRatio || 1, 2);          // beyond 2x the light looks the same and costs four times more
  width = window.innerWidth;
  height = window.innerHeight;
  canvas.width = Math.max(1, Math.round(width * ratio));
  canvas.height = Math.max(1, Math.round(height * ratio));
  place();
  clearTimeout(rebuild);
  rebuild = setTimeout(() => { backdrop = paintBackdrop(); wake(); }, backdrop ? 120 : 0);
  wake();
}

function place() {
  const r = anchor && anchor.getBoundingClientRect();
  orbBox = r && r.width > 0 ? { x: r.left, y: r.top, width: r.width, height: r.height } : null;
}

function draw(t) {
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.globalCompositeOperation = "source-over";
  ctx.clearRect(0, 0, width, height);
  const age = state.arrival === null ? ARRIVAL : t - state.arrival;
  if (backdrop) {
    ctx.globalAlpha = age < 0.25 ? 0.25 + 0.75 * progress(age, 0, 0.25) : 1;
    ctx.drawImage(backdrop, 0, 0, width, height);
    ctx.globalAlpha = 1;
  }
  ctx.globalCompositeOperation = "lighter";
  perimeter(t);
  if (age < ARRIVAL) sweep(age);
  else state.arrival = null;
  if (state.form > 0.004) orb(t);
  if (state.dissolving !== undefined) {
    const spent = t - state.dissolving;
    if (spent < DISSOLVE) dust(spent);
    else { state.dust = []; state.puffs = []; delete state.dissolving; }
  }
  ctx.globalCompositeOperation = "source-over";
}

function busy() {
  return state.arrival !== null || state.dissolving !== undefined || state.work > 0.005 || state.form > 0.004
    || Math.abs(state.target - state.form) > 0.004 || Math.abs((state.working ? 1 : 0) - state.work) > 0.005;
}

function frame(now) {
  raf = 0;
  if (!ctx || document.hidden) return;
  const t = now / 1000;
  const dt = Math.min(0.1, lastTime ? t - lastTime : 0);
  if (reduced.matches) {
    // No motion: settle every value at once and draw a single still frame.
    state.work = state.working ? 1 : 0;
    state.form = state.target;
    state.shown = state.level;
    state.arrival = null;
    state.dust = []; state.puffs = []; delete state.dissolving;
    lastTime = t;
    draw(0);
    return;
  }
  if (!busy() && now - lastDraw < 1000 / IDLE_FPS) {
    raf = requestAnimationFrame(frame);
    return;
  }
  lastTime = t;
  lastDraw = now;
  state.work += ((state.working ? 1 : 0) - state.work) * Math.min(1, dt * 2.5);
  state.form += (state.target - state.form) * Math.min(1, dt * (state.target > state.form ? 3.2 : 4.5));
  state.shown += (state.level - state.shown) * Math.min(1, dt * 12);
  state.phase += dt * (0.3 + 0.35 * state.work);
  if (state.arrival !== null && state.arrival < 0) state.arrival = t;
  if (state.dissolving !== undefined && state.dissolving < 0) state.dissolving = t;
  draw(t);
  raf = requestAnimationFrame(frame);
}

function wake() {
  if (ctx && !raf && !document.hidden) raf = requestAnimationFrame(frame);
}

// ---- what app.js calls

export function start(element, orbAnchor) {
  canvas = element;
  anchor = orbAnchor || null;
  ctx = canvas && canvas.getContext ? canvas.getContext("2d") : null;
  if (!ctx) return;
  colors = palette();
  if (!reduced.matches) state.arrival = -1;                   // stamped with the first frame's clock
  measure();
  window.addEventListener("resize", measure);
  // A window moved to a screen of another density changes devicePixelRatio without a resize.
  const watchRatio = () => {
    const query = matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
    query.addEventListener("change", () => { measure(); watchRatio(); }, { once: true });
  };
  watchRatio();
  reduced.addEventListener("change", wake);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { cancelAnimationFrame(raf); raf = 0; } else { lastTime = 0; wake(); }
  });
  if (anchor && "ResizeObserver" in window) new ResizeObserver(() => { place(); wake(); }).observe(anchor);
}

export function setWorking(on) {
  if (state.working !== Boolean(on)) { state.working = Boolean(on); wake(); }
}

export function setVoice(tone) {
  tone = ["listening", "thinking", "error"].includes(tone) ? tone : "off";
  const target = tone === "off" ? 0 : 1;
  if (target === state.target && (tone === "off" || tone === state.tone)) return;
  if (tone !== "off") { state.tone = tone; place(); }
  else state.level = 0;
  state.target = target;
  if (tone === "off") setTimeout(() => { if (state.target === 0) state.tone = "off"; }, 600);
  wake();
}

export function setLevel(level) {
  state.level = clamp01(level);
  if (reduced.matches) wake();
}

export function dissolve(rects) {
  if (!ctx || reduced.matches) return;
  const shown = Array.from(rects || []).filter((r) => r && r.width > 2 && r.height > 2 && r.bottom > 0 && r.top < height);
  if (!shown.length) return;
  state.dust = []; state.puffs = [];
  scatter(shown);
  state.dissolving = -1;
  wake();
}
