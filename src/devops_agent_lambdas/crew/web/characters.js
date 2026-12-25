// The figures of agents that use a named model: one body for each AI company, drawn as crisp SVG like
// the orange creature in sprite.js, which stays for agents on "AWS chooses".
// The wardrobe is shared: school jersey, suit, long coat, evening dress. It follows the family and size
// the maker gives the model. It says nothing about which model is better, so the page never explains it.
// Canvas 32 x 40: rows -14 to -1 are room for hats, the feet end on the ground line y = 24.

import { svg } from "./dom.js";
import { keepTime } from "./sprite.js";

export const VIEWBOX = "0 -14 32 40";

const INK = "#2b2633";
const WHITE = "#fffaf0";
const SHIRT = "#bccbdb"; // white cloth where it would touch the cream page
const GOLD = "#f0dda0"; // pale champagne, the only metal, always beside something dark
const GOLD_LO = "#a08443";
const LEATHER = "#8a5a3a";
const LEATHER_HI = "#b98a5e";
const LEATHER_LO = "#5e3a24";
const NIGHT = "#1b2145";
const NIGHT_HI = "#4a5590";
const EYE = "#111111";

/* --- a small pixel canvas --------------------------------------------------------------- */

const key = (x, y) => (y + 64) * 64 + x;

class Layer {
  constructor() { this.px = new Map(); }

  // only: paint just these pixels, for clothes that follow the body.
  box(x, y, w, h, colour, only) {
    for (let j = y; j < y + h; j++) {
      for (let i = Math.max(0, x); i < Math.min(32, x + w); i++) if (!only || only.has(key(i, j))) this.px.set(key(i, j), colour);
    }
    return this;
  }

  // The same on both sides of the middle.
  both(x, y, w, h, colour, only) { return this.box(x, y, w, h, colour, only).box(32 - x - w, y, w, h, colour, only); }

  // One row after the other, each by its half width.
  rows(y, halves, colour, cx = 16) { halves.forEach((half, i) => this.box(cx - half, y + i, half * 2, 1, colour)); return this; }

  // Letters to colours; a dot is empty.
  art(x, y, lines, colours) {
    lines.forEach((line, j) => [...line].forEach((ch, i) => { if (colours[ch]) this.box(x + i, y + j, 1, 1, colours[ch]); }));
    return this;
  }

  // One light edge on top, one dark edge below.
  edge(hi, lo) {
    const all = new Set(this.px.keys());
    for (const at of all) {
      if (!all.has(at - 64)) this.px.set(at, hi);
      else if (!all.has(at + 64)) this.px.set(at, lo);
    }
    return this;
  }

  shape() { return new Set(this.px.keys()); }

  svg(shade = (c) => c) {
    const runs = {};
    for (const at of [...this.px.keys()].sort((a, b) => a - b)) {
      const list = (runs[shade(this.px.get(at))] ||= []);
      const last = list.at(-1);
      if (last && last.at + last.w === at && at % 64) last.w += 1;
      else list.push({ at, w: 1 });
    }
    return Object.entries(runs).map(([colour, list]) => `<path fill="${colour}" d="${list
      .map(({ at, w }) => `M${at % 64} ${Math.floor(at / 64) - 64}h${w}v1h-${w}z`).join("")}"/>`).join("");
  }
}

const n = (count, half) => Array(count).fill(half);

/* --- the shared wardrobe ----------------------------------------------------------------- */

// c.wear[step] = [cloth, light, accent]: accent is the trim, the tie, the roll-neck, the bow tie.
const cloth = (c, step) => c.wear[step - 1];

function satchel(l, x, y) {
  l.box(x, y, 6, 5, LEATHER).box(x, y, 6, 1, LEATHER_HI).box(x, y + 2, 6, 1, LEATHER_LO).box(x + 2, y + 2, 2, 1, GOLD);
}

const TOPS = {
  // a jersey with a white collar, a strap and the school bag on the hip
  1(l, t) {
    const [main, , trim] = cloth(t.c, 1);
    const { y, end, on, cx } = t;
    on(0, y, 32, 32, main); on(0, end, 32, 1, trim);
    if (t.strap !== false) for (let i = 0; i < end - y; i++) { on(cx - 7 + i * 2, y + i, 2, 1, LEATHER_HI); on(cx - 7 + i * 2, y + i + 1, 2, 1, LEATHER_LO); }
    on(cx - 4, y, 8, 1, WHITE); on(cx - 4, y + 1, 3, 1, WHITE); on(cx + 1, y + 1, 3, 1, WHITE);
    if (t.strap !== false) satchel(l, t.bag ?? cx + 4, end - 2);
  },
  // a jacket, a full white collar, a long tie, a belt
  2(l, t) {
    const [main, hi, tie] = cloth(t.c, 2);
    const { y, end, on, cx } = t;
    on(0, y, 32, 32, main);
    [5, 4, 3, 2].forEach((half, i) => { on(cx - half - 1, y + i, half * 2 + 2, 1, hi); on(cx - half, y + i, half * 2, 1, WHITE); });
    on(cx - 2, y, 4, 1, tie); on(cx - 1, y + 1, 2, end - y - 1, tie);
    on(0, end, 32, 1, INK); on(cx - 1, end, 2, 1, GOLD);
  },
  // one long closed coat to the shoes: light lapels, a roll-neck, buttons, a pocket square
  3(l, t) {
    const [main, hi, knit] = cloth(t.c, 3);
    const { y, end, on, cx, half, hem } = t;
    on(0, y, 32, 32, main);
    l.rows(end - 1, n(hem - end + 1, half), main, cx).rows(hem, [half], hi, cx);
    [5, 4, 3, 2].forEach((w, i) => { l.box(cx - w - 1, y + i, w * 2 + 2, 1, hi).box(cx - w + 1, y + i, w * 2 - 2, 1, knit); });
    l.box(cx - 4, y, 8, 1, knit).box(cx - 1, y + 4, 1, hem - y - 3, INK);
    for (let j = y + 5; j < hem; j += 2) l.box(cx + 1, j, 1, 1, GOLD);
    on(cx + 5, y + 3, 2, 1, WHITE); on(cx + 5, y + 2, 1, 1, WHITE);
  },
  // evening dress: white front, bow tie, lapels in the company's colour, long tails
  4(l, t) {
    const [main, lining, bow] = cloth(t.c, 4);
    const { y, end, on, cx, half } = t;
    on(0, y, 32, 32, main);
    if (t.legs !== false) {
      l.rows(end - 1, n(1, half), main, cx).box(cx - 5, end, 10, 2, INK);
      for (let j = end; j <= 21; j++) {
        const inner = Math.min(half - 3, 3 + Math.max(0, j - end));
        l.box(cx - half, j, half - inner, 1, main).box(cx + inner, j, half - inner, 1, main);
        l.box(cx - inner - 1, j, 1, 1, lining).box(cx + inner, j, 1, 1, lining);
      }
      l.box(cx - half, 21, 3, 1, GOLD).box(cx + half - 3, 21, 3, 1, GOLD);
    }
    for (let j = y; j < end; j++) { const w = j < end - 1 ? 4 : 3; l.box(cx - w - 1, j, w * 2 + 2, 1, lining).box(cx - w, j, w * 2, 1, WHITE); }
    bowTie(l, cx, y + 1, bow);
    for (let j = y + 5; j < end; j += 2) l.box(cx - 1, j, 1, 1, GOLD_LO);
  },
};

function bowTie(l, cx, y, colour) {
  l.box(cx - 3, y, 2, 3, colour).box(cx + 1, y, 2, 3, colour).box(cx - 1, y + 1, 2, 1, INK);
}

// t: c, y (first row of clothes), end (last row of the body), half (half width of coats).
function dress(l, step, t) {
  if (!step) return;
  const body = l.shape();
  const T = { cx: 16, hem: 21, ...t, on: (x, y, w, h, colour) => l.box(x, y, w, h, colour, body) };
  // clothes start at the neck: nothing above it is touched, because every box starts there
  TOPS[step](l, T);
}

function leg(l, x, w, step, c, from = 12) {
  l.box(x, from, w, 24 - from, c.body);
  if (!step) { l.box(x, 23, w, 1, c.foot || c.body); return l; }
  const [main] = cloth(c, step);
  if (step === 1) l.box(x, 20, w, 2, SHIRT).box(x, 22, w, 2, main);
  if (step === 2) l.box(x, from, w, 22 - from, main).box(x, 22, w, 2, INK);
  if (step === 3) l.box(x, from, w, 24 - from, LEATHER).box(x, 23, w, 1, LEATHER_LO);
  if (step === 4) l.box(x, from, w, 21 - from, INK).box(x, 21, w, 2, SHIRT).box(x, 23, w, 1, INK);
  return l;
}

