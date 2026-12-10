#!/usr/bin/env python3
"""Build room-dimensions-motion.html from room-dimensions.html.

The film reuses the sheet's own drawing code, so the two never drift apart:
re-run this script after changing the drawing.

    python3 docs/design/build_motion.py

The film page exposes window.renderAt(seconds); ?t=4.5 freezes a frame
(used by render_motion.sh to make the MP4).
"""

from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "room-dimensions.html"
TARGET = HERE / "room-dimensions-motion.html"

src = SOURCE.read_text()
style = src[src.index("<style>") + 7: src.index("</style>")]
code = src[src.index("<script>") + 8: src.index("</script>")]


def swap(old: str, new: str) -> None:
    global code
    assert code.count(old) == 1, old
    code = code.replace(old, new)


# Every element the drawing makes is registered with the current section.
swap("parent.appendChild(e); return e;", "parent.appendChild(e); track(e); return e;")
# One camera group holds the whole sheet.
swap("S = document.getElementById(id); uid++;",
     'S = document.getElementById(id); uid++; S = el("g", { id: "cam" }, S);')
# Sections in drawing order, with their time windows (scene seconds).
swap('begin("s1");', 'section("border", 7.15, 7.7, 0.7); begin("s1");')
swap("/* ---- notes, top-left ---- */", 'section("notes", 7.3, 8.2, 0.3);')
swap("/* ---- plan view: layout at 0.55:1 ---- */", 'section("plan", 0.05, 4.05, 0.45);')
swap("/* ---- shadow envelope under the notes ---- */", 'section("shadow", 7.5, 8.4, 0.4);')
swap("/* ---- exploded layer stack, bottom-left ---- */", 'section("exploded", 6.3, 7.0, 0.35);')
swap("/* ---- bottom row details ---- */", 'section("details", 7.7, 9.0, 0.35);')
swap("/* ---- right column tables ---- */", 'section("tables", 7.9, 9.15, 0.3);')

PRE = r"""
/* ---------------- motion layer: render(t) is a pure function of time --------------- */
const SPEED = 0.85;                       // scene time = real time / SPEED
const END = 11;                           // scene seconds; real length = END * SPEED
const SECTIONS = [];
let CUR = null;
function section(name, start, end, dur) { CUR = { name, start, end, dur, items: [] }; SECTIONS.push(CUR); }
function track(e) {
  if (!CUR || e.closest("defs") || e.id === "cam") return;
  if (e.parentNode && e.parentNode.tagName === "g" && e.parentNode.dataset.morph) return; // driven by its layer
  CUR.items.push(e);
}
"""

