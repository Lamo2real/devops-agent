// Crew Room effects: one canvas over the page for pixel particles and the
// sign-in wipe, a few DOM effects (beam, ghost lean), and tiny chiptune sounds
// made in the browser. Nothing runs while nothing moves, and nothing moves for
// people who asked for less motion.

const GRID = 4; // every particle snaps to this pixel grid
const ORANGE = ["#ec7a47", "#f59a6b", "#b9572c"];
const CONFETTI = ["#ec7a47", "#f59a6b", "#ffd9b8", "#86d38f", "#f2c14e"];
const DUST = ["#cdc2b0", "#e0d6c3", "#b9ad98"];

export const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// ------------------------------------------------------------------ canvas

let canvas = null;
let ctx = null;
let parts = [];
let wipe = null;
let frame = 0;
let last = 0;
let stale = false;

function layer() {
  if (canvas?.isConnected) return ctx;
  canvas = document.createElement("canvas");
  canvas.className = "fx-layer";
  canvas.setAttribute("aria-hidden", "true");
  document.body.append(canvas);
  ctx = canvas.getContext("2d");
  fit();
  // Resize only matters while something is drawn: refit lazily on the next run.
  window.addEventListener("resize", () => { stale = true; });
  return ctx;
}

function fit() {
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.ceil(window.innerWidth * ratio);
  canvas.height = Math.ceil(window.innerHeight * ratio);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.imageSmoothingEnabled = false;
}

function run() {
  if (stale) { stale = false; fit(); }
  if (!frame) { last = performance.now(); frame = requestAnimationFrame(tick); }
}

function tick(now) {
  const dt = Math.min(0.05, (now - last) / 1000);
  last = now;
  ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
  if (wipe) drawWipe(now);
  parts = parts.filter((p) => (p.age += dt) < p.life);
  for (const p of parts) {
    if (p.age < 0) continue; // waiting for its turn
    p.vx *= 1 - p.drag * dt;
    p.vy = p.vy * (1 - p.drag * dt) + p.gravity * dt;
    p.x += p.vx * dt;
    p.y += p.vy * dt;
    const left = 1 - p.age / p.life;
    ctx.globalAlpha = left < 0.35 ? Math.ceil((left / 0.35) * 3) / 3 : 1; // fades in 3 steps
    ctx.fillStyle = p.color;
    const x = Math.round(p.x / GRID) * GRID;
    const y = Math.round(p.y / GRID) * GRID;
    const s = p.size;
    if (p.shape === "plus") {
      ctx.fillRect(x - s, y, s * 3, s);
      ctx.fillRect(x, y - s, s, s * 3);
    } else ctx.fillRect(x, y, s, s);
  }
  ctx.globalAlpha = 1;
  if (parts.length || wipe) frame = requestAnimationFrame(tick);
  else { frame = 0; ctx.clearRect(0, 0, window.innerWidth, window.innerHeight); }
}

const pick = (xs) => xs[Math.floor(Math.random() * xs.length)];
const spread = (n) => (Math.random() * 2 - 1) * n;

function emit(n, make) {
  if (still() || document.hidden) return;
  layer();
  for (let i = 0; i < n; i++) parts.push(make(i));
  if (parts.length > 900) parts.splice(0, parts.length - 900);
  run();
}

const particle = (x, y, more) => ({
  x, y, vx: 0, vy: 0, gravity: 0, drag: 0, age: 0, life: 0.6, size: GRID, color: ORANGE[0], shape: "square", ...more,
});

/** Confetti: a party of orange and bone pixels thrown up from a point. */
export function confetti(x, y, n = 46) {
  emit(n, () => particle(x + spread(10), y, {
    vx: spread(240), vy: -180 - Math.random() * 260, gravity: 620, drag: 1.2,
    life: 0.9 + Math.random() * 0.6, color: pick(CONFETTI),
  }));
}

/** Dust: a low grey puff, as when an agent lands. */
export function dust(x, y, n = 14) {
  emit(n, (i) => particle(x + spread(14), y, {
    vx: (i % 2 ? 1 : -1) * (40 + Math.random() * 90), vy: -20 - Math.random() * 50, gravity: 90, drag: 4,
    life: 0.35 + Math.random() * 0.3, color: pick(DUST),
  }));
}

/** One speck behind a dragged agent. */
export function trail(x, y) {
  emit(1, () => particle(x + spread(6), y, {
    vx: spread(20), vy: -10 - Math.random() * 20, gravity: 30, drag: 2, life: 0.4, color: pick(DUST),
  }));
}