const HELD = {
  book(l, x, y, c) { const [main, hi] = cloth(c, 1); l.box(x, y, 5, 5, hi).box(x, y, 1, 5, main).box(x, y + 4, 5, 1, main).box(x + 2, y + 1, 2, 2, WHITE); },
  briefcase(l, x, y) { l.box(x + 2, y, 3, 1, INK).box(x, y + 1, 7, 5, LEATHER).box(x, y + 1, 7, 1, LEATHER_HI).box(x, y + 3, 7, 1, LEATHER_LO).box(x + 3, y + 3, 1, 1, GOLD); },
  cane(l, x, y) { l.box(x, y, 1, 24 - y, INK).box(x - 1, y - 1, 3, 2, GOLD).box(x - 1, y, 3, 1, GOLD_LO).box(x, 23, 1, 1, GOLD_LO); },
};

// edge: the first column outside the body. The hand is the outermost column.
function arm(side, edge, y, step, c, { w = 3, h = 3, held, at, flat } = {}) {
  const l = new Layer();
  const right = side === "r";
  const col = (d, cols, top, rows, colour) => l.box(right ? edge + d : edge - d - cols + 1, top, cols, rows, colour);
  col(0, w, y, h, c.body);
  if (step) {
    const [main, hi] = cloth(c, step);
    col(0, w - 1, y, h, main);
    col(w - 2, 1, y, h, [hi, SHIRT, hi, GOLD][step - 1]);
  } else if (!flat) col(0, w, y + h - 1, 1, c.lo);
  const hand = right ? edge + w - 1 : edge - w + 1;
  if (held === "book") HELD.book(l, at ?? Math.max(0, hand - 1), y + h - 1, c);
  if (held === "briefcase") HELD.briefcase(l, at ?? Math.min(25, Math.max(0, hand - 3)), y + h);
  if (held === "cane") HELD.cane(l, Math.min(30, Math.max(1, hand)), y - 1);
  return l;
}

/* --- hats: cx the middle, w half the crown, y the first row of the head, [main, light, band] --- */

const HATS = {
  cap(l, cx, w, y, [m, h, b]) {
    l.box(cx - 1, y - 4, 2, 1, b).box(cx - w + 1, y - 3, w * 2 - 2, 1, h).box(cx - w, y - 2, w * 2, 3, m).box(cx - 1, y - 2, 2, 2, b);
    l.box(cx + w - 1, y, 6, 1, h).box(cx + w - 1, y + 1, 5, 1, m);
  },
  fedora(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 1, y - 5, w - 2, 1, h).box(cx + 1, y - 5, w - 2, 1, h).box(cx - w, y - 4, w * 2, 2, m).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 3, y, w * 2 + 6, 1, h).box(cx - w - 3, y + 1, w * 2 + 6, 1, m);
  },
  trilby(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 3, y - 5, w * 2 - 4, 1, h).box(cx - w + 1, y - 4, w * 2 - 2, 2, m).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 2, y, w * 2 + 4, 1, m).box(cx - w - 3, y - 1, 2, 1, h).box(cx + w + 1, y + 1, 3, 1, m);
  },
  bowler(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 2, y - 5, w * 2 - 4, 1, h).box(cx - w + 1, y - 4, w * 2 - 2, 1, m).box(cx - w, y - 3, w * 2, 2, m).box(cx - w, y - 1, w * 2, 1, b);
    l.box(cx - w - 2, y, w * 2 + 4, 1, m).box(cx - w - 3, y - 1, 2, 1, h).box(cx + w + 1, y - 1, 2, 1, h);
  },
  beret(l, cx, w, y, [m, h, b]) {
    l.box(cx - 2, y - 5, 2, 1, m).box(cx - w, y - 4, w * 2 - 2, 1, h).box(cx - w - 3, y - 3, w * 2 + 3, 2, m).box(cx - w - 1, y - 1, w * 2 + 1, 1, m).box(cx - w, y, w * 2, 1, b);
  },
  topper(l, cx, w, y, [m, h, b], tall = 6) {
    const t = y - 3 - tall;
    l.box(cx - w, t, w * 2, 1, h).box(cx - w, t + 1, w * 2, tall, m).box(cx - w + 1, t + 1, 1, tall - 1, h).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 3, y, w * 2 + 6, 1, h).box(cx - w - 3, y + 1, w * 2 + 6, 1, m);
  },
  flared(l, cx, w, y, [m, h, b]) {
    l.box(cx - w - 2, y - 8, w * 2 + 4, 1, h).box(cx - w - 2, y - 7, w * 2 + 4, 1, m).box(cx - w - 1, y - 6, w * 2 + 2, 2, m).box(cx - w, y - 4, w * 2, 2, m).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 2, y, w * 2 + 4, 1, m).box(cx - w - 3, y - 1, 2, 1, h).box(cx + w + 1, y - 1, 2, 1, h);
  },
  tapered(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 1, y - 9, w * 2 - 2, 1, h).box(cx - w + 1, y - 8, w * 2 - 2, 4, m).box(cx - w + 2, y - 8, 1, 4, h).box(cx - w, y - 4, w * 2, 2, m).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 3, y, w * 2 + 6, 1, h).box(cx - w - 2, y + 1, w * 2 + 4, 1, m);
  },
  homburg(l, cx, w, y, [m, h, b]) {
    l.box(cx - w, y - 7, w - 1, 1, h).box(cx + 1, y - 7, w - 1, 1, h).box(cx - w, y - 6, w * 2, 4, m).box(cx - 1, y - 6, 2, 1, h).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 3, y, w * 2 + 6, 1, m).box(cx - w - 4, y - 1, 3, 1, h).box(cx + w + 1, y - 1, 3, 1, h);
  },
  dome(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 2, y - 8, w * 2 - 4, 1, h).box(cx - w + 1, y - 7, w * 2 - 2, 1, m).box(cx - w, y - 6, w * 2, 4, m).box(cx - w + 1, y - 6, 1, 2, h).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 2, y, w * 2 + 4, 1, m).box(cx - w - 3, y - 1, 2, 1, h).box(cx + w + 1, y - 1, 2, 1, h);
  },
  wide(l, cx, w, y, [m, h, b]) {
    l.box(cx - w + 1, y - 6, w * 2 - 2, 1, h).box(cx - w, y - 5, w * 2, 3, m).box(cx - w, y - 2, w * 2, 2, b);
    l.box(cx - w - 5, y, w * 2 + 10, 1, h).box(cx - w - 4, y + 1, w * 2 + 8, 1, m);
  },
};

// A plume that lies back from the band: x, y is its foot.
function plume(l, x, y, colour, vein) {
  l.box(x, y - 3, 2, 4, colour).box(x + 1, y - 6, 3, 4, colour).box(x + 2, y - 8, 4, 3, colour).box(x + 4, y - 9, 3, 2, colour);
  l.box(x, y - 1, 1, 2, vein).box(x + 1, y - 3, 1, 2, vein).box(x + 2, y - 5, 1, 2, vein).box(x + 3, y - 7, 1, 2, vein);
}

/* --- eyes --------------------------------------------------------------------------------- */

const DOTS = {
  happy: [[0, -1], [1, 0], [2, 1], [1, 2], [0, 3]],
  dizzy: [[0, 0], [2, 0], [1, 1], [0, 2], [2, 2]],
  hollow: [[0, 0], [1, 0], [2, 0], [0, 1], [2, 1], [0, 2], [1, 2], [2, 2]],
};

// e: x of the two eyes, y, and for square eyes their size. fill: one colour, or one for each eye.
function drawEyes(kind, e, ghost) {
  const { x: [a, b], y, w = 3, h = 3, lid = 0 } = e;
  const fill = [e.fill || EYE, e.fill2 || e.fill || EYE].map((c) => (ghost ? "#b9ad98" : c));
  const known = Object.hasOwn(DOTS, kind);
  let inner;
  if (!known) inner = `<g class="eyes"><rect x="${a}" y="${y}" width="${w}" height="${h}" fill="${fill[0]}"/><rect x="${b}" y="${y + lid}" width="${e.w2 || w}" height="${h - lid}" fill="${fill[1]}"/></g>`;
  else {
    const o = Math.floor((w - 3) / 2), v = Math.floor((h - 3) / 2);
    const one = (x, flip) => DOTS[kind].map(([dx, dy]) => `M${x + o + (flip ? 2 - dx : dx)} ${y + v + dy}h1v1h-1z`).join("");
    inner = `<g${kind === "happy" ? ' class="eyes-happy"' : ""}><path fill="${fill[0]}" d="${one(a)}"/><path fill="${fill[1]}" d="${one(b, true)}"/></g>`;
  }
  return `<g class="look">${inner}</g>`;
}

