// Dictate and Talk in Help's panel: the buttons, the language, the notice before the first use, and the bar
// that takes the place of the message box while talking. help_voice.js does the listening and speaking,
// help.js the conversation; this file only connects and draws them.

import { VOICE_SAYS } from "./copy.js";
import { h, svg, ICON } from "./dom.js";
import { createVoice, putWords } from "./help_voice.js";
import { addPart, askAloud, panel, stopAnswer } from "./help.js";
import { api } from "./ui.js";

const MICROPHONE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
const CAN_INTERRUPT = ["thinking", "speaking", "echo"];

let swap = null;    // the words just dictated: changes between the cleaned and the exact ones
let exact = false;  // the exact ones are in the box now
let job = null;     // a dictation, until its words are in the box
let again = null;   // what was pressed before the notice came
let heard = "";     // the words of the moment
let quiet = true;   // the last state needs no words any more
let can = { filled: false, going: false, spent: false };

const voice = createVoice({
  config: () => panel.data()?.voice,
  api,
  // Taken back in the panel (a file that failed, "Don't send"): the talk goes on.
  ask: (question) => askAloud(question).catch((e) => { if (e.quiet) voice.interrupt(); throw e; }),
  stopAnswer,
  onstate(state) {
    if (state.unsent) panel.setDraft([panel.box.value.trim(), state.unsent].filter(Boolean).join(" "));
    quiet = state.name === "idle" || state.name === "budget"; // the panel says that one, with the time
    if (state.name === "budget") panel.spent();
    draw();
  },
  onwords({ settled, loose }) {
    heard = `${settled} ${loose}`.trim();
    $words.replaceChildren(h("span", null, settled), " ", h("i", null, loose));
    $words.hidden = !heard;
  },
  onlevel(level) { $level.style.transform = `scaleX(${level.toFixed(2)})`; },
});

const button = (label, onclick, attrs = {}) => h("button", { class: "btn small", type: "button", onclick, ...attrs }, label);

const $dictate = h("button", { class: "btn help-dictate", type: "button", "data-keep": "help-dictate", onclick: () => dictate() });
const $talk = h("button", { class: "btn help-talk", type: "button", "data-keep": "help-talk", onclick: () => { if ($talk.getAttribute("aria-disabled") !== "true") talk(); } }, "Talk");
const $mute = button("Mute", () => { voice.mute(); draw(); }, { class: "btn help-mute", "data-keep": "help-mute" });
const $end = button("Stop talking", () => voice.stop(), { class: "btn help-end", "data-keep": "help-end" });
const $tools = h("div", { class: "help-voice-tools" }, $dictate, $talk, $mute, $end);

const $level = h("i");
const $meter = h("div", { class: "help-level", "aria-hidden": "true" }, $level);
const $state = h("p", { class: "help-voice-state", role: "status" });
const $words = h("p", { class: "help-heard", dir: "auto", hidden: true });
const $interrupt = button("Interrupt", () => voice.interrupt(), { "data-keep": "help-interrupt" });
const $agree = h("div", { class: "button-row" }, button("Go on", () => { voice.accept(); again?.(); }, { class: "btn go small", "data-keep": "help-voice-yes" }), button("Not now", dismiss, { "data-keep": "help-voice-no" }));
// "Tap to interrupt": the whole bar takes the tap. The button does the same, for the keyboard.
const $bar = h("div", { class: "help-voice", role: "group", "aria-label": "Voice", onclick: (e) => { if (!e.target.closest("button")) voice.interrupt(); } },
  h("div", { class: "help-voice-row" }, $state, $interrupt), $meter, $words, $agree);

const $language = h("select", { class: "input help-language", "aria-label": "The language you speak", "data-keep": "help-language", onchange: () => { voice.setLanguage($language.value); draw(); } });
const $swap = h("button", { class: "link-btn", type: "button", "data-keep": "help-swap", onclick: () => {
  const now = swap?.swap();
  if (!now) swap = null; // edited since: there is nothing to change back
  exact = now === "exact";
  draw();
} });
const $under = h("div", { class: "help-voice-under" }, h("label", { class: "help-speak" }, h("span", null, "I speak"), $language), $swap);