POST = r"""
const clamp01 = (v) => Math.max(0, Math.min(1, v));
const lerp = (a, b, p) => a + (b - a) * p;
const eo = (p) => 1 - Math.pow(1 - p, 3);
const eio = (p) => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2);
const FADE = /\b(slot|phantom|env|cl|dim)\b/;
const ITEMS = [], LAYERS = [];

function classify() {
  for (const s of SECTIONS) {
    const n = s.items.length || 1;
    const stagger = Math.max(0, (s.end - s.start - s.dur) / n);
    s.items.forEach((e, i) => {
      const a = s.start + i * stagger;
      if (e.tagName === "g" && /matrix/.test(e.getAttribute("transform") || "")) {
        const iso = e.getAttribute("transform").match(/-?[\d.]+/g).map(Number);
        LAYERS.push({ e, iso, i: LAYERS.length });
        return;
      }
      const cls = e.getAttribute("class") || "";
      const solid = e.tagName !== "text" && !FADE.test(cls) && !(e.tagName === "circle" && e.getAttribute("fill") === "#000")
        && (e.getAttribute("stroke") || /\b(obj|objf|ext|lead|hug|inset|nbx)\b/.test(cls));
      if (solid) e.setAttribute("pathLength", "1");
      ITEMS.push({ e, a, dur: s.dur, kind: solid ? "draw" : "fade", last: "" });
    });
  }
  // Layers start flat on the plan (plan view: origin 480,100, 720 x 450) and lift to the stack.
  for (const L of LAYERS) {
    L.flat = [720 / 150, 0, 0, 450 / 90, 480, 100 + 450];
    L.kids = [...L.e.querySelectorAll("rect")];
    L.show = 4.25 + L.i * 0.05;
    L.lift = 4.5 + L.i * 0.1;
  }
}

const CAM = [
  { t: 0.0, cx: 560, cy: 138, z: 4.4 },   // close-up: header bar of the plan
  { t: 2.3, cx: 575, cy: 150, z: 4.2 },
  { t: 4.2, cx: 840, cy: 330, z: 1.7 },   // the whole plan
  { t: 4.7, cx: 830, cy: 360, z: 1.65 },
  { t: 5.9, cx: 250, cy: 880, z: 2.0 },   // the exploded stack
  { t: 7.2, cx: 260, cy: 870, z: 1.9 },
  { t: 9.2, cx: 850, cy: 530, z: 1.0 },   // the full sheet
  { t: END, cx: 850, cy: 530, z: 0.988 },
];
function camera(T) {
  let k = CAM.findIndex((c) => c.t > T);
  if (k <= 0) k = k === 0 ? 1 : CAM.length - 1;
  const A = CAM[k - 1], B = CAM[k], p = eio(clamp01((T - A.t) / (B.t - A.t)));
  const z = Math.exp(lerp(Math.log(A.z), Math.log(B.z), p));
  const cx = lerp(A.cx, B.cx, p), cy = lerp(A.cy, B.cy, p);
  document.getElementById("cam").setAttribute("transform", `translate(${(850 - cx * z).toFixed(2)} ${(530 - cy * z).toFixed(2)}) scale(${z.toFixed(4)})`);
}

const q = (v) => Math.round(v * 400) / 400;
function render(t) {
  const T = Math.min(END, t / SPEED);
  camera(T);
  for (const it of ITEMS) {
    const p = clamp01((T - it.a) / it.dur);
    let key;
    if (it.kind === "draw") {
      const d = q(eio(p)), fill = q(clamp01((d - 0.55) / 0.45));
      key = `${d}|${fill}`;
      if (key === it.last) continue;
      it.e.style.opacity = d > 0 ? 1 : 0;
      it.e.style.strokeDasharray = "1 2";
      it.e.style.strokeDashoffset = 1 - d;
      it.e.style.fillOpacity = fill;
    } else {
      const o = q(eo(p));
      key = `${o}`;
      if (key === it.last) continue;
      it.e.style.opacity = o;
    }
    it.last = key;
  }
  for (const L of LAYERS) {
    const show = eo(clamp01((T - L.show) / 0.3));
    const p = eio(clamp01((T - L.lift) / 1.6));
    const m = L.flat.map((v, j) => lerp(v, L.iso[j], p));
    L.e.setAttribute("transform", `matrix(${m.map((v) => v.toFixed(3)).join(" ")})`);
    L.e.style.opacity = show;
    const fill = clamp01((T - (L.lift + 0.55)) / 0.7);   // strokes first, fills after
    for (const r of L.kids) r.style.fillOpacity = fill;
  }
}

classify();
window.renderAt = render;
const fixed = new URLSearchParams(location.search).get("t");
if (fixed !== null) render(Number(fixed));
else if (matchMedia("(prefers-reduced-motion: reduce)").matches) render(END * SPEED);
else {
  let t0 = performance.now();
  const total = END * SPEED + 1.5;          // hold the last frame, then loop
  const tick = (now) => { render(((now - t0) / 1000) % total); requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}
"""

# The exploded layer groups must be marked before their children are created.
code = code.replace(
    "const g = el(\"g\", { transform: `matrix(.94 .17 -.34 .47 ${g0 + 30} ${base - z})` });",
    "const g = el(\"g\", { transform: `matrix(.94 .17 -.34 .47 ${g0 + 30} ${base - z})`, \"data-morph\": 1 });",
)
assert 'data-morph' in code

page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>UI-ROOM-001 · Room layout · Motion</title>
<!-- Generated by build_motion.py from room-dimensions.html. Do not edit by hand. -->
<style>{style}
  html, body {{ margin: 0; padding: 0; height: 100%; background: #fff; overflow: hidden; }}
  svg.film {{ width: 100vw; height: 100vh; display: block; }}
</style>
</head>
<body>
<svg id="s1" class="film" viewBox="-100 0 1900 1060" preserveAspectRatio="xMidYMid meet" role="img"
     aria-label="Motion film of the room layout dimensional drawing"></svg>
<script>{PRE}
{code}
{POST}</script>
</body>
</html>
"""
TARGET.write_text(page)
print(f"wrote {TARGET.name}")
