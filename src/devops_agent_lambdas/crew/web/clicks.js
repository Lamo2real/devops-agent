// The sounds of a press: a tap when it works, a low double buzz when it doesn't. One place listens
// for every press on the page, so no button needs its own code. The sound button (fx.js) turns them off.

import * as fx from "./fx.js";

const VOLUME = 0.25; // modest: about as loud as the tunes in fx.js

// w: wave or "noise", f: Hz, d: seconds, g: loudness, at: seconds after the start
const TAPS = {
  "Screen Tap": [{ w: "sine", f: 1200, d: 0.035, g: 0.5 }, { w: "noise", filter: "bandpass", f: 3000, q: 2, d: 0.012, g: 0.3 }],
};
const BUZZES = {
  "Double Buzz": [{ w: "square", f: 150, d: 0.08, g: 0.3 }, { w: "square", f: 150, d: 0.1, g: 0.3, at: 0.11 }],
};

function play(layers, volume) {
  fx.speak((audio) => {
    for (const l of layers) {
      const t = audio.currentTime + 0.01 + (l.at || 0), end = t + l.d;
      const amp = audio.createGain();
      amp.gain.setValueAtTime(0.0001, t);
      amp.gain.exponentialRampToValueAtTime(Math.max(l.g * volume, 0.0002), t + 0.002);
      amp.gain.exponentialRampToValueAtTime(0.0001, end);
      amp.connect(audio.destination);
      let src;
      if (l.w === "noise") {
        const buffer = audio.createBuffer(1, Math.ceil(audio.sampleRate * l.d), audio.sampleRate);
        const data = buffer.getChannelData(0);
        for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
        src = audio.createBufferSource();
        src.buffer = buffer;
        const filter = audio.createBiquadFilter();
        filter.type = l.filter;
        filter.frequency.value = l.f;
        filter.Q.value = l.q;
        src.connect(filter).connect(amp);
      } else {
        src = audio.createOscillator();
        src.type = l.w;
        src.frequency.setValueAtTime(l.f, t);
        src.connect(amp);
      }
      src.start(t);
      src.stop(end);
    }
    return Math.max(...layers.map((l) => (l.at || 0) + l.d));
  });
}

const ONE_FAILURE = 400; // ms: the refused request and the notice about it are one failure
let pending = 0;         // a press whose sound is not decided yet
let failedAt = -Infinity;

const run = (set, name, volume = VOLUME) => play(set[name] || Object.values(set)[0], volume);

export const ClickSounds = {
  click: (name, volume) => run(TAPS, name, volume),
  fail(name, volume) {
    clearTimeout(pending);
    pending = 0;
    if (performance.now() - failedAt < ONE_FAILURE) return;
    failedAt = performance.now();
    run(BUZZES, name, volume);
  },
  clickNames: Object.keys(TAPS),
  failNames: Object.keys(BUZZES),
};

// ------------------------------------------------------------ every press

const CONTROLS = "button, a[href], summary, select, input[type=checkbox], input[type=radio], input[type=file], "
  + "[role=button], [role=tab], [role=menuitem], [role=switch], [role=option], [role=radio], [role=checkbox]";
const OFF = ":disabled, [aria-disabled=true]";
const problems = () => new Set([...document.querySelectorAll(".error-text[role=alert], [aria-invalid=true]")].map((el) => el.textContent || el.id));

// The page answers a press at once, so right after it we know which sound fits: the buzz when a form
// showed a new problem, nothing when the page played a tune of its own, else the tap.
let refused = null; // the problems that were on the screen when a form was sent
function pressed() {
  if (pending) return; // Enter in a form is a press of its button and a submit
  const tunes = fx.played();
  pending = setTimeout(() => {
    pending = 0;
    const before = refused;
    refused = null;
    if (before && [...problems()].some((p) => !before.has(p))) ClickSounds.fail();
    else if (fx.played() === tunes) ClickSounds.click();
  });
}

/** Called once, by app.js. */
export function listen() {
  window.addEventListener("click", (e) => {
    if (!e.isTrusted) return;
    const control = e.target.closest?.(CONTROLS);
    if (control?.matches(OFF)) ClickSounds.fail();
    else if (control) pressed();
  }, true);
  // A browser sends no click for a button that is `disabled`.
  window.addEventListener("pointerup", (e) => {
    if (e.isTrusted && e.button === 0 && e.target.closest?.(CONTROLS)?.matches(":disabled")) ClickSounds.fail();
  }, true);
  window.addEventListener("submit", () => { refused = problems(); pressed(); }, true);
  window.addEventListener("invalid", () => ClickSounds.fail(), true); // the browser itself refuses what was typed
}