function dictate() {
  if (voice.state.mode === "dictate") { voice.stop(); return job; }
  if ($dictate.getAttribute("aria-disabled") === "true") return null;
  again = dictate;
  swap = null;
  job = voice.dictate().then((words) => {
    if (words) {
      const put = putWords(panel.box, words);
      swap = words.changed ? put : null;
      exact = false;
      panel.focus();
    }
    job = null;
    draw();
  });
  return job;
}

function talk() {
  again = talk;
  swap = null;
  voice.talk();
}

function dismiss() {
  again = null;
  quiet = true;
  draw();
  panel.focus();
}

let shown = ""; // the mode that is drawn
function draw() {
  const { mode, name, text } = voice.state, here = Boolean(voice.ready);
  const talking = mode === "talk", asks = name === "notice" && !quiet;
  const words = quiet ? "" : name === "speaking" && voice.muted ? VOICE_SAYS.speakingMuted : text;
  panel.foot.classList.toggle("talking", talking);
  panel.foot.classList.toggle("dictating", mode === "dictate");
  panel.foot.classList.toggle("has-voice", here);
  $bar.hidden = !words;
  $bar.classList.toggle("over", !mode);
  if ($state.textContent !== words) $state.textContent = words;
  $meter.hidden = !mode || !["listening", "speaking", "echo", "thinking"].includes(name);
  if (!mode) { heard = ""; $words.hidden = true; }
  $agree.hidden = !asks;
  const pressed = document.activeElement === $interrupt;
  $interrupt.hidden = !talking || !CAN_INTERRUPT.includes(name);
  $dictate.hidden = !here || talking;
  $talk.hidden = !here || Boolean(mode);
  $mute.hidden = $end.hidden = !talking;
  $mute.textContent = voice.muted ? "Unmute" : "Mute";
  const writing = mode === "dictate";
  if ($dictate.dataset.on !== String(writing)) {
    $dictate.dataset.on = String(writing);
    $dictate.replaceChildren(svg(writing ? ICON.check : MICROPHONE), h("span", null, writing ? "Done" : "Dictate"));
  }
  $dictate.setAttribute("aria-disabled", String(!writing && can.spent));
  $talk.setAttribute("aria-disabled", String(can.going || can.spent));
  $under.hidden = !here;
  $swap.hidden = !swap;
  $swap.textContent = exact ? "Take out the filler words again" : "Show what I said";
  if (here && $language.length !== voice.languages.length) $language.replaceChildren(...voice.languages.map((l) => h("option", { value: l.id }, l.label)));
  if (here && $language.value !== voice.language.id) $language.value = voice.language.id;
  if (pressed && $interrupt.hidden && talking) $end.focus({ preventScroll: true });
  if (shown === mode) return;
  const before = shown;
  shown = mode;
  panel.changed();
  // The button that was pressed is gone: the focus goes to what took its place.
  if (talking) $end.focus({ preventScroll: true });
  else if (before === "talk" && panel.foot.offsetParent) panel.focus();
}

addPart({
  tools: $tools, above: $bar, under: $under,
  drawn(now) {
    can = now;
    if (now.filled === false && !voice.state.mode) swap = null;
    if (now.going && !voice.state.mode) quiet = true;
    draw();
  },
  lines(all) {
    const last = all.at(-1);
    if (last && last.role !== "person") voice.answer(last);
    if (voice.state.mode && (!panel.data()?.voice || panel.data().state !== "on")) voice.stop(); // Help stopped working, or was switched off
  },
  active: () => voice.state.mode === "talk",
  listening: () => Boolean(voice.state.mode),
  writing: () => voice.state.mode === "dictate",
  finish: async () => { if (voice.state.mode === "dictate") await dictate(); },
  away() { if (voice.state.mode) voice.stop(); },
  escape() {
    if (voice.state.mode) voice.stop();
    else if (voice.state.name === "notice" && !quiet) dismiss();
    else return false;
    return true;
  },
  reset() { swap = again = job = null; voice.reset(); quiet = true; draw(); },
});
draw();