/** Sparkles: plus-shaped twinkles around a box, as when an agent arrives. */
export function sparkle(rect, n = 10) {
  emit(n, (i) => particle(rect.left + Math.random() * rect.width, rect.top + Math.random() * rect.height, {
    vy: -14, life: 0.5 + Math.random() * 0.4, age: -i * 0.04, color: pick(["#ffd9b8", "#f59a6b"]),
    shape: "plus", size: 2,
  }));
}

/** The agent breaks into its own pixels, which blow away from left to right. */
export function disintegrate(svgEl) {
  if (!svgEl || still()) return;
  const rect = svgEl.getBoundingClientRect();
  if (!rect.width) return;
  const fallback = () => cells(rect, () => pick(ORANGE));
  const img = new Image();
  img.onload = () => {
    try {
      const w = Math.max(1, Math.round(rect.width / GRID));
      const h = Math.max(1, Math.round(rect.height / GRID));
      const off = document.createElement("canvas");
      off.width = w; off.height = h;
      const o = off.getContext("2d");
      o.imageSmoothingEnabled = false;
      o.drawImage(img, 0, 0, w, h);
      const data = o.getImageData(0, 0, w, h).data;
      cells(rect, (cx, cy) => {
        const at = (cy * w + cx) * 4;
        return data[at + 3] > 100 ? `rgb(${data[at]} ${data[at + 1]} ${data[at + 2]})` : null;
      });
    } catch { fallback(); }
  };
  img.onerror = fallback;
  const copy = svgEl.cloneNode(true);
  copy.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  copy.querySelectorAll("*").forEach((el) => el.removeAttribute("class")); // no blink mid-frame
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(copy.outerHTML)}`;
}

function cells(rect, colorAt) {
  const w = Math.round(rect.width / GRID);
  const h = Math.round(rect.height / GRID);
  const list = [];
  for (let cy = 0; cy < h; cy++) {
    for (let cx = 0; cx < w; cx++) {
      const color = colorAt(cx, cy);
      if (color) list.push([cx, cy, color]);
    }
  }
  emit(list.length, (i) => {
    const [cx, cy, color] = list[i];
    return particle(rect.left + cx * GRID, rect.top + cy * GRID, {
      vx: 60 + Math.random() * 140, vy: -40 - Math.random() * 90, gravity: -30, drag: 0.6,
      age: -(cx / w) * 0.45 - Math.random() * 0.12, life: 1.1, color,
    });
  });
}

// ------------------------------------------------------------------- wipe

/**
 * Pixel-block transition: the screen fills with dark blocks, `between` runs
 * (it may be async), then the blocks clear. Resolves when the screen is clear.
 */
export async function pixelWipe(between) {
  if (still() || document.hidden) { await between(); return; }
  layer();
  const size = 40;
  const cols = Math.ceil(window.innerWidth / size);
  const rows = Math.ceil(window.innerHeight / size);
  const order = Array.from({ length: cols * rows }, (_, i) => i);
  // Diagonal sweep with a little noise reads as "pixels", not "random static".
  const at = order.map((i) => ((i % cols) / cols + Math.floor(i / cols) / rows) / 2 + Math.random() * 0.18);
  const max = Math.max(...at);
  wipe = { size, cols, at: at.map((a) => a / max), start: performance.now(), phase: "in", dur: 340 };
  canvas.classList.add("blocking");
  run();
  await new Promise((done) => setTimeout(done, wipe.dur + 30));
  try { await between(); } finally {
    wipe.phase = "out";
    wipe.start = performance.now();
    await new Promise((done) => setTimeout(done, wipe.dur + 40));
    wipe = null;
    canvas.classList.remove("blocking");
  }
}

function drawWipe(now) {
  const { size, cols, at, start, phase, dur } = wipe;
  const t = Math.min(1, (now - start) / dur);
  for (let i = 0; i < at.length; i++) {
    const shown = phase === "in" ? at[i] <= t : at[i] > t;
    if (!shown) continue;
    const x = (i % cols) * size;
    const y = Math.floor(i / cols) * size;
    ctx.fillStyle = "#faf6f0";
    ctx.fillRect(x, y, size, size);
    // the leading edge of the sweep glows orange for one step
    const edge = t < 1 && Math.abs(at[i] - t) < 0.06; // only while the sweep moves
    if (edge) { ctx.fillStyle = "#ec7a47"; ctx.fillRect(x + size / 2 - 4, y + size / 2 - 4, 8, 8); }
  }
}

// -------------------------------------------------------------- DOM effects

/** A column of light that drops onto a box: the agent beams down. */
export function beam(rect) {
  if (still() || !rect?.width) return;
  const el = document.createElement("div");
  el.className = "beam";
  el.setAttribute("aria-hidden", "true");
  const width = Math.max(48, Math.min(96, rect.width));
  el.style.left = `${Math.round(rect.left + rect.width / 2 - width / 2)}px`;
  el.style.width = `${Math.round(width)}px`;
  el.style.top = "0px";
  el.style.height = `${Math.max(0, Math.round(rect.bottom))}px`;
  document.body.append(el);
  el.addEventListener("animationend", () => el.remove(), { once: true });
  setTimeout(() => el.remove(), 1600); // in case the animation never ran
}

/** Plays a CSS animation class once on an element, even if it ran before. */
export function replay(el, cls) {
  if (!el) return;
  el.classList.remove(cls);
  void el.getBoundingClientRect();
  el.classList.add(cls);
  el.addEventListener("animationend", () => el.classList.remove(cls), { once: true });
}

/** Center of a box's bottom edge, in viewport pixels. */
export const feet = (el) => {
  const r = el.getBoundingClientRect();
  return [r.left + r.width / 2, r.bottom - 2];
};

// ------------------------------------------------------------------ sound

let audio = null;
const SOUND_KEY = "crew.sound";
export const soundOn = () => localStorage.getItem(SOUND_KEY) !== "off";
export function setSound(on) {
  localStorage.setItem(SOUND_KEY, on ? "on" : "off");
  if (!on) rest();
}

// A silent but running AudioContext keeps the audio device awake: rest it between tunes.
let restTimer = 0;
function rest(after = 0) {
  clearTimeout(restTimer);
  restTimer = setTimeout(() => { if (audio?.state === "running") audio.suspend().catch(() => {}); }, after);
}
document.addEventListener("visibilitychange", () => { if (document.hidden) rest(); });

// [start time s, frequency Hz, duration s, wave]
const TUNES = {
  land: [[0, 330, 0.05, "square"], [0.05, 220, 0.07, "triangle"]],
  deploy: [[0, 523, 0.08, "square"], [0.08, 659, 0.08, "square"], [0.16, 784, 0.08, "square"], [0.24, 1047, 0.18, "square"]],
  recruit: [[0, 392, 0.07, "triangle"], [0.07, 523, 0.07, "triangle"], [0.14, 659, 0.12, "triangle"]],
  dismiss: [[0, 523, 0.09, "triangle"], [0.09, 392, 0.09, "triangle"], [0.18, 262, 0.16, "triangle"]],
  pick: [[0, 660, 0.04, "square"]],
  send: [[0, 880, 0.04, "square"], [0.05, 1175, 0.05, "square"]],
  start: [[0, 262, 0.07, "square"], [0.07, 392, 0.07, "square"], [0.14, 523, 0.07, "square"], [0.21, 784, 0.16, "square"]],
};

let tunes = 0;
/** How many tunes were played: a press that plays one needs no click sound (clicks.js). */
export const played = () => tunes;

/** Runs `make(audio)` when sound is on, then rests the audio. `make` returns how many seconds it plays. */
export function speak(make) {
  if (!soundOn()) return;
  try {
    audio = audio || new AudioContext();
    if (audio.state !== "running") audio.resume().catch(() => {});
    const until = performance.now() + make(audio) * 1000 + 250;
    playsUntil = Math.max(playsUntil, until); // a short sound never cuts off a longer one
    rest(playsUntil - performance.now());
  } catch { /* no audio: the picture still explains it */ }
}
let playsUntil = 0;

/** A few square-wave notes; only after the operator did something, and only if sound is on. */
export function sound(name) {
  if (!TUNES[name]) return;
  tunes += 1;
  speak((audio) => {
    const t = audio.currentTime + 0.01;
    for (const [at, freq, dur, wave] of TUNES[name]) {
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = wave;
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t + at);
      gain.gain.exponentialRampToValueAtTime(wave === "square" ? 0.05 : 0.09, t + at + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + at + dur);
      osc.connect(gain).connect(audio.destination);
      osc.start(t + at);
      osc.stop(t + at + dur + 0.02);
    }
    return Math.max(...TUNES[name].map(([at, , dur]) => at + dur));
  });
}