// Fine round glasses in the company's colours; the lenses fit every eye state and both glances.
function glasses(l, y, frame, lens, xs = [8, 17]) {
  for (const x of xs) {
    l.box(x + 1, y - 2, 5, 7, frame).box(x, y - 1, 7, 5, frame).box(x + 1, y - 1, 5, 5, lens);
  }
  for (let x = xs[0] + 7; x < xs[1]; x++) l.box(x, y, 1, 1, frame);
}

/* ================ the figures ================ */
// Each draw function gets the step (0 is the bare creature) and returns its layers:
// a, b: the legs. back: behind the body. l: the body. top: in front of the eyes. left, right: the arms.

const two = (xs, w, step, c, from) => xs.map((x) => leg(new Layer(), x, w, step, c, from));
const evening = (lining, bow = NIGHT) => [NIGHT, lining, bow];
const hatOf = (step, c, band = GOLD) => (step === 4 ? [cloth(c, 4)[0], NIGHT_HI, band] : [cloth(c, step)[0], cloth(c, step)[1], cloth(c, step)[2]]);

/* --- Anthropic: a sheet of paper with a folded corner ------------------------------------------ */

const CLAUDE = {
  body: "#ec7a47", hi: "#f59a6b", lo: "#b9572c",
  wear: [["#2f6f8f", "#5fa3c0", "#f3d9a4"], ["#33475b", "#5b7690", "#8a2f5c"], ["#4a3158", "#7d5c8c", "#2f97a6"], evening("#7d5c8c")],
};

function quill(l, x, y) { // a writer's quill in the hat band
  l.box(x - 2, y - 2, 1, 2, INK).box(x - 1, y - 4, 2, 2, SHIRT).box(x, y - 7, 3, 4, SHIRT).box(x + 1, y - 10, 3, 4, SHIRT).box(x + 3, y - 11, 2, 3, SHIRT);
  l.box(x - 1, y - 3, 1, 1, INK).box(x, y - 5, 1, 2, INK).box(x + 1, y - 7, 1, 2, INK).box(x + 2, y - 9, 1, 2, INK);
}

// On two wide legs. Not today's orange creature: that one is AWS's agent.
function sheet(step) {
  const c = CLAUDE, l = new Layer(), top = new Layer();
  const y0 = -1;
  l.box(8, y0, 16, 12, c.body).rows(11, [9, 10, 10, 10, 10, 10, 10, 10], c.body);
  l.box(8, y0, 16, 1, c.hi).box(6, 12, 1, 1, c.hi).box(25, 12, 1, 1, c.hi).box(6, 18, 20, 1, c.lo);
  dress(l, step, { c, y: 11, end: 18, half: 10 });
  // the fold: a corner cut away in three steps, its flap lying on the sheet
  for (let i = 0; i < 4; i++) for (let j = 0; j < 4 - i; j++) l.px.delete(key(23 - j, y0 + i));
  l.art(20, y0, ["h...", "hh..", "hhh.", "hhhh", "oooo"], { h: "#ffd0ae", o: c.lo });
  if (step === 4) glasses(l, 5, "#3a2c4a", WHITE);
  if (step === 1) HATS.cap(top, 13, 4, y0, hatOf(1, c));
  if (step === 3) { HATS.fedora(top, 13, 4, y0, hatOf(3, c)); plume(top, 15, y0 - 2, "#f3d9a4", GOLD_LO); }
  if (step === 4) { HATS.topper(top, 13, 4, y0, hatOf(4, c), 6); quill(top, 18, y0); }
  const [a, b] = two([8, 19], 5, step, c);
  return { a, b, l, top, eyes: { x: [10, 19], y: 4, h: 4 },
    left: arm("l", 5, 13, step, c, { held: step === 1 && "book" }), right: arm("r", 26, 13, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- OpenAI: the listener, a speech bubble with a waiting cursor ---------------------------- */

const BUBBLE = {
  body: "#1f2422", hi: "#6d7a76", lo: "#6d7a76", foot: "#17a0a8", teal: "#17a0a8",
  wear: [["#5d86a3", "#8fb3ca", "#e8dcc0"], ["#7d8896", "#a7b1bd", "#17808a"], ["#3f7295", "#86b0cb", "#e4ddcf"], ["#4c5c96", "#8796c8", "#17808a"]],
};

function bubble(step) {
  const c = BUBBLE, l = new Layer(), top = new Layer(), right = arm("r", 23, 15, step, c, { held: { 2: "briefcase", 4: "cane" }[step] });
  // a small body, so the bubble stays the figure
  l.box(9, 11, 14, 9, c.body).box(9, 19, 14, 1, c.lo);
  dress(l, step, { c, y: 11, end: 19, half: step === 3 ? 8 : 7, bag: 18 });
  // the bubble: a light rim all round, a clean lower edge, a tail in three steps beside the coat
  const b = new Layer().box(5, 0, 22, 11, c.body).box(4, 1, 24, 9, c.body);
  const all = b.shape();
  for (const at of all) if ([-64, 64, -1, 1].some((d) => !all.has(at + d))) b.px.set(at, c.hi);
  b.box(4, 9, 1, 6, c.hi).box(5, 10, 5, 1, c.body).box(5, 11, 4, 1, c.body).box(5, 12, 3, 1, c.body).box(5, 13, 2, 1, c.body).box(5, 14, 1, 1, c.body).box(4, 15, 1, 1, c.hi);
  b.box(10, 10, 1, 1, c.hi).box(9, 11, 1, 1, c.hi).box(8, 12, 1, 1, c.hi).box(7, 13, 1, 1, c.hi).box(6, 14, 1, 1, c.hi).box(5, 15, 1, 1, c.hi);
  for (const [at, colour] of b.px) l.px.set(at, colour);
  // the cursor stands on the bubble
  const cursor = (y, h) => top.box(22, y, 2, h, step === 4 ? GOLD : c.teal).box(22, y, 2, 1, step === 4 ? c.teal : "#6fd0d4");
  cursor(-5, 5);
  if (step === 1) HATS.cap(top, 13, 5, 0, hatOf(1, c));
  if (step === 3) HATS.trilby(top, 13, 5, 0, hatOf(3, c));
  if (step === 4) HATS.homburg(top, 13, 5, 0, [c.wear[3][0], c.wear[3][1], GOLD]);
  const [a, bb] = two([11, 18], 3, step, c);
  return { a, b: bb, l, top, right, eyes: { x: [10, 19], y: 4, fill: "#f6f6f2" }, left: arm("l", 8, 15, step, c, { w: 2 }) };
}

/* --- Mistral: the gust, always in its own wind ---------------------------------------------- */

const GUST = {
  body: "#ffe04a", hi: "#fff0a0", lo: "#d3a62c",
  wear: [["#2f6fb5", "#6ea3dc", "#fff0c4"], ["#2c3f66", "#5a72a4", "#4f93d6"], ["#7a2e3a", "#ad5e69", "#f3e3bb"], evening("#6ea3dc", "#2f6fb5")],
};

function gust(step) {
  const c = GUST, l = new Layer(), top = new Layer(), a = new Layer(), b = new Layer();
  // the tuft, blown to the right in three steps
  if (step < 3) l.box(12, 1, 12, 2, c.body).box(16, 0, 11, 1, c.body).box(20, -1, 9, 1, c.body).box(25, -2, 5, 1, c.body);
  else l.box(22, 3, 6, 2, c.body).box(26, 2, 4, 2, c.body);
  l.rows(2, [7, 9, ...n(13, 10), 10, 9], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 11, end: 18, half: step === 3 ? 11 : 10, hem: 19, legs: false });
  if (step === 4) l.box(8, 18, 16, 1, INK).box(5, 16, 5, 4, NIGHT).box(22, 16, 7, 3, NIGHT).box(5, 19, 5, 1, GOLD).box(23, 18, 7, 1, GOLD);
  if (step === 3) l.box(26, 16, 3, 3, c.wear[2][0]).box(26, 19, 4, 1, c.wear[2][1]).box(29, 17, 2, 2, c.wear[2][0]); // the hem flies too
  // a scarf in the wind
  const scarf = (x, y, m, h) => l.box(x, y, 5, 2, m).box(x + 3, y - 1, 4, 2, h).box(x + 6, y - 2, 2, 2, m);
  if (!step) { l.box(6, 12, 20, 2, "#2f6fb5").box(6, 12, 20, 1, "#6ea3dc"); scarf(24, 12, "#2f6fb5", "#6ea3dc"); }
  if (step === 3) { l.box(8, 11, 16, 2, "#4f93d6").box(8, 11, 16, 1, "#8fc0ee"); scarf(23, 11, "#4f93d6", "#8fc0ee"); }
  if (step === 4) glasses(l, 6, "#2f5f9c", "#fff6cc");
  // instead of legs: two separate wisps
  a.box(9, 17, 14, 4, c.body).box(12, 20, 14, 1, c.body).box(9, 20, 3, 1, c.lo);
  b.box(13, 17, 8, 3, c.body).box(13, 22, 12, 1, c.body).box(15, 23, 8, 1, c.lo).box(22, 22, 5, 1, c.hi);
  if (step === 1) HATS.cap(top, 13, 5, -2, hatOf(1, c)); // the wind has just lifted it
  if (step === 3) HATS.fedora(top, 15, 6, 2, hatOf(3, c));
  if (step === 4) { HATS.wide(top, 16, 5, 2, hatOf(4, c)); plume(top, 19, -1, "#8fc0ee", "#2f6fb5"); }
  let left = arm("l", 5, 12, step, c, { held: step === 1 && "book" });
  if (step === 3) { // it holds on to its hat: up from the shoulder, an elbow, a hand on the brim
    const [m, h] = c.wear[2];
    left = new Layer().box(3, 11, 3, 3, m).box(2, 7, 3, 5, m).box(2, 7, 1, 5, h).box(2, 6, 3, 1, h).box(3, 2, 4, 3, c.body).box(3, 2, 4, 1, c.hi).box(3, 5, 2, 1, c.body);
  }
  return { a, b, l, top, left, eyes: { x: [10, 19], y: 6 }, right: arm("r", 26, 12, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Meta: a letterbox, messages between people ------------------------------ */

const LETTERBOX = {
  body: "#3a78c9", hi: "#7fb0ea", lo: "#1b4fa0", pale: "#dbe9fb", foot: "#dbe9fb",
  wear: [["#6b4fc9", "#a08bea", "#f3e3bb"], ["#3a4160", "#6a749b", "#8f6fe0"], ["#6b4fc9", "#a08bea", "#f3e3bb"], evening("#8f7be0", NIGHT)],
};

// On two legs. The flag is its arm.
function letterbox(step) {
  const c = LETTERBOX, l = new Layer(), top = new Layer();
  l.rows(-1, [8, 9, ...n(18, 10)], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 12, end: 18, half: 10 });
  // the slot sits high, like the brim of a cap: a lid, a dark slit
  l.box(9, 1, 14, 1, c.hi).box(9, 2, 14, 1, "#12305f");
  if (step === 4) l.box(18, 4, 5, 5, c.pale).box(17, 4, 1, 5, GOLD).box(23, 4, 1, 5, GOLD).box(18, 3, 5, 1, GOLD).box(18, 9, 5, 1, GOLD).box(23, 10, 1, 2, GOLD);
  if (step === 1) HATS.cap(top, 15, 6, -1, hatOf(1, c));
  if (step === 3) HATS.fedora(top, 15, 6, -1, hatOf(3, c));
  if (step === 4) HATS.topper(top, 15, 5, -1, hatOf(4, c));
  const [a, b] = two([9, 20], 3, step, c);
  const right = new Layer().box(26, 8, 2, 3, INK).box(27, -1, 1, 10, INK).box(28, -1, 4, 4, step === 4 ? GOLD_LO : c.wear[0][0]).box(28, -1, 4, step === 4 ? 3 : 1, step === 4 ? GOLD : c.wear[0][1]);
  const left = arm("l", 5, 13, step, c, { held: { 2: "briefcase", 4: "cane" }[step] });
  if (step < 2) left.box(0, 15, 7, 5, "#7f8fb5").box(1, 16, 5, 3, WHITE).box(4, 16, 2, 1, "#8f6fe0").box(1, 18, 3, 1, "#c4cde0"); // a letter
  return { a, b, l, top, left, right, eyes: { x: [10, 19], y: 5 } };
}

/* --- DeepSeek: the lantern fish ------------------------------------------------------------------ */

const FISH = {
  body: "#2b3a8c", hi: "#5b70d0", lo: "#1a2560",
  wear: [["#a4587a", "#cf8dab", "#f6dfa8"], ["#54657d", "#8496ae", "#6fb7e6"], ["#2b8792", "#67b7bf", "#f3e3bb"], ["#5f2444", "#a4587a", "#2b3a8c"]],
};

function fish(step) {
  const c = FISH, l = new Layer(), top = new Layer(), back = new Layer();
  l.rows(1, [5, 7, 9, 10, 10, ...n(11, 11), 10, 10, 9, 7], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 14, end: 20, half: 11, hem: 21 });
  l.box(9, 5, 5, 5, "#eaf3ff").box(18, 5, 5, 5, "#eaf3ff");
  // a wide mouth with a stubborn underbite
  l.box(11, 12, 10, 1, "#101a3a").box(10, 11, 1, 1, "#101a3a").box(21, 11, 1, 1, "#101a3a").box(12, 11, 2, 1, WHITE).box(18, 11, 2, 1, WHITE);
  if (step === 4) for (const x of [8, 17]) { // champagne rims around the big eyes
    l.box(x + 1, 4, 5, 1, GOLD).box(x + 1, 10, 5, 1, GOLD).box(x, 5, 1, 5, GOLD).box(x + 6, 5, 1, 5, GOLD);
  }
  if (step === 4) l.box(15, 7, 2, 1, GOLD);
  // the stalk and its lantern
  back.box(20, -4, 1, 6, c.hi).box(21, -5, 1, 1, c.hi).box(22, -6, 4, 1, c.hi).box(26, -5, 1, 2, c.hi);
  if (step === 4) back.rows(-3, [2, 3, 3, 3, 3, 2], "#8d93b8", 27).rows(-2, [2, 2, 2, 2], "#f4f1fb", 27).box(25, -2, 1, 1, "#d9d3ee").box(25, -4, 4, 1, GOLD_LO);
  else back.box(24, -3, 6, 7, INK).box(25, -2, 4, 5, "#ffe9a0").box(26, -1, 2, 3, WHITE).box(25, -4, 4, 1, INK);
  if (step === 1) HATS.cap(top, 12, 4, 1, hatOf(1, c));
  if (step === 3) HATS.fedora(top, 13, 4, 1, hatOf(3, c));
  if (step === 4) HATS.dome(top, 13, 5, 1, [c.wear[3][0], c.wear[3][1], GOLD]);
  // round paddles for arms
  const fin = (right) => {
    const f = new Layer(), x = (a, w) => (right ? 27 + a : 5 - a - w);
    f.box(x(0, 3), 13, 3, 4, c.body).box(x(3, 1), 14, 1, 2, c.hi).box(x(0, 3), 16, 3, 1, c.lo);
    if (step) f.box(x(0, 1), 13, 1, 4, cloth(c, step)[0]).box(x(1, 1), 13, 1, 4, [cloth(c, step)[1], SHIRT, cloth(c, step)[1], GOLD][step - 1]);
    return f;
  };
  const left = fin(false), right = fin(true);
  if (step === 2) HELD.briefcase(right, 25, 17);
  if (step === 4) HELD.cane(right, 30, 12);
  const [a, b] = two([10, 18], 4, step, c);
  return { a, b, back, l, top, left, right, light: back, eyes: { x: [10, 19], y: 6, fill: "#101a3a" } };
}

/* --- Amazon: the parcel that brings its own light ------------------------------------------------- */

const PARCEL = {
  body: "#b48f62", hi: "#dcbd90", lo: "#6e5233",
  wear: [["#2f6f9f", "#6aa6cf", "#e9d3f2"], ["#3f4a63", "#7280a0", "#9a4fc4"], ["#5a3370", "#9a6bb8", "#ecd9f3"], evening("#9a6bb8", "#5a3370")],
};

function parcel(step) {
  const c = PARCEL, l = new Layer(), back = new Layer(), top = new Layer();
  // the light rises out of the box
  const glow = step === 4 ? "#c874ff" : "#b65cf0";
  const gilt = step === 4 ? GOLD : "#f0d9b2", board = "#d3b083";
  // seen a little from above: the back flap, then the dark opening, wider in front
  back.box(10, -3, 12, 1, gilt).box(9, -2, 14, 2, "#c09b6b").box(8, 0, 16, 1, c.lo).rows(1, [8, 9, 9], "#4c3820");
  if (step === 4) back.rows(-10, [3, 5, 6, 7, 7, 7, 7, 7, 7, 6, 5, 3], "#e3c2fa").rows(-9, [3, 5, 6, 6, 6, 6, 6, 6, 5, 3], glow).box(12, -7, 3, 2, WHITE).box(12, -5, 1, 1, WHITE);
  else back.rows(-6, [2, 4, 4, 5, 5, 5, 4, 4, 2], glow).rows(-6, [2], "#d9a2fa").box(13, -4, 2, 1, WHITE).box(13, -3, 1, 1, WHITE);
  l.box(6, 4, 20, 15, c.body).box(6, 4, 20, 1, c.hi).box(6, 18, 20, 1, c.lo).box(25, 5, 1, 13, "#97754d");
  if (!step) l.box(14, 14, 4, 5, "#7a3e9a").box(14, 14, 4, 1, "#a267c2");
  dress(l, step, { c, y: 13, end: 18, half: 10 });
  // two flat boards lie open to the sides, one light edge each
  [[3, 5], [2, 5], [1, 6], [0, 6]].forEach(([x, w], i) => l.both(x, i, w, 1, i ? board : gilt));
  l.both(0, 4, 6, 1, c.lo).both(0, 3, 1, 1, gilt).both(1, 2, 1, 1, gilt).both(2, 1, 1, 1, gilt);
  l.box(6, 4, 20, 1, gilt);
  // hats hang on a flap: the glow is the crown
  if (step === 1) { const [m, h, k] = c.wear[0]; top.box(5, -3, 2, 1, k).box(3, -2, 6, 1, h).box(2, -1, 8, 3, m).box(5, -1, 2, 2, k).box(0, 1, 4, 1, h).box(0, 2, 4, 1, m); }
  if (step === 3) HATS.fedora(top, 6, 3, 1, hatOf(3, c));
  const [a, b] = two([9, 20], 3, step, c);
  return { a, b, back, l, top, light: back, eyes: { x: [10, 19], y: 8, fill: "#1d2733" },
    left: arm("l", 5, 14, step, c, { held: step === 1 && "book" }), right: arm("r", 26, 14, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Google Gemma: the cut stone --------------------------------------------- */

const GEMMA = {
  body: "#45bfd6", hi: "#b5ecf3", lo: "#1e7f99", mid: "#7ad6e6",
  wear: [["#8f5a9e", "#bd8dcb", "#fbe6b8"], ["#4a3f5e", "#7f7296", "#e39ac0"], ["#74407f", "#b07cbc", "#f3e3bb"], evening("#b07cbc", "#8f3f7e")],
};

function stone(step) {
  const c = GEMMA, l = new Layer(), top = new Layer();
  // an octagon with hard corners above, a stepped point below
  l.rows(0, [6, 7, 8, 9, 10, 11, 11, 11, 11, 11, 10, 9, 9, 9, 9, 9, 8, 7, 5], c.body);
  const all = l.shape();
  dress(l, step, { c, y: 12, end: 17, half: 9 });
  if (!step) l.box(11, 18, 10, 1, c.lo).box(7, 13, 2, 3, c.mid).box(23, 13, 2, 3, c.lo).box(9, 16, 2, 1, c.mid).box(21, 16, 2, 1, c.lo);
  // the cut: a light crown, a light left side, a dark right side, one bright diagonal
  l.box(10, 0, 12, 1, c.hi).box(9, 1, 13, 1, c.hi);
  const on = (x, y, w, h, col) => l.box(x, y, w, h, col, all);
  for (let y = 2; y < 6; y++) { on(10 - y, y, 3, 1, c.hi); on(19 + y, y, 3, 1, c.lo); }
  on(5, 6, 2, 4, c.mid); on(25, 6, 2, 4, c.lo); on(6, 10, 2, 1, c.mid); on(24, 10, 2, 1, c.lo); on(7, 11, 2, 1, c.lo); on(9, 11, 14, 1, c.lo); on(23, 11, 2, 1, c.lo);
  for (let i = 0; i < 8; i++) { const y = 2 + i, x = 18 - i; if (y < 11) on(x, y, 2, 1, c.hi); }
  if (step === 4) glasses(l, 6, c.wear[3][2], "#c8f1f6");
  if (step === 1) HATS.cap(top, 16, 6, 0, hatOf(1, c));
  if (step === 3) HATS.bowler(top, 16, 6, 0, hatOf(3, c));
  if (step === 4) HATS.tapered(top, 16, 5, 0, hatOf(4, c));
  const [a, b] = two([10, 19], 3, step, c);
  return { a, b, l, top, eyes: { x: [10, 19], y: 6, fill: "#14224a" },
    left: arm("l", 6, 13, step, c, { held: step === 1 && "book" }), right: arm("r", 25, 13, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Alibaba Qwen: the calm questioner, a low dome with a sprout --------------------------------------- */

const DOME = {
  body: "#8f5be0", hi: "#b792f5", lo: "#5b35a0",
  wear: [["#3f86b8", "#7cb8de", "#fbe6b8"], ["#5a6f90", "#8fa3c0", "#5b35a0"], ["#48415f", "#8277a3", "#e6d8fb"], evening("#b792f5", "#5b35a0")],
};

function dome(step) {
  const c = DOME, l = new Layer(), top = new Layer(), sprout = new Layer();
  l.rows(4, [6, 8, 10, 11, 12, 12, ...n(9, 12), 11], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 13, end: 19, half: 12, hem: 21 });
  if (!step) l.box(11, 14, 10, 5, "#dccbfa").box(12, 13, 8, 1, "#dccbfa");
  // one soft shoot that leans over to the right; no hook, no dot
  const sx = step === 1 || step === 3 ? 20 : 15;
  sprout.box(sx, 1, 2, 5, c.body).box(sx - 1, -1, 5, 2, c.body).box(sx - 1, -3, 7, 2, c.body).box(sx, -5, 8, 2, c.body).box(sx + 2, -6, 7, 1, c.body).box(sx + 6, -7, 3, 1, c.body).edge(c.hi, c.lo).box(sx + 1, -2, 2, 1, c.hi).box(sx + 3, -4, 2, 1, c.hi);
  if (step === 4) sprout.box(sx - 1, 1, 4, 1, GOLD).box(sx - 1, 2, 4, 1, GOLD_LO);
  if (step === 1) HATS.cap(top, 12, 5, 5, [c.wear[0][0], c.wear[0][1], c.wear[0][2]]);
  if (step === 3) HATS.trilby(top, 12, 5, 5, hatOf(3, c));
  for (const [at, colour] of sprout.px) (step === 1 || step === 3 ? top : l).px.set(at, colour);
  if (step === 4) { // a high collar and a short cape, no hat
    l.box(9, 11, 3, 3, WHITE).box(20, 11, 3, 3, WHITE).box(9, 11, 1, 3, SHIRT).box(22, 11, 1, 3, SHIRT);
    glasses(l, 8, "#48306f", "#e2d3fb");
  }
  const [a, b] = two([8, 20], 4, step, c);
  return { a, b, l, top, eyes: { x: [10, 19], y: 8 },
    left: arm("l", 3, 14, step, c, { held: step === 1 && "book" }), right: arm("r", 28, 14, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Cohere: the tortoise, always already at home ---------------------------------------------------------- */

const TORTOISE = {
  body: "#b9cbb0", hi: "#d9e6d2", lo: "#7f9a7a", shell: "#2f5a50", patch: "#5e8d7c", rim: "#8fb5a5",
  wear: [["#7a5fa8", "#a78fd0", "#f3e3bb"], ["#4b3a6e", "#7f6ca6", "#c79bd8"], ["#434355", "#7c7c94", "#dcbce8"], evening("#c79bd8", "#7a5fa8")],
};

function tortoise(step) {
  const c = TORTOISE, l = new Layer(), top = new Layer(), back = new Layer();
  // one shell, round behind the whole body, with a light rim and five uneven patches
  back.rows(3, [9, 11, 13, 14, 15, 15, 16, 16, 16, 16, 15, 15, 14, 13, 11, 9], c.lo);
  back.rows(4, [9, 11, 13, 14, 14, 15, 15, 15, 15, 14, 14, 13, 11, 9], step === 4 ? GOLD : c.rim).rows(5, [10, 12, 13, 13, 14, 14, 14, 14, 13, 13, 12, 10], c.shell);
  back.box(4, 7, 3, 3, c.patch).box(3, 11, 4, 3, c.patch).box(6, 15, 3, 1, c.patch).box(25, 7, 2, 2, c.patch).box(24, 10, 5, 3, c.patch).box(25, 14, 2, 2, c.patch).box(23, 5, 2, 1, c.patch);
  l.box(10, 9, 12, 10, c.body).box(10, 18, 12, 1, c.lo);
  if (!step) l.box(12, 11, 8, 1, c.hi).box(12, 13, 8, 1, c.hi).box(12, 15, 8, 1, c.hi);
  dress(l, step, { c, y: 10, end: 18, half: step === 3 ? 8 : 7, bag: 18 });
  l.rows(-1, [6, 7, 8, 8, 8, 8, 8, 8, 7, 6], c.body).rows(-1, [6], c.hi).rows(8, [6], c.lo);
  if (step === 4) glasses(l, 3, "#5a4580", "#e6f0e0");
  if (step === 1) HATS.cap(top, 16, 5, -1, hatOf(1, c));
  if (step === 3) HATS.trilby(top, 16, 5, -1, hatOf(3, c));
  if (step === 4) HATS.homburg(top, 16, 5, -1, hatOf(4, c));
  const [a, b] = two([11, 18], 3, step, c);
  return { a, b, back, l, top, eyes: { x: [10, 19], y: 3 },
    left: arm("l", 8, 12, step, c), right: arm("r", 23, 12, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- AI21 Labs: the coiled snake, no arms, everything with the tail ------------------------------------------- */

const SNAKE = {
  body: "#db4fa3", hi: "#f5b5d8", lo: "#8f2a69",
  wear: [["#2f8a9a", "#6fbcc7", "#fbe6b8"], ["#25405e", "#54749a", "#6fbcc7"], ["#4d2c58", "#8c62a0", "#fbe6b8"], evening("#f5b5d8", "#8f2a69")],
};

function snake(step) {
  const c = SNAKE, l = new Layer(), top = new Layer(), a = new Layer(), b = new Layer(), right = new Layer();
  a.rows(18, [12, 13, 13, 13, 13, 12], c.body, 15).rows(18, [12], c.hi, 15).rows(23, [12], c.lo, 15);
  b.box(12, 8, 8, 5, c.body).rows(12, [9, 10, 10, 10, 10, 9], c.body, 15).rows(17, [9], c.lo, 15).rows(12, [9], c.hi, 15);
  for (const x of [5, 13, 21]) a.box(x, 20, 3, 2, c.hi);
  for (const x of [7, 21]) b.box(x, 14, 2, 2, c.hi);
  l.box(11, 7, 10, 8, c.body).box(11, 14, 10, 1, c.lo);
  if (step === 1) { l.box(10, 8, 12, 8, c.body); dress(l, 1, { c, y: 9, end: 15, half: 6, strap: false }); for (let i = 0; i < 6; i++) l.box(11 + i * 2, 9 + i, 2, 1, LEATHER_HI).box(11 + i * 2, 10 + i, 2, 1, LEATHER_LO); satchel(l, 20, 14); l.box(12, 9, 8, 1, WHITE).box(12, 10, 2, 1, WHITE); }
  if (step === 2) { l.box(9, 8, 14, 8, c.body); dress(l, 2, { c, y: 9, end: 15, half: 7 }); }
  if (step === 3) { // one closed mantle, falling over the upper coil
    const [m, h, k] = c.wear[2];
    l.rows(9, [6, 7, 8, 9, 10, 11, 11, 12, 12], m).rows(18, [12], h);
    [5, 4, 3, 2].forEach((w, i) => l.box(15 - w, 9 + i, w * 2 + 2, 1, h).box(17 - w, 9 + i, w * 2 - 2, 1, k));
    l.box(12, 8, 8, 2, k).box(15, 13, 1, 5, INK).box(17, 14, 1, 1, GOLD).box(17, 16, 1, 1, GOLD).box(9, 13, 1, 5, h).box(22, 13, 1, 5, h);
  }
  if (step === 4) { // evening dress without sleeves, its tails lie on the coil
    l.box(9, 8, 14, 9, c.body); dress(l, 4, { c, y: 9, end: 16, half: 7, legs: false });
    l.box(8, 13, 3, 5, NIGHT).box(21, 13, 3, 5, NIGHT).box(8, 18, 2, 1, GOLD).box(22, 18, 2, 1, GOLD).box(12, 16, 8, 1, INK);
  }
  l.rows(-1, [6, 7, 8, 8, 8, 8, 8, 8, 7, 5], c.body).rows(-1, [6], c.hi).rows(8, [5], c.lo).box(14, 6, 1, 1, c.lo).box(17, 6, 1, 1, c.lo);
  if (step === 4) glasses(l, 3, "#6d2152", "#fdeaf5");
  if (step === 1) HATS.cap(top, 16, 5, -1, hatOf(1, c));
  if (step === 3) HATS.fedora(top, 16, 5, -1, hatOf(3, c));
  if (step === 4) HATS.tapered(top, 16, 5, -1, hatOf(4, c));
  // the tail is its only hand
  right.box(26, 18, 3, 4, c.body).box(27, 12, 2, 7, c.body).box(28, 12, 1, 9, c.lo).box(27, 14, 2, 1, c.hi).box(27, 17, 2, 1, c.hi);
  if (step === 0 || step === 3) right.box(27, 10, 3, 2, c.body).box(29, 8, 2, 3, c.body).box(29, 8, 2, 1, c.hi);
  if (step === 1) right.box(29, 3, 2, 8, "#f0c98a").box(29, 3, 2, 1, INK).box(29, 4, 2, 1, "#f7e3c0").box(29, 10, 2, 1, c.wear[0][0]).box(27, 9, 5, 2, c.body).box(27, 9, 5, 1, c.hi).box(27, 11, 2, 1, c.body);
  if (step === 2) { HELD.briefcase(right, 25, 11); right.box(26, 8, 2, 4, c.body).box(27, 8, 3, 2, c.body).box(27, 8, 3, 1, c.hi).box(28, 10, 2, 2, c.body).box(26, 17, 3, 3, c.body); }
  if (step === 4) { HELD.cane(right, 30, 7); right.box(28, 11, 4, 2, c.body).box(28, 11, 4, 1, c.hi).box(27, 12, 2, 2, c.body).box(28, 13, 4, 1, GOLD); }
  return { a, b, l, top, left: new Layer(), right, eyes: { x: [10, 19], y: 3 } };
}

/* --- NVIDIA: the graphics card with a fan in its belly ------------------------------------------------------------- */

const CARD = {
  body: "#6f7d2a", hi: "#a3b355", lo: "#3e4716", foot: "#d8c48a",
  wear: [["#5a86a8", "#93b8d2", "#f3e3bb"], ["#465064", "#7c88a2", "#b9c7dd"], ["#6b2a3e", "#a55a70", "#f3e3bb"], evening("#a3b355", WHITE)],
};

function card(step) {
  const c = CARD, l = new Layer(), top = new Layer();
  // a straight slab: hard edges, one corner cut above, the opposite one below
  l.box(6, 1, 20, 19, c.body).box(6, 1, 20, 1, c.hi).box(6, 19, 20, 1, c.lo).box(25, 2, 1, 17, c.lo);
  const shape = l.shape();
  if (step) {
    const [m, h, k] = cloth(c, step), on = (...a) => l.box(...a, shape);
    on(6, 10, 20, 10, m);
    if (step === 1) { l.box(12, 10, 8, 1, WHITE).box(12, 11, 2, 1, WHITE).box(18, 11, 2, 1, WHITE).box(6, 19, 20, 1, k).box(7, 10, 2, 6, LEATHER_HI).box(8, 10, 1, 6, LEATHER_LO); }
    if (step === 2) { [5, 4].forEach((w, i) => l.box(15 - w, 10 + i, w * 2 + 2, 1, h).box(16 - w, 10 + i, w * 2, 1, WHITE)); l.box(14, 10, 4, 1, k).box(15, 11, 2, 2, k).box(6, 19, 20, 1, INK); }
    if (step === 3) { l.box(5, 17, 22, 4, m).box(5, 21, 22, 1, h).box(11, 9, 10, 2, k).box(9, 10, 2, 11, h).box(21, 10, 2, 11, h); }
    if (step === 4) { l.box(10, 10, 12, 9, WHITE).box(9, 10, 1, 9, h).box(22, 10, 1, 9, h).box(13, 10, 6, 3, m); l.box(12, 10, 3, 3, WHITE).box(17, 10, 3, 3, WHITE).box(15, 11, 2, 1, SHIRT).box(12, 13, 8, 1, NIGHT).box(9, 19, 14, 2, INK).box(6, 19, 3, 3, m).box(23, 19, 3, 3, m).box(6, 21, 3, 1, GOLD).box(23, 21, 3, 1, GOLD); }
  }
  l.box(25, 1, 1, 17, "#b3bcc8").box(25, 0, 3, 1, "#d5dbe3").box(27, 1, 1, 1, "#b3bcc8"); // the metal bracket of the card
  // both cuts stay visible in every outfit
  for (let i = 0; i < 4; i++) { l.box(6, 1 + i, 4 - i, 1, null); l.box(10 - i, 1 + i, 1, 1, c.hi); }
  if (step < 3) for (let i = 0; i < 3; i++) { l.box(23 + i, 19 - i, 3 - i, 1, null); }
  for (const [at, colour] of [...l.px]) if (!colour) l.px.delete(at);
  // the fan: four straight blades, quiet colours
  l.box(12, 13, 8, 6, "#35443a").box(13, 12, 6, 8, "#35443a");
  l.box(15, 13, 2, 6, "#8d9a72").box(13, 15, 6, 2, "#8d9a72").box(15, 15, 2, 2, "#35443a");
  if (step === 4) l.box(13, 12, 6, 1, NIGHT);
  if (step === 1) { satchel(l, 5, 15); HATS.cap(top, 17, 5, 1, hatOf(1, c)); }
  if (step === 3) HATS.fedora(top, 17, 5, 1, hatOf(3, c));
  if (step === 4) HATS.flared(top, 16, 5, 1, hatOf(4, c));
  // feet like the teeth of a connector
  const foot = (x) => {
    const g = new Layer().box(x, 14, 6, 7, step === 2 ? cloth(c, 2)[0] : step === 4 ? INK : c.body);
    g.box(x, 21, 6, 3, c.foot).box(x + 1, 21, 1, 2, "#9c8750").box(x + 4, 21, 1, 2, "#9c8750");
    return g.box(x, 20, 6, 1, "#3e4716");
  };
  return { a: foot(8), b: foot(18), l, top, eyes: { x: [11, 19], y: 5 },
    left: arm("l", 5, 11, step, c, {}), right: arm("r", 26, 11, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Moonshot Kimi: the half moon --------------------------------------------------------------------------------------- */

const MOON = {
  body: "#c3cbe6", hi: "#e6eaf7", lo: "#8b95bd", dark: "#46507a",
  wear: [["#4f8fa8", "#8cc0d3", "#fbe6b8"], ["#3f4760", "#6f7a9c", "#d99ab0"], ["#7a4560", "#b07f98", "#f3e3bb"], evening("#c3cbe6", "#7a4560")],
};

function moon(step) {
  const c = MOON, l = new Layer(), top = new Layer();
  l.rows(0, [5, 7, 9, 10, 10, ...n(9, 11), 10, 10, 9, 8, 6], c.body).edge(c.hi, c.lo);
  for (const at of l.shape()) if (at % 64 >= 16) l.px.set(at, c.dark);
  l.box(16, 0, 5, 1, "#6f7aa8").box(21, 1, 2, 1, "#6f7aa8").box(23, 2, 2, 1, "#6f7aa8").box(8, 4, 3, 2, "#a7b1d3").box(6, 9, 2, 2, "#a7b1d3").box(22, 4, 2, 2, "#38406a").box(24, 9, 2, 1, "#38406a");
  dress(l, step, { c, y: 12, end: 18, half: 10 });
  // a tiny flag, planted on the top edge
  const flag = step === 4 ? [GOLD, GOLD_LO] : ["#f0b08c", "#c57f5c"];
  l.box(23, -6, 1, 9, INK).box(24, -6, 5, 3, flag[0]).box(24, -4, 5, 1, flag[1]).box(22, 2, 3, 1, "#8b95bd");
  if (step === 1) HATS.cap(top, 13, 5, 0, hatOf(1, c));
  if (step === 3) HATS.bowler(top, 13, 5, 0, hatOf(3, c));
  if (step === 4) HATS.topper(top, 13, 5, 0, hatOf(4, c), 5);
  const [a, b] = two([10, 19], 3, step, c);
  // the dark side has already dozed off
  return { a, b, l, top, eyes: { x: [9, 18], y: 6, w2: 5, lid: 2, fill: EYE, fill2: "#f3ecd2" },
    left: arm("l", 5, 13, step, c, { held: step === 4 && "cane" }), right: arm("r", 26, 13, step, { ...c, body: c.dark, lo: "#38406a" }, { held: step === 2 && "briefcase" }) };
}

/* --- MiniMax: the quick snail -------------------------------------------------------------------------------------------- */

const SNAIL = {
  body: "#f0b3cb", hi: "#fbd9e6", lo: "#c57f9d", shell: "#8a5a78", shellHi: "#b98aa6", shellLo: "#5f3a52",
  wear: [["#3f93a3", "#7fc3cd", "#fbe6b8"], ["#3c3350", "#6d6289", "#a3486f"], ["#5b2f58", "#9a6596", "#f3e3bb"], evening("#f0b3cb", "#a3486f")],
};

function snail(step) {
  const c = SNAIL, l = new Layer(), top = new Layer(), a = new Layer(), b = new Layer(), right = new Layer();
  // a smooth foot in two halves that ripple when it hurries
  a.box(4, 15, 12, 6, c.body).box(4, 20, 13, 3, c.body).box(2, 22, 15, 2, c.body).box(2, 23, 15, 1, c.lo);
  b.box(17, 14, 10, 5, c.body).box(16, 18, 12, 5, c.body).box(16, 22, 13, 2, c.body).box(16, 23, 13, 1, c.lo);
  l.box(4, 19, 24, 3, c.body).box(17, 8, 10, 12, c.body).box(17, 21, 11, 1, c.body);
  const [m, h, k] = step ? cloth(c, step) : [];
  if (step) {
    const front = new Layer().box(16, 11, 12, 10, c.body);
    if (step === 1) { dress(front, 1, { c, y: 11, end: 19, half: 6, cx: 22, strap: false }); }
    if (step === 2) { dress(front, 2, { c, y: 11, end: 19, half: 6, cx: 22 }); }
    if (step === 3) { l.box(3, 18, 14, 4, m).box(3, 21, 14, 1, h); dress(front, 3, { c, y: 11, end: 19, half: 6, cx: 22, hem: 21 }); }
    if (step === 4) { l.box(3, 18, 14, 3, m).box(1, 20, 6, 2, m).box(1, 21, 6, 1, GOLD); dress(front, 4, { c, y: 11, end: 19, half: 6, cx: 22, legs: false }); front.box(17, 19, 10, 1, INK).box(16, 20, 12, 1, c.body); }
    for (const [at, colour] of front.px) l.px.set(at, colour);
  }
  // the shell, round and high, with one spiral
  const s = new Layer().rows(2, [4, 6, 7, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 7, 6, 4], c.shell, 8).edge(c.shellHi, c.shellLo);
  const line = step === 4 ? GOLD : c.shellHi;
  s.box(3, 5, 10, 1, line).box(12, 6, 1, 9, line).box(4, 14, 8, 1, line).box(3, 8, 1, 7, line).box(4, 8, 6, 1, line).box(9, 9, 1, 3, line).box(6, 11, 3, 1, line);
  for (const [at, colour] of s.px) l.px.set(at, colour);
  if (step === 1) { for (let i = 0; i < 6; i++) l.box(2 + i * 2, 5 + i * 1, 2, 2, i % 2 ? LEATHER : LEATHER_HI); satchel(l, 10, 11); }
  // eyes on stalks, close enough to share one hat
  l.box(18, 4, 2, 5, c.body).box(25, 4, 2, 5, c.body).box(18, 4, 1, 5, c.hi).box(25, 4, 1, 5, c.hi).box(17, 8, 10, 1, c.hi);
  for (const x of [16, 23]) l.box(x + 1, -1, 4, 6, c.body).box(x, 0, 6, 4, c.body).box(x + 1, -1, 4, 1, c.hi);
  l.box(20, 10, 4, 1, c.lo);
  if (step === 1) HATS.cap(top, 21, 5, -2, hatOf(1, c));
  if (step === 3) HATS.fedora(top, 22, 5, -2, hatOf(3, c));
  if (step === 4) HATS.topper(top, 22, 4, -2, hatOf(4, c), 5);
  right.box(27, 13, 4, 3, c.body).box(27, 15, 4, 1, c.lo);
  if (step) right.box(27, 13, 2, 3, m).box(29, 13, 1, 3, [h, SHIRT, h, GOLD][step - 1]);
  if (step === 2) HELD.briefcase(right, 25, 15);
  if (step === 4) HELD.cane(right, 30, 12);
  // little dashes of speed behind it
  const back = new Layer().box(0, 20, 2, 1, c.lo).box(0, 18, 1, 1, c.lo);
  return { a, b, back, l, top, left: new Layer(), right, eyes: { x: [17, 24], y: 1 } };
}

/* --- Z.AI GLM: the map that never folds back the same way -------------------------------------------------------------------- */

const MAP = {
  body: "#8b98a8", hi: "#b9c3ce", lo: "#5a6675", fold: "#73808f",
  wear: [["#7360b0", "#a595d8", "#fbe6b8"], ["#2c3a5c", "#5d6f98", "#8fc3dd"], ["#1f6470", "#5c9fa8", "#f3e3bb"], evening("#5c9fa8", "#1f6470")],
};

function map(step) {
  const c = MAP, l = new Layer(), top = new Layer(), back = new Layer();
  // four panels: the top edge runs down, up, down, up; every second panel is in shadow
  const rim = step === 4 ? GOLD : c.lo, paper = ["#d9e0e6", "#a9b5c1"];
  const high = (x) => Math.floor([7 - (x % 8), x % 8][Math.floor(x / 8) % 2] / 2); // the zigzag, 0 to 3 rows
  for (let x = 0; x < 32; x++) {
    const outer = x < 8 || x > 23, lift = 3 - high(x), low = outer ? 16 + lift : 18, tone = Math.floor(x / 8) % 2;
    (outer ? back : l).box(x, lift, 1, low - lift + 1, outer ? paper[tone] : [c.hi, c.fold][tone]).box(x, lift, 1, 1, rim).box(x, low, 1, 1, rim);
  }
  back.box(0, 3, 1, 14, rim).box(31, 1, 1, 14, rim);
  // a lake that runs over the fold, and one path to a cross
  back.art(1, 10, ["wwwwwww", "wwwwwww", ".wwwwww", "...wwww"], { w: "#6fa9c9" });
  back.art(1, 4, ["..p....", "....pp."], { p: "#7a4a8c" });
  back.art(24, 4, ["pp....", "...p..", "......", "..x.x.", "...x..", "..x.x."], { p: "#7a4a8c", x: "#7a4a8c" });
  dress(l, step, { c, y: 12, end: 18, half: 8, bag: 19 });
  if (step === 4) glasses(l, 6, "#2f7f8b", "#eef2f5");
  if (step === 1) HATS.cap(top, 16, 5, 1, hatOf(1, c));
  if (step === 3) HATS.beret(top, 17, 5, 1, hatOf(3, c));
  if (step === 4) HATS.topper(top, 16, 4, 1, hatOf(4, c), 7);
  const [a, b] = two([10, 19], 3, step, c);
  return { a, b, back, l, top, eyes: { x: [10, 19], y: 6 },
    left: arm("l", 7, 14, step, c), right: arm("r", 24, 14, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- Writer: the ink drop ------------------------------------------------------------------------------------------------------ */

const DROP = {
  body: "#8a2f75", hi: "#b95ba4", lo: "#5a1c4c", leaf: "#a5dcc4", leafLo: "#5fa78c",
  wear: [["#5aa3a0", "#97cfca", "#fbe6b8"], ["#39394a", "#6b6b85", "#a5dcc4"], ["#8272b4", "#b9aee0", "#f3e9cf"], evening("#cdb8e8", "#8a2f75")],
};

function drop(step) {
  const c = DROP, l = new Layer(), top = new Layer();
  l.rows(-7, [1, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 11, 11, 11, 11, 11, 11, 11, 11, 11, 10, 10, 9, 7], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 12, end: 18, half: 10 });
  l.box(12, 0, 1, 2, "#e2a3d3").box(11, 2, 1, 2, "#e2a3d3").box(10, 4, 1, 1, "#e2a3d3"); // one reflection on wet ink
  // a palm tuft on the point: the crown in every outfit
  const [f, d] = step === 4 ? [GOLD, GOLD_LO] : [c.leaf, c.leafLo];
  top.box(15, -9, 2, 2, d).box(12, -10, 8, 1, f).box(11, -9, 2, 1, f).box(19, -9, 2, 1, f).box(14, -11, 1, 1, f).box(17, -11, 1, 1, f).box(11, -8, 1, 1, d).box(20, -8, 1, 1, d);
  if (step === 4) { top.box(12, -10, 8, 1, c.leaf).box(14, -11, 1, 1, c.leaf).box(17, -11, 1, 1, c.leaf).box(13, -6, 6, 1, GOLD).box(13, -5, 6, 1, GOLD_LO); }
  if (step === 1) HATS.cap(top, 21, 4, 1, hatOf(1, c));
  if (step === 3) { const [m, h, k] = c.wear[2]; top.box(23, -5, 1, 1, m).box(20, -4, 6, 1, h).box(18, -3, 10, 1, h).box(18, -2, 11, 2, m).box(19, 0, 9, 1, m).box(19, 1, 8, 1, k); }
  if (step === 4) glasses(l, 6, "#4a1740", "#f6e4f1");
  const [a, b] = two([10, 18], 4, step, c);
  return { a, b, l, top, eyes: { x: [10, 19], y: 6, fill: step === 4 ? EYE : "#fdf0f8" },
    left: arm("l", 5, 13, step, c, { held: step === 1 && "book" }), right: arm("r", 26, 13, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- any other company: a plain block on two legs ------------------------------------------------------------------------------- */

const PLAIN = {
  body: "#b0a088", hi: "#d3c6b1", lo: "#786a52",
  wear: [["#5f7f8c", "#93b0ba", "#f3e3bb"], ["#454b5c", "#757d94", "#c7a46c"], ["#3a5a64", "#7499a2", "#f3e3bb"], evening("#93b0ba", "#3a5a64")],
};

function plain(step) {
  const c = PLAIN, l = new Layer(), top = new Layer();
  l.rows(1, [7, 8, ...n(16, 9)], c.body).edge(c.hi, c.lo);
  dress(l, step, { c, y: 12, end: 18, half: 9 });
  if (step === 4) glasses(l, 6, "#4a4030", "#f6f0e4");
  if (step === 1) HATS.cap(top, 16, 6, 1, hatOf(1, c));
  if (step === 3) HATS.fedora(top, 16, 5, 1, hatOf(3, c));
  if (step === 4) HATS.dome(top, 16, 5, 1, hatOf(4, c));
  const [a, b] = two([10, 19], 3, step, c);
  return { a, b, l, top, eyes: { x: [10, 19], y: 6 },
    left: arm("l", 6, 13, step, c, { held: step === 1 && "book" }), right: arm("r", 25, 13, step, c, { held: { 2: "briefcase", 4: "cane" }[step] }) };
}

/* --- what the page uses --------------------------------------------------------------------- */

const DRAWN = {
  anthropicB: [sheet, CLAUDE], openai: [bubble, BUBBLE], mistral: [gust, GUST], metaB: [letterbox, LETTERBOX], deepseek: [fish, FISH],
  amazon: [parcel, PARCEL], "google-gemma": [stone, GEMMA], qwen: [dome, DOME], cohere: [tortoise, TORTOISE], ai21: [snake, SNAKE],
  nvidia: [card, CARD], moonshot: [moon, MOON], minimax: [snail, SNAIL], zai: [map, MAP], writer: [drop, DROP], other: [plain, PLAIN],
};
export const FIGURES = Object.keys(DRAWN);

// A ghost keeps its shape and outfit, in quiet stone colours. The lighter the colour, the lighter the stone.
const STONES = ["#cbbfab", "#d9cfbd", "#e6ded0", "#eee7da"];
const ghostShade = (c) => (colour) => {
  const own = { [c.body]: 2, [c.hi]: 3, [c.lo]: 1 }[colour];
  if (own) return STONES[own];
  const v = parseInt(colour.slice(1), 16);
  const light = 0.3 * (v >> 16) + 0.59 * ((v >> 8) & 255) + 0.11 * (v & 255);
  return STONES[light < 95 ? 0 : light < 170 ? 1 : 3];
};

// The same drawing is asked for again on every render, so its text is kept.
const drawings = new Map();
function drawing(name, step, eyes, ghost) {
  const id = [name, step, eyes, ghost].join();
  if (!drawings.has(id)) {
    const [figure, c] = DRAWN[name];
    const f = figure(step);
    const shade = ghost ? ghostShade(c) : undefined;
    const g = (part, layer) => `<g class="${part}">${layer.svg(shade)}</g>`;
    drawings.set(id, `${g("leg-a", f.a)}${g("leg-b", f.b)}<g class="body-group">${f.back ? f.back.svg(shade) : ""}${f.l.svg(shade)}${
      drawEyes(eyes, f.eyes, ghost)}${f.top.svg(shade)}${g("arm-l", f.left)}${g("arm-r", f.right)}</g>`);
  }
  return drawings.get(id);
}

// `size` is the width, as in agentSprite. The figure is 40 units high instead of 26: the 14 more are room
// for a hat above the place it takes on the page, so feet, names and click areas stay where they are.
export function characterSprite({ figure = "other", outfit = 0, size = 64, eyes = "square", motion = "idle", ghost = false, seed = "" } = {}) {
  const name = FIGURES.includes(figure) ? figure : "other";
  const step = [1, 2, 3, 4].includes(outfit) ? outfit : 0;
  const look = Object.hasOwn(DOTS, eyes) ? eyes : "square";
  const height = Math.round((size * 40) / 32);
  const el = svg(`<svg class="agent-sprite character" width="${Number(size)}" height="${height}" viewBox="${VIEWBOX}" shape-rendering="crispEdges" aria-hidden="true">${drawing(name, step, look, Boolean(ghost))}</svg>`);
  el.classList.add(...motion.split(" ").filter(Boolean));
  el.style.setProperty("--hat", `${Math.round((size * 26) / 32) - height}px`);
  if (!ghost) keepTime(el, seed);
  return el;
}
