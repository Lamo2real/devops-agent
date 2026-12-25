// Crew Room: add agents, choose what they can do, drag them onto projects, start
// them and chat with them. No framework, no build step: the Lambda serves these
// files as they are. Leaf modules: dom, sprite, copy, rules, markdown, auth, fx, qr; ui is what
// all screens share. This file holds the room itself (state, rendering, drag and drop, dialogs)
// and shows the other screens: cases, alarms, setup (with servicenow) and history. getapp is the dialog
// "Get the app"; what it knows about devices is in device.

import { qrSvg } from "./qr.js";
import * as fx from "./fx.js";
import { h, svg, ICON } from "./dom.js";
import { agentSprite } from "./sprite.js";
import { ACTS, actsLabel, MODEL_SAYS, plain } from "./copy.js";
import * as rules from "./rules.js";
import { renderMarkdownLite } from "./markdown.js";
import { callApi, config, session, borrowSession, cognito, joinTabs, sendResetCode, resetPassword, tellSignedOut } from "./auth.js";
import { api, askAbout, copyRow, drawerBack, focusOn, go, keepFocus, keepFocusHere, modal, refreshTimes, report, shell, stateCard, toast, touchScreen } from "./ui.js";
import * as cases from "./cases.js";
import * as alarms from "./alarms.js";
import * as setup from "./setup.js";
import * as sees from "./sees.js";
import * as history from "./history.js";
import * as channels from "./channels.js";
import * as policy from "./policy.js";
import * as getapp from "./getapp.js";
import * as help from "./help.js";
import * as models from "./models.js";
import { ClickSounds, listen } from "./clicks.js";
import "./help_talk.js"; // Dictate and Talk in the panel

const $app = document.getElementById("app");

const reducedMotion = fx.still;

// Loading shows the room's real geometry, so nothing moves when the board arrives.
function skeleton() {
  const bones = (n, cls) => Array.from({ length: n }, () => h("div", { class: `bone ${cls}` }));
  return h("div", { class: "room skeleton", "aria-busy": "true" },
    h("header", { class: "hud" }, h("div", { class: "bone t" }), h("div", { class: "meters" }, bones(2, "m")), h("div")),
    h("main", { class: "stage", id: "content" },
      h("aside", { class: "barracks frame" }, h("div", { class: "roster" }, bones(2, "card"))),
      h("section", { class: "map" }, h("div", { class: "islands" }, bones(2, "island-bone")))),
    h("p", { class: "sr", role: "status" }, "Opening your Crew Room…"));
}

function showBootError(title, text, retry) {
  $app.replaceChildren(h("main", { class: "boot-error", id: "content" },
    stateCard({ title, text, eyes: "dizzy", tone: "bad", action: h("button", { class: "btn go", onclick: retry }, "Try again") })));
  const card = $app.querySelector(".boot-error .empty-state");
  card.querySelector(".btn").focus();
  // The board did not say whether Help is on, so it is asked by itself.
  if (session.access) help.wake().then(() => { if (card.isConnected) card.append(askAbout({ error: text }) || ""); });
}

// On a touch screen a swipe scrolls the page, so agents are sent with a tap instead of dragged.
const byHand = (drag, tap) => (touchScreen() ? tap : drag);

// ------------------------------------------------------- how an agent looks

const isDeploying = (agent) => state.deploying.has(agent.id) || agent.status === "deploying";

function moodOf(agent) {
  if (!agent) return { eyes: "square", motion: "idle" };
  if (agent.status === "error") return { eyes: "dizzy", motion: "" };
  if (isDeploying(agent)) return { eyes: "happy", motion: "walk" };
  if (agent.busy) return { eyes: "happy", motion: "idle" };
  if (agent.status === "draft") return { eyes: "hollow", motion: "idle" };
  return { eyes: "square", motion: "idle" };
}

function statusText(agent) {
  if (agent.pending) return ["deploying", "Getting ready…"];
  if (isDeploying(agent)) return ["deploying", "Starting up…"];
  if (agent.status === "error") return ["error", "Needs a hand"];
  if (agent.busy) return ["busy", "Working on it…"];
  if (agent.status === "draft") return ["", "Not started yet"];
  return ["ready", agent.deployedRepos.length ? "Ready to help" : "Ready, no project yet"];
}

// ---------------------------------------------------------------- sign in

const signin = { step: "start", email: "", code: "", session: "", secret: "", error: "", notice: "", busy: false };
// Steps inside one Cognito sign-in; each expires after a while (15 minutes).

// Sound effects on or off, remembered in this browser.
function soundToggle(rerender) {
  const on = fx.soundOn();
  return h("button", { class: "btn ghost small sound-toggle", type: "button", "aria-pressed": String(on), "aria-label": "Sound",
    title: on ? "Sound is on" : "Sound is off",
    onclick: () => { fx.setSound(!on); rerender(); } }, svg(on ? ICON.sound : ICON.mute));
}

// Runs one sign-in step: shows it is busy, then the next step or what went wrong.
async function runStep(fn) {
  const s = signin;
  if (s.busy) return;
  s.busy = true; s.error = ""; s.notice = ""; renderStart();
  try { await fn(); } catch (e) {
    ClickSounds.fail();
    Object.assign(s, rules.signInFailure(s.step, e));
    if (s.step === "signin") s.session = "";
  }
  s.busy = false;
  if (!session.access) renderStart();
}

const submit = (fn) => (event) => { event.preventDefault(); runStep(() => fn(new FormData(event.target))); };
const goTo = (step) => () => { Object.assign(signin, { step, error: "", notice: "" }); renderStart(); };

function submitButton(label, busyLabel = "One moment…") {
  return h("button", { class: `btn go ${signin.busy ? "loading" : ""}`, type: "submit", "aria-disabled": signin.busy ? "true" : null },
    signin.busy ? busyLabel : label);
}

const emailField = () => h("label", { class: "field" }, h("span", { class: "label" }, "Email"),
  h("input", { class: "input", name: "email", type: "email", autocomplete: "username", required: true, value: signin.email, autofocus: true }));

const codeField = (label, autofocus = true, value = "") => h("label", { class: "field" }, h("span", { class: "label" }, label),
  h("input", { class: "input num", name: "code", inputmode: "numeric", autocomplete: "one-time-code", pattern: "\\s*[0-9]{3}\\s?[0-9]{3}\\s*", maxlength: 10, title: "6 digits", required: true, autofocus, value }));

// Many authenticator apps show the code as "123 456".
const codeOf = (form) => String(form.get("code")).replace(/\s/g, "");

const newPasswordField = (autofocus) => h("label", { class: "field" }, h("span", { class: "label" }, "New password"),
  h("input", { class: "input", name: "password", type: "password", autocomplete: "new-password", minlength: 12, required: true, autofocus }));

const PASSWORD_RULES = "Use at least 12 characters, with capital letters, small letters and a number.";

function signInSteps() {
  const s = signin;
  if (s.step === "start") {
    return h("div", { class: "start-hero" },
      h("button", { class: "btn go", onclick: () => { fx.sound("start"); goTo("signin")(); } }, "Get started"));
  }
  if (s.step === "signin") {
    return h("form", { onsubmit: submit(onSignIn) },
      emailField(),
      h("label", { class: "field" }, h("span", { class: "label" }, "Password"),
        h("input", { class: "input", name: "password", type: "password", autocomplete: "current-password", required: true })),
      submitButton("Sign in"),
      h("div", { class: "start-links" },
        h("p", { class: "hint" }, "First time here? Use the temporary password from your invitation email."),
        h("button", { class: "btn ghost small", type: "button", onclick: () => {
          signInAs($app.querySelector("input[name=email]")?.value.trim() || signin.email);
          goTo("forgot")();
        } }, "Forgot your password?")));
  }
  if (s.step === "forgot") {
    return h("form", { onsubmit: submit(onForgot) },
      h("p", null, "Type the email you sign in with. We'll send you a code to choose a new password."),
      emailField(),
      submitButton("Send me a code", "Sending…"),
      h("button", { class: "btn ghost small", type: "button", onclick: goTo("signin") }, "Back to sign in"));
  }
  if (s.step === "reset") {
    return h("form", { onsubmit: submit(onReset) },
      h("p", null, `If ${s.email} has an account, a code is on its way. It can take a minute to arrive.`),
      codeField("Code from the email", !s.code, s.code),
      newPasswordField(Boolean(s.code)),
      h("p", { class: "hint" }, PASSWORD_RULES),
      submitButton("Save new password", "Saving…"),
      h("div", { class: "foot-row" },
        h("button", { class: "btn ghost small", type: "button", "aria-disabled": s.busy ? "true" : null,
          onclick: () => runStep(onResendCode) }, "Send a new code"),
        h("button", { class: "btn ghost small", type: "button", onclick: goTo("forgot") }, "Use a different email")));
  }
  if (s.step === "newpw") {
    return h("form", { onsubmit: submit(onNewPassword) },
      h("p", null, `Choose a new password that only you know. ${PASSWORD_RULES}`),
      newPasswordField(true),
      submitButton("Save password", "Saving…"));
  }
  if (s.step === "mfasetup") {
    const uri = `otpauth://totp/${encodeURIComponent(`Crew Room (${config.project})`)}:${encodeURIComponent(s.email)}?secret=${s.secret}&issuer=${encodeURIComponent("Crew Room")}`;
    return h("form", { onsubmit: submit(onVerifyTotp) },
      h("p", null, "For your safety, we ask for a second step when you sign in: a short code from an app on your phone. Open an authenticator app (like Microsoft Authenticator or Google Authenticator), choose “add account”, then scan this picture."),
      h("div", { class: "qr" }, qrSvg(uri, { label: "Picture to scan with your authenticator app" })),
      h("p", { class: "hint" }, "Scanned a picture here before? Delete that Crew Room entry in your app first. Only the newest picture works."),
      h("details", { class: "manual-key" },
        h("summary", null, "Can't scan? Type a code instead"),
        h("div", { class: "secret", "aria-label": "Code to type into your authenticator app" }, s.secret.replace(/(.{4})/g, "$1 ").trim()),
        h("a", { href: uri }, "Open in authenticator app")),
      codeField("Now enter the 6-digit code your app shows"),
      submitButton("Finish setting up"));
  }
  return h("form", { onsubmit: submit(onMfa) },
    codeField("Enter the 6-digit code from your app"),
    submitButton("Continue"),
    h("p", { class: "hint" }, "Lost your phone or got a new one? Ask your admin to reset your sign-in code."));
}

// Only the button is drawn again: the form keeps what is typed in it.
function redrawSound() {
  const corner = $app.querySelector(".start-corner");
  corner.replaceChildren(soundToggle(redrawSound));
  corner.firstChild.focus();
}

function renderStart() {
  const s = signin;
  const body = signInSteps();
  // Messages sit just above the form's main button, where the eye already is.
  const button = body.querySelector("button[type=submit]");
  if (button && s.notice) button.before(h("p", { class: "notice", role: "status" }, s.notice));
  if (button && s.error) button.before(h("p", { class: "error-text", role: "alert" }, s.error));

  const hero = agentSprite({ size: 112, eyes: s.step === "start" ? "square" : "happy", motion: s.step === "start" ? "idle wave" : "idle", seed: "hero" });
  $app.replaceChildren(h("main", { class: "start", id: "content", tabindex: "-1" },
    h("div", { class: "start-card frame" },
      h("div", { class: "start-corner" }, soundToggle(redrawSound)),
      h("div", { class: "start-hero" }, hero, h("h1", null, "Crew Room"), h("p", null, "Your team of agents")),
      body,
      s.step === "start" ? null : h("button", { class: "link-btn trouble", type: "button", onclick: () => help.openSignIn() }, "Trouble signing in?"),
    )));
  $app.querySelector("[autofocus]")?.focus();
}

async function handleChallenge(data) {
  if (data.AuthenticationResult) {
    session.save(data.AuthenticationResult, signin.email);
    Object.assign(signin, { step: "start", notice: "", session: "", secret: "" });
    fx.sound("deploy");
    await startRoom({ wipe: true });
    return;
  }
  signin.session = data.Session;
  if (data.ChallengeName === "NEW_PASSWORD_REQUIRED") signin.step = "newpw";
  else if (data.ChallengeName === "MFA_SETUP") {
    const assoc = await cognito("AssociateSoftwareToken", { Session: data.Session });
    const earlier = signin.secret;
    signin.session = assoc.Session;
    signin.secret = assoc.SecretCode;
    signin.step = "mfasetup";
    // Starting over makes a new key: an entry scanned before will never match.
    if (earlier && earlier !== assoc.SecretCode) {
      signin.error = "This is a new picture. Delete the older Crew Room entry in your app first, then scan this one.";
    }
  } else if (data.ChallengeName === "SOFTWARE_TOKEN_MFA") signin.step = "mfa";
  else if (data.ChallengeName === "SELECT_MFA_TYPE") {
    return handleChallenge(await cognito("RespondToAuthChallenge", {
      ClientId: config.clientId, ChallengeName: "SELECT_MFA_TYPE", Session: data.Session,
      ChallengeResponses: { USERNAME: signin.email, ANSWER: "SOFTWARE_TOKEN_MFA" },
    }));
  } else throw new Error("This kind of sign-in isn't supported here. Please ask your admin.");
}

const passwordSignIn = (password) => cognito("InitiateAuth", {
  AuthFlow: "USER_PASSWORD_AUTH", ClientId: config.clientId, AuthParameters: { USERNAME: signin.email, PASSWORD: password },
});

// The secret is kept only for the person who starts over (see "new picture" in handleChallenge).
function signInAs(email) {
  if (email !== signin.email) signin.secret = "";
  signin.email = email;
}

async function onSignIn(form) {
  signInAs(String(form.get("email")).trim());
  await handleChallenge(await passwordSignIn(String(form.get("password"))));
}

async function onForgot(form) {
  signInAs(String(form.get("email")).trim());
  signin.code = "";
  await sendResetCode(signin.email);
  signin.step = "reset";
}

async function onResendCode() {
  signin.code = "";
  await sendResetCode(signin.email);
  signin.notice = "We sent a new code. Use the newest one.";
}

async function onReset(form) {
  const password = String(form.get("password"));
  signin.code = codeOf(form); // a failed try keeps it, so only the password is typed again
  await resetPassword(signin.email, signin.code, password);
  Object.assign(signin, { step: "signin", code: "", notice: "Your new password is saved." });
  await handleChallenge(await passwordSignIn(password));
}

async function onNewPassword(form) {
  await handleChallenge(await cognito("RespondToAuthChallenge", {
    ClientId: config.clientId, ChallengeName: "NEW_PASSWORD_REQUIRED", Session: signin.session,
    ChallengeResponses: { USERNAME: signin.email, NEW_PASSWORD: String(form.get("password")) },
  }));
}

async function onVerifyTotp(form) {
  const verified = await cognito("VerifySoftwareToken", {
    Session: signin.session, UserCode: codeOf(form), FriendlyDeviceName: "Crew Room",
  });
  signin.session = verified.Session || signin.session;
  await handleChallenge(await cognito("RespondToAuthChallenge", {
    ClientId: config.clientId, ChallengeName: "MFA_SETUP", Session: verified.Session,
    ChallengeResponses: { USERNAME: signin.email },
  }));
}

async function onMfa(form) {
  await handleChallenge(await cognito("RespondToAuthChallenge", {
    ClientId: config.clientId, ChallengeName: "SOFTWARE_TOKEN_MFA", Session: signin.session,
    ChallengeResponses: { USERNAME: signin.email, SOFTWARE_TOKEN_MFA_CODE: codeOf(form) },
  }));
}

// Goes up when somebody leaves. An answer that comes later belongs to a room that is gone.
let visit = 0;

// `ended`: the session ran out by itself, so a question that was not sent yet waits for the same person.
function leaveRoom({ ended = false } = {}) {
  visit++;
  finishRemovals();
  session.clear();
  composing = false;
  stopPolling();
  cancelDrag();
  Object.assign(state, { board: null, selected: null, draft: null, drafts: {}, deploying: new Set(), recruiting: false, recruitName: "", stale: "", importOpen: false,
    chat: {}, confirm: null, removing: false, skillFilter: "", playbook: null });
  Object.assign(actionsState, { open: false, loading: false, loadError: "", saveError: "", url: "", configured: false, last: null,
    secret: "", busy: false, replacing: false });
  for (const part of [...Object.values(SCREENS), channels, policy, getapp, models]) part.reset();
  help.reset({ ended });
}

async function signOut() {
  const token = session.refresh;
  tellSignedOut(token);
  toStart();
  if (token) cognito("RevokeToken", { ClientId: config.clientId, Token: token }).catch(() => {});
}

function toStart() {
  leaveRoom();
  signin.step = "start";
  renderStart();
}

// ----------------------------------------------------------------- state

const state = {
  board: null,
  view: "agents",   // the screen: agents, or one of SCREENS
  selected: null,   // agent id
  tab: "loadout",
  drafts: {},       // agent id -> its open edit (see rules.openEdit), kept until saved or discarded
  draft: null,      // the selected agent's loadout as edited: state.drafts[selected].draft
  deploying: new Set(), // agent ids this window is starting; the server locks each one
  recruiting: false,
  recruitName: "",
  chat: {},         // agent id -> its chat (see chatOf)
  importOpen: false,
  confirm: null,    // agent id waiting for "Remove" to be confirmed
  removing: false,  // that removal is on its way
  skillFilter: "",  // what is typed in "Find a playbook"
  stale: "",        // why the last refresh of the board failed
  playbook: null,   // the team playbook being written or changed (see openPlaybook)
};

Object.assign(shell, {
  state,
  render: () => renderRoom(),
  refreshBoard: () => refreshBoard(),
  signedOut: (e) => {
    if (!session.access && !state.board) return; // left already: the sign-in form stays as it is
    leaveRoom({ ended: true });
    Object.assign(signin, { step: "signin", error: e.message + (help.kept() ? " Your question is kept." : "") });
    renderStart();
  },
  where,
  closeDialogs,
});

const agentById = (id) => state.board?.agents.find((a) => a.id === id);

// Long lists (projects on a big GitHub account, playbooks) get a filter past a screenful.
const FILTER_FROM = 8;

// An agent counts with its unsaved draft, exactly as the map draws it.
const wantsOf = (a) => (state.drafts[a.id]?.draft ?? a).repos;
const holderOf = (repo, exceptId) => rules.holderOf(state.board.agents, repo, exceptId, wantsOf);
const removeFirst = (holder, repo) => rules.removeFirst(holder, repo, wantsOf);
const refusal = (repo, agentId) => rules.refusal(state.board, repo, agentId, wantsOf);

function select(id, tab) {
  const agent = agentById(id);
  if (!agent) return;
  const opening = state.selected !== id;
  if (opening) {
    state.selected = id;
    state.skillFilter = "";
    state.draft = (state.drafts[id] ||= rules.openEdit(agent, state.board.skills)).draft;
  }
  if (tab) state.tab = tab;
  renderRoom();
  if (opening) sees.refresh();
  // One column on a phone: bring the sheet into view instead of leaving it below the map.
  if (opening && window.matchMedia("(max-width: 860px)").matches) {
    document.querySelector(".sheet")?.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
  }
  if (state.tab === "talk") loadChat(id);
}

// What was changed stays in state.drafts, and focus goes back to the agent's card.
function closeSheet() {
  const card = `.agent-card[data-agent="${CSS.escape(state.selected)}"]`;
  state.selected = null;
  state.draft = null;
  renderRoom();
  (document.querySelector(card) || document.getElementById("content"))?.focus();
}

// --------------------------------------------------------------- screens

// The address says which screen is open (#cases/<id>), so Back, reload and a sent link work.
const SCREENS = { cases, alarms, setup, history };
const NAV = [["agents", "Agents"], ["cases", "Cases"], ["alarms", "Alarms"], ["setup", "Setup"], ["history", "History"]];
let arg = "";

function readAddress() {
  const [view, ...rest] = location.hash.slice(1).split("/");
  let id = rest.join("/");
  try { id = decodeURIComponent(id); } catch { id = ""; }
  return { view: SCREENS[view] ? view : "agents", id };
}

let opened = null; // the address that openScreen() read last
function openScreen() {
  opened = location.hash;
  const to = readAddress();
  if (state.view !== to.view) SCREENS[state.view]?.leave?.();
  const from = state.view === "cases" && to.view === "cases" && arg;
  Object.assign(state, { view: to.view });
  arg = to.id;
  SCREENS[state.view]?.open(arg);
  return from;
}

// `drop`: the person already said that what is typed there may go.
function closeDialogs({ drop = false } = {}) {
  for (const d of DIALOGS) if (d.isOpen()) d.close();
  if (state.confirm) closeConfirm();
  if (state.importOpen) closeImport();
  if (actionsState.open) closeActions();
  if (state.playbook && drop && !state.playbook.busy) dropPlaybook();
  if (state.playbook) closePlaybook(); // asks first when something isn't saved
}

// What is open now, for Help: ids and names only, never what is typed.
function where() {
  if (!state.board) return { screen: "start", item: "", tab: "", dialog: "", label: "Start" };
  const agent = state.view === "agents" && agentById(state.selected);
  const dialog = $app.querySelector(".drawer");
  const label = [NAV.find(([id]) => id === state.view)[1], agent ? agent.name : state.view === "setup" && arg === "servicenow" ? "ServiceNow"
    : state.view === "cases" && arg ? "this case" : "", dialog?.querySelector("h2")?.textContent];
  return { screen: state.view, item: agent ? agent.id : arg, tab: agent ? state.tab : "", label: label.filter(Boolean).join(", "),
    dialog: (dialog?.getAttribute("aria-labelledby") || "").replace(/-title$/, "") };
}

window.addEventListener("hashchange", () => {
  if (!state.board || !session.access) return;
  if (location.hash === opened) return; // it changed while the room was loading, and the start opened it already
  closeDialogs();
  const from = openScreen(); // the case that was open, when this goes back to the list
  renderRoom();
  scrollTo(0, 0);
  if (document.querySelector(".drawer")) return; // the question about an unsaved playbook has the focus
  const back = from && !arg && document.querySelector(`[data-keep="case-${CSS.escape(from)}"]`);
  (back || document.querySelector("#content h2[tabindex]") || document.getElementById("content"))?.focus({ preventScroll: !back });
});

// The link at the top of the page moves the focus; it is not an address of a screen.
document.querySelector(".skip-link").addEventListener("click", (e) => { e.preventDefault(); document.getElementById("content")?.focus(); });

function renderNav() {
  const { waiting } = state.board;
  return h("nav", { class: "nav", "aria-label": "Screens" }, NAV.map(([id, label]) =>
    h("a", { href: `#${id}`, "aria-current": state.view === id ? "page" : null, "data-keep": `nav-${id}` }, label,
      id === "cases" && waiting ? h("span", { class: "count num" }, String(waiting), h("span", { class: "sr" }, " waiting for you")) : null)));
}

// ------------------------------------------------------------------ room

async function startRoom({ wipe = false } = {}) {
  const mine = visit;
  $app.replaceChildren(skeleton());
  try {
    const board = await api("GET", "/api/board");
    if (mine !== visit) return;
    state.board = board;
  } catch (e) {
    if (!e.signedOut && mine === visit) showBootError("We couldn't open your Crew Room", e.message, () => startRoom({ wipe }));
    return;
  }
  session.email = state.board.me;
  help.turn(state.board.help);
  openScreen();
  // After sign-in the pixel wipe is the entrance; on a reload the room drops in.
  const show = () => { state.entering = !wipe && !fx.still(); renderRoom(); state.entering = false; };
  if (wipe) await fx.pixelWipe(show); else show();
  if (mine !== visit) return;
  help.comeBack();
  setTimeout(() => document.querySelector(".room.enter")?.classList.remove("enter"), 1400);
  startPolling();
}

let lastSheetKey = "";
let shownBoard = ""; // the board as last drawn
// Fields whose text lives only in the page: kept across re-renders.
const FREE_TEXT = ["recruit"];

// Identifies an element across re-renders: its data-keep, else what it is and where.
function focusKey(el) {
  if (!el || el === document.body || !$app.contains(el)) return null;
  if (el.dataset.keep) return `keep:${el.dataset.keep}`;
  const at = el.closest("[data-agent]")?.dataset.agent || el.closest("[data-repo]")?.dataset.repo || el.closest("[role=dialog], .sheet, .hud")?.className || "";
  return [el.tagName, at, el.getAttribute("aria-label") || el.textContent.trim().slice(0, 40)].join("|");
}

// The sticky columns sit S1 below the HUD, whose height depends on wrapping and fonts.
let hudObserver = null;
function watchHud() {
  const hud = document.querySelector(".hud");
  if (!hud || !("ResizeObserver" in window)) return;
  hudObserver?.disconnect();
  hudObserver = new ResizeObserver(([entry]) => {
    const height = Math.ceil(entry.borderBoxSize?.[0]?.blockSize ?? hud.getBoundingClientRect().height);
    document.documentElement.style.setProperty("--hud-h", `${height}px`);
  });
  hudObserver.observe(hud);
}

let renderLater = false;

// While a character is put together from several keys (Japanese, an accent), its field must stay.
let composing = false;
document.addEventListener("compositionstart", () => { composing = true; });
document.addEventListener("compositionend", () => {
  composing = false;
  if (renderLater && !drag?.moved) { renderLater = false; renderRoom(); }
});

// An open list of choices would close under the pointer. Older browsers do not say that one is open.
const CHOOSING = CSS.supports("selector(select:open)") ? "select:open" : null;
const choosing = () => Boolean(CHOOSING && document.querySelector(CHOOSING));
let waitingForChoice = 0;
function renderAfterChoice() {
  clearTimeout(waitingForChoice);
  waitingForChoice = setTimeout(() => {
    if (choosing()) renderAfterChoice();
    else if (renderLater && !drag?.moved && !composing) { renderLater = false; renderRoom(); }
  }, 150);
}

function renderRoom() {
  if (!state.board || !session.access) return;
  // A render mid-drag would replace the islands and their TAKEN stamps under the pointer.
  if (drag?.moved || composing) { renderLater = true; return; }
  if (choosing()) { renderLater = true; renderAfterChoice(); return; }
  const typed = {};
  for (const el of $app.querySelectorAll("[data-keep]")) if (FREE_TEXT.includes(el.dataset.keep) && el.value) typed[el.dataset.keep] = el.value;
  const focused = document.activeElement;
  const focus = focusKey(focused);
  const selection = focused && "selectionStart" in focused ? [focused.selectionStart, focused.selectionEnd] : null;
  // Keep the sheet's scroll position only while the same agent and tab stay open.
  const sheetKey = `${state.selected}:${state.tab}`;
  const scroller = document.querySelector(".sheet-body.talk .dialog") || document.querySelector(".sheet-body");
  const sameSheet = sheetKey === lastSheetKey;
  const keepScroll = sameSheet ? scroller?.scrollTop : undefined;
  const atBottom = !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 48;
  lastSheetKey = sheetKey;
  const dialogKey = () => $app.querySelector(".drawer")?.getAttribute("aria-labelledby");
  const oldDialog = dialogKey();
  const dialogScroll = $app.querySelector(".drawer-body")?.scrollTop;
  const unfolded = [...$app.querySelectorAll("details[data-keep][open]")].map((el) => el.dataset.keep);
  shownBoard = JSON.stringify(state.board);
  const screen = SCREENS[state.view];
  document.title = screen ? `${screen.title()} · Crew Room` : "Crew Room";
  $app.replaceChildren(h("div", { class: `room at-${state.view} ${state.entering ? "enter" : ""}` },
    renderHud(),
    screen ? h("main", { id: "content", tabindex: "-1", class: "page" }, setup.pauseBanner(), screen.render()) : h("main", { id: "content", tabindex: "-1", class: `stage ${state.selected ? "with-sheet" : ""}` },
      setup.pauseBanner(), setup.unfinished(),
      models.warnings(state.board).map((text) => h("div", { class: "banner model-warning", role: "note" }, h("p", null, text))),
      h("p", { class: "error-text stale", role: "status", hidden: !state.stale }, staleWords()),
      renderBarracks(),
      renderMap(),
      state.selected ? renderSheet() : null,
    ),
    state.importOpen ? renderImport() : null,
    DIALOGS.map((d) => (d.isOpen() ? d.render() : null)),
    actionsState.open ? renderActions() : null,
    state.playbook ? renderPlaybook() : null,
    state.confirm ? renderConfirm() : null,
  ));
  watchHud();
  const dialog = document.querySelector(".sheet-body.talk .dialog");
  if (dialog && (!sameSheet || atBottom)) dialog.scrollTop = dialog.scrollHeight; // a chat opens at, and follows, its newest line
  else if (keepScroll !== undefined) { const body = dialog || document.querySelector(".sheet-body"); if (body) body.scrollTop = keepScroll; }
  for (const el of $app.querySelectorAll("details[data-keep]")) el.open = unfolded.includes(el.dataset.keep);
  if (dialogScroll && dialogKey() === oldDialog) $app.querySelector(".drawer-body").scrollTop = dialogScroll;
  for (const [key, value] of Object.entries(typed)) {
    const el = $app.querySelector(`[data-keep="${key}"]`);
    if (el && !el.value) el.value = value;
  }
  const composer = document.getElementById("talk");
  if (composer?.value) fitComposer(composer);
  shell.help.follow();
  if (focus) {
    const again = [...$app.querySelectorAll("button, input, select, textarea, a, summary, [tabindex]")].find((el) => focusKey(el) === focus);
    if (again) {
      again.focus({ preventScroll: true });
      if (selection && "setSelectionRange" in again) { try { again.setSelectionRange(...selection); } catch { /* not a text field */ } }
    }
  }
}

const staleWords = () => (state.stale ? `This may be out of date. ${state.stale}` : "");
// Written into the page as it is: whoever drags, types or reads is left alone.
function setStale(why) {
  state.stale = why;
  const note = $app.querySelector(".stage > .stale");
  if (note) { note.hidden = !why; note.textContent = staleWords(); }
}

function renderHud() {
  const shown = rules.meters(state.board.usage);
  const today = rules.usedToday(state.board.today);
  const used = today ? h("p", { class: "meters-note" }, today) : null;
  const meter = (m) => h("div", { class: `meter ${m.level}`, title: `${m.about}. ${m.exact}.` },
    h("div", { class: "row" }, h("span", { class: "label" }, m.label), h("span", { class: "num" }, m.amount)),
    h("div", { class: `bar ${m.unlimited ? "open" : ""}`, role: m.unlimited ? null : "meter", "aria-valuemin": 0, "aria-valuemax": 100,
      "aria-valuenow": m.unlimited ? null : m.left, "aria-valuetext": `${m.amount}. ${m.exact}`, "aria-label": `${m.label} hours left this month` },
      m.unlimited ? null : h("div", { class: `fill ${state.entering ? "grow" : ""}`, style: `width:${m.left}%` })),
    h("span", { class: "sr" }, m.about));
  const allowance = shown.length
    ? h("section", { class: "allowance", "aria-labelledby": "allowance-title" },
      h("div", { class: "allowance-head" }, h("h2", { id: "allowance-title" }, "Agent hours this month"),
        h("span", null, rules.resetWords(state.board.usage.periodEnd))),
      h("div", { class: "meters" }, shown.map(meter)), used)
    : h("div", { class: "allowance" }, h("p", { class: "meters-note" }, "Agent hours aren't available right now"), used);

  return h("header", { class: "hud" },
    h("div", { class: "brand" }, h("img", { class: "mark", src: "/icons/logo.svg", alt: "", width: 32, height: 32 }),
      h("div", null, h("h1", null, "Crew Room"), h("span", { class: "label" }, config.project))),
    allowance,
    h("div", { class: "who" }, h("span", { class: "email", title: session.email }, session.email),
      soundToggle(renderRoom),
      h("button", { class: "btn ghost small", type: "button", onclick: signOut }, "Sign out")),
    h("div", { class: "bar" }, renderNav(), getapp.button()),
  );
}

function renderBarracks() {
  const agents = state.board.agents;
  const cards = agents.map((agent) => {
    const [cls, text] = statusText(agent);
    const mood = moodOf(agent);
    const unsaved = state.selected !== agent.id && rules.unsaved(state.drafts[agent.id]); // the open one says so itself
    return h("div", {
      class: `agent-card ${state.selected === agent.id ? "selected" : ""} ${state.spawned === agent.id ? "spawn" : ""} ${agent.pending ? "pending" : ""}`,
      role: "button", tabindex: 0, "aria-busy": agent.pending ? "true" : null, "aria-disabled": agent.pending ? "true" : null,
      "aria-label": agent.pending ? `${agent.name}, ${text}` : `${agent.name}, ${text}${unsaved ? ", unsaved changes" : ""}. ${byHand("Drag onto a project, or press Enter to open.", "Tap to open.")}`,
      dataset: { agent: agent.id, place: `agent.${agent.id}` },
      onpointerdown: (e) => beginDrag(e, agent.id, null),
      onclick: (e) => openOnClick(e, agent),
      onkeydown: (e) => { if (!agent.pending && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(agent.id, "loadout"); } },
    },
      models.figure(agent, { size: 72, ...mood, seed: agent.id }),
      h("span", { class: "nametag" }, agent.name),
      h("span", { class: `status-pill ${cls}` }, text),
      unsaved ? h("span", { class: "unsaved" }, "Unsaved") : null);
  });

  const recruit = state.recruiting
    ? h("form", { class: "recruit-form agent-card", onsubmit: onRecruit },
        agentSprite({ size: 56, ghost: true }),
        h("label", { class: "sr", for: "recruit-name" }, "Agent name"),
        h("input", { id: "recruit-name", class: "input", name: "name", placeholder: "Give your agent a name", maxlength: 24, required: true, autofocus: true, value: state.recruitName, "data-keep": "recruit",
          oninput: (e) => { state.recruitName = e.target.value; } }),
        h("div", { class: "foot-row" },
          h("button", { class: "btn go small", type: "submit" }, "Add"),
          h("button", { class: "btn ghost small", type: "button", onclick: () => { Object.assign(state, { recruiting: false, recruitName: "" }); renderRoom(); keepFocusHere(".recruit-slot", "#content"); } }, "Cancel")))
    : agents.length < 12 && h("button", { class: "recruit-slot", dataset: { place: "agents.add" }, onclick: () => { state.recruiting = true; renderRoom(); document.getElementById("recruit-name")?.focus(); } },
        agentSprite({ size: 56, ghost: true }), "Add an agent");

  return h("aside", { class: "barracks frame", "aria-label": "Your agents", dataset: { drop: "barracks" } },
    h("header", null, h("h2", null, "Your agents"), h("span", { class: "label num" }, `${agents.length} of 12`)),
    agents.length ? null : h("p", { class: "hint" }, byHand("Add your first agent, then drag it onto a project.", "Add your first agent, then send it to a project.")),
    h("div", { class: "roster" }, cards, recruit),
    agents.length >= 12 ? h("p", { class: "hint" }, "Your team is full. Remove an agent to add another.") : null,
  );
}

function renderMap() {
  const { repos, agents, github } = state.board;
  const selected = agentById(state.selected);

  const islands = repos.filter((r) => !hiddenRepos.has(r.name)).map((repo) => {
    const here = [];
    for (const agent of agents) {
      const deployed = agent.deployedRepos.includes(repo.name);
      const wanted = wantsOf(agent).includes(repo.name);
      if (!deployed && !wanted) continue;
      const pending = deployed !== wanted;
      here.push(h("button", {
        class: `mini-agent ${pending ? "pending" : ""} ${agent.busy ? "busy" : ""}`,
        "aria-label": `${agent.name} on ${repo.name}${pending ? (wanted ? ", waiting to start" : ", leaving once you save") : ""}`,
        onpointerdown: (e) => beginDrag(e, agent.id, repo.name),
        onclick: (e) => openOnClick(e, agent),
        dataset: { mini: agent.id },
      },
        agent.busy ? h("span", { class: "think", "aria-hidden": "true" }, h("i"), h("i"), h("i")) : null,
        models.figure(agent, { size: 44, ...moodOf(agent), motion: pending ? "walk" : `${moodOf(agent).motion} roam`, seed: agent.id }),
        h("span", { class: "nametag" }, agent.name)));
    }
    const reviewed = repo.private && agents.some((a) => a.deployedRepos.includes(repo.name) && a.codeReview);
    const actions = rules.actionsLine(state.board, repo.name);
    const holder = holderOf(repo.name);
    const working = agents.some((a) => isDeploying(a) && (a.deployedRepos.includes(repo.name) || wantsOf(a).includes(repo.name)));
    return h("article", { class: `island ${working ? "working" : ""} ${state.arrived === repo.name ? "arrive" : ""}`, dataset: { repo: repo.name }, "aria-label": `Project ${repo.name}` },
      h("div", { class: "island-top" },
        h("div", { class: "title" }, h("h3", null, repo.name),
          repo.url ? h("a", { href: repo.url, target: "_blank", rel: "noopener noreferrer", class: "label" }, "GitHub") : null),
        repo.description ? h("p", null, repo.description) : null,
        h("div", { class: "tags" },
          repo.language ? h("span", { class: "tag" }, repo.language) : null,
          repo.private ? h("span", { class: "tag" }, "Private") : null,
          reviewed ? h("span", { class: "tag review" }, "Checks changes") : null,
          here.length ? h("span", { class: "tag full", title: "Each project has one agent" }, "Has an agent") : null)),
      h("div", { class: "platform" }, here.length ? here : h("p", { class: "platform-empty" }, byHand("Drop an agent here", "No agent yet"))),
      channels.line(repo),
      policy.line(repo),
      actions ? h("p", { class: "actions-line" }, actions) : null,
      h("div", { class: "island-foot" },
        sendHere(selected, repo.name),
        h("button", { class: "btn ghost small", "aria-label": `Remove ${repo.name}`, "aria-disabled": holder ? "true" : null,
          title: holder ? removeFirst(holder, repo.name) : null,
          onclick: () => holder ? toast(removeFirst(holder, repo.name)) : removeRepo(repo.name) }, "Remove")),
    );
  });

  return h("section", { class: "map", "aria-label": "Your projects" },
    h("div", { class: "map-head" },
      h("div", null, h("h2", null, "Your projects"),
        h("p", null, github.owner ? `Each project gets one agent. ${byHand("Drag an agent onto a project", "Tap an agent, then press Send … here on a project")}, choose what it can do, then press Start agent.` : "Your admin needs to finish connecting GitHub before you can add projects.")),
      github.owner ? h("div", { class: "map-actions" },
        h("button", { class: "btn ghost", dataset: { opens: "actions", place: "agents.actions" }, onclick: openActions }, "Connect GitHub Actions"),
        h("button", { class: "btn", dataset: { opens: "import", place: "agents.project" }, onclick: () => openImport() }, svg(ICON.plus), "Add a project")) : null),
    github.connected ? null : h("div", { class: "banner", role: "note" },
      h("p", null, github.problem || "GitHub is not connected yet.", " Your agents can still answer questions about your AWS account. ", h("a", { href: "#setup/github" }, "Connect GitHub in Setup"), ".")),
    h("div", { class: "islands" },
      islands,
      repos.every((r) => hiddenRepos.has(r.name)) && github.owner
        ? stateCard({ wide: true, title: "No projects yet", text: "Setup takes you through it, one small step at a time.",
            action: h("a", { class: "btn go", href: "#setup" }, "Open Setup") })
        : null),
  );
}

// The selected agent's way onto this project, or why there is none.
function sendHere(selected, repo) {
  if (!selected || state.draft.repos.includes(repo)) return h("span");
  const taken = holderOf(repo, selected.id);
  const note = (text) => h("span", { class: "taken-note" }, svg(ICON.lock), text);
  if (taken) return note(wantsOf(taken).includes(repo) ? `${taken.name} is on this project` : `${taken.name} is moving away. Save first.`);
  if (!state.board.github.connected) return note("Waiting for GitHub");
  return h("button", { class: "btn small", onclick: () => assign(selected.id, repo) }, `Send ${selected.name} here`);
}

function renderSheet() {
  const agent = agentById(state.selected);
  if (!agent) return null;
  const draft = state.draft;
  const c = rules.changes(agent, draft);
  const [cls, text] = statusText(agent);
  const tabs = [["loadout", "What it does"], ["talk", "Chat"]];

  const tabBar = h("div", { class: "tabs", role: "tablist", "aria-label": `About ${agent.name}`,
    onkeydown: (e) => {
      const i = tabs.findIndex(([id]) => id === state.tab);
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select(agent.id, tabs[(next + tabs.length) % tabs.length][0]);
      document.querySelector(".tab[aria-selected=true]")?.focus();
    } }, tabs.map(([id, label]) =>
    h("button", { class: "tab", role: "tab", id: `tab-${id}`, "data-place": id === "talk" ? "agents.talk" : null, "aria-controls": "sheet-panel", tabindex: state.tab === id ? 0 : -1,
      "aria-selected": String(state.tab === id), onclick: () => select(agent.id, id) }, label)));

  return h("aside", { class: "sheet frame", "aria-label": `Agent ${agent.name}` },
    h("div", { class: `sheet-inner ${state.tab === "talk" ? "talking" : ""}` },
      h("div", { class: "sheet-head" },
        models.figure(agent, { size: 64, ...moodOf(agent), seed: agent.id }),
        h("div", null,
          h("label", { class: "sr", for: "agent-name" }, "Agent name"),
          h("input", { id: "agent-name", class: "name-input", value: draft.name, maxlength: 24, "data-keep": "name",
            oninput: (e) => { draft.name = e.target.value; refreshFoot(); } }),
          h("span", { class: `status-pill ${cls}` }, text)),
        h("button", { class: "btn ghost small", onclick: closeSheet, "aria-label": `Close ${agent.name}` }, "Close")),
      tabBar,
      state.tab === "loadout" ? renderLoadout(agent, draft) : renderTalk(agent),
      state.tab === "loadout" ? renderFoot(agent, c) : h("div"),
    ));
}

function renderLoadout(agent, draft) {
  const deployed = new Set(agent.deployedRepos);
  const allRepos = [...new Set([...draft.repos, ...agent.deployedRepos])].sort();

  return h("div", { class: "sheet-body", id: "sheet-panel", role: "tabpanel", "aria-labelledby": "tab-loadout" },
    renderNews(agent),
    agent.error ? errorBanner(agent) : null,
    models.renderModel(agent, draft, refreshFoot),
    renderSkills(agent, draft),
    h("section", { class: "section" },
      h("header", null, h("h3", null, "Project"), h("span", { class: "label" }, "one agent per project")),
      allRepos.length
        ? h("div", { class: "chips" }, allRepos.map((name) => {
            const wanted = draft.repos.includes(name);
            const move = wanted && !deployed.has(name) ? "adding" : !wanted ? "removing" : "";
            return h("span", { class: `chip ${move}` }, name,
              wanted
                ? h("button", { "data-keep": `chip-${name}`, "aria-label": `Take ${agent.name} off ${name}`, onclick: () => unassign(agent.id, name) }, svg(ICON.x))
                : h("button", { "data-keep": `chip-${name}`, "aria-label": `Keep ${agent.name} on ${name}`, onclick: () => assign(agent.id, name) }, "Undo"));
          }))
        : h("p", { class: "hint" }, `${agent.name} isn't on a project yet. ${byHand("Drag them onto one, or press", "Press")} “Send ${agent.name} here” on a project.`)),
    sees.render(agent, draft),
    h("section", { class: "section" },
      h("label", { class: "switch" },
        h("input", { type: "checkbox", checked: draft.codeReview, onchange: (e) => { draft.codeReview = e.target.checked; refreshFoot(); } }),
        h("span", null, h("strong", null, "Check every change"), h("br"),
          h("span", { class: "hint" }, "Looks over each change to your code and says whether it looks safe, risky or needs a closer look. AWS does this by itself on private projects only; on a public one, ask in Chat.")))),
    h("section", { class: "section" },
      h("label", { class: "field" },
        h("h3", null, "Special instructions"),
        h("span", { class: "hint" }, "Anything only this agent should keep in mind. It's on top of what all your agents know."),
        h("textarea", { class: "textarea", maxlength: 4000, "data-keep": "orders", value: draft.orders,
          placeholder: "For example: you look after our checkout. Tell me before anything changes there.",
          oninput: (e) => { draft.orders = e.target.value; refreshFoot(); } }))),
    agent.consoleUrl ? h("details", { class: "more", "data-keep": `tech-${agent.id}` }, h("summary", null, "Technical details"), h("a", { href: agent.consoleUrl, target: "_blank", rel: "noopener noreferrer" }, "Open in the AWS console")) : null,
  );
}

// What someone else changed while this agent was being edited, and their version where both did.
function renderNews(agent) {
  const news = rules.editNews(state.drafts[agent.id], agent.name);
  return news && h("div", { class: "banner", role: "note", id: "edit-news" },
    h("div", null, h("p", null, news.text),
      news.theirs.length ? h("details", { class: "why", "data-keep": `theirs-${agent.id}` }, h("summary", null, "See their version"),
        news.theirs.map(([field, value]) => h("code", null, `${field}: ${value}`))) : null));
}

// ------------------------------------------------------------- playbooks

const skillByName = (name) => state.board.skills.find((s) => s.name === name);
const titleOf = (name) => skillByName(name)?.title || name;

// "What it can do": every playbook by group, with a filter once the list is long, the
// recommended set one press away, and plain warnings about what was picked.
function renderSkills(agent, draft) {
  const all = state.board.skills;
  return h("section", { class: "section skills", "aria-labelledby": "skills-title", dataset: { place: "agents.playbooks" } },
    h("header", null, h("h3", { id: "skills-title" }, "What it can do"), h("span", { class: "label num", id: "skills-count" }, pickedWords(draft))),
    h("p", { class: "hint" }, "Each playbook tells the agent what to check and how to explain it. Agents look with read access and can't run commands on your servers; a person makes the changes they suggest."),
    h("div", { class: "skill-tools" },
      all.length > FILTER_FROM
        ? h("input", { class: "input", type: "search", placeholder: "Find a playbook, like memory", "aria-label": "Find a playbook",
            value: state.skillFilter, "data-keep": "skill-filter",
            oninput: (e) => { state.skillFilter = e.target.value; document.getElementById("skill-groups")?.replaceWith(skillGroups(draft)); } })
        : null,
      h("button", { class: "btn small", type: "button", onclick: () => useRecommended(agent, draft) }, "Use recommended"),
      h("button", { class: "btn small", type: "button", "data-keep": "add-playbook", onclick: () => openPlaybook(null) }, svg(ICON.plus), "Add your own playbook")),
    skillNotes(draft),
    skillGroups(draft),
    h("p", { class: "hint legend" }, Object.entries(ACTS).filter(([acts]) => all.some((s) => s.acts === acts))
      .map(([, [label, about]]) => h("span", null, h("b", null, label), `: ${about}.`))));
}

const pickedWords = (draft) => `${draft.skills.length} of ${state.board.skills.length} picked`;

// One live region that stays in place, so a warning that appears is read out.
function skillNotes(draft) {
  return h("div", { class: "skill-notes", id: "skill-notes", "aria-live": "polite" }, warnings(draft));
}

const warnings = (draft) => rules.setupWarnings(draft.skills, state.board.skills, state.board.codeFixes)
  .map((text) => h("div", { class: "banner", role: "note" }, h("p", null, text)));

function skillGroups(draft) {
  const shown = rules.filterSkills(state.board.skills, state.skillFilter);
  return h("div", { class: "skill-groups", id: "skill-groups" },
    shown.length
      ? rules.groupSkills(shown).map(({ group, skills }) => h("fieldset", { class: "skill-group" },
          h("legend", null, group), h("div", { class: "cartridges" }, skills.map((s) => skillRow(s, draft)))))
      : h("p", { class: "hint", role: "status" }, `No playbook matches “${state.skillFilter.trim()}”.`));
}

function skillRow(s, draft) {
  const about = `skill-${s.name}-about`;
  return h("div", { class: "skill-row" },
    h("label", { class: "cartridge" },
      h("input", { type: "checkbox", class: "sr", checked: draft.skills.includes(s.name), "data-keep": `skill-${s.name}`, "aria-describedby": about,
        onchange: (e) => toggleSkill(draft, s.name, e.target.checked) }),
      h("span", { class: "slot", "aria-hidden": "true" }, svg(ICON.check)),
      h("span", null,
        h("strong", null, s.title),
        h("span", { class: "about", id: about }, s.summary),
        h("span", { class: "marks" },
          h("span", { class: `mark ${s.acts}` }, actsLabel(s)),
          s.custom ? h("span", { class: "mark team" }, "Made by your team") : null))),
    s.custom ? h("button", { class: "btn ghost small", type: "button", "aria-label": `Edit ${s.title}`, "data-keep": `edit-${s.name}`,
      onclick: () => openPlaybook(s.name) }, "Edit") : null);
}

function toggleSkill(draft, name, on) {
  draft.skills = on ? [...draft.skills, name] : draft.skills.filter((s) => s !== name);
  refreshSkillNotes(draft);
  refreshFoot();
}

function refreshSkillNotes(draft) {
  document.getElementById("skill-notes")?.replaceChildren(...warnings(draft));
  const count = document.getElementById("skills-count");
  if (count) count.textContent = pickedWords(draft);
}

function useRecommended(agent, draft) {
  const before = draft.skills.length;
  draft.skills = rules.withRecommended(draft.skills, state.board.skills);
  const added = draft.skills.length - before;
  renderRoom();
  toast(added ? `Picked ${added} recommended playbook${added === 1 ? "" : "s"}. Press ${saveLabel(agent)} to give them to ${agent.name}.`
    : "The recommended playbooks are already picked.");
}

// The dialog keeps what is typed itself; `name` is set when an existing playbook is changed.
const EMPTY_PLAYBOOK = { name: null, title: "", when: "", steps: "", tell: "", acts: "looks" };

function openPlaybook(name) {
  const s = name ? skillByName(name) : null;
  const opened = { ...EMPTY_PLAYBOOK, ...(s && { name, title: s.title, when: s.when, steps: s.steps, tell: s.tell, acts: s.acts }) };
  state.playbook = { ...opened, opened, tried: false, busy: false, error: "", confirmDelete: false, confirmClose: false };
  renderRoom();
  document.querySelector(".playbook-dialog input")?.focus();
}

// Asks first when something was typed that isn't saved.
function closePlaybook() {
  const p = state.playbook;
  if (!p || p.busy) return; // the answer belongs to this dialog
  if (rules.playbookChanged(p, p.opened)) {
    Object.assign(p, { confirmClose: true, confirmDelete: false });
    renderRoom();
    document.querySelector('[data-keep="pb-write"]')?.focus();
    return;
  }
  dropPlaybook();
}

function keepWriting() {
  state.playbook.confirmClose = false;
  renderRoom();
  document.querySelector(".playbook-dialog input")?.focus();
}

function dropPlaybook() {
  const p = state.playbook;
  state.playbook = null;
  renderRoom();
  document.querySelector(`[data-keep="${p.name ? `edit-${CSS.escape(p.name)}` : "add-playbook"}"]`)?.focus();
  keepFocus("#content h2"); // Back may have opened another screen behind the question
}

const PLAYBOOK_FIELDS = [
  ["title", "Name", "A short name your team will recognise.", "Find stuck order workers", "input"],
  ["when", "When should the agent use it?", "The alarm, symptom or question that should bring this playbook to mind.", "The orders queue is older than 10 minutes", "input"],
  ["steps", "What should it check and do?", "Write it as you would for a new colleague: what to look at, in which order, and what good and bad look like.",
    "1. Look at the age of the oldest message in the orders queue.\n2. Check that the worker tasks are running and not restarting.\n3. Say which worker is stuck and since when.", "textarea"],
  ["tell", "Who should hear about it? (optional)", "A team, person or channel to name in the findings.", "The payments team in #orders-oncall", "input"],
];

function renderPlaybook() {
  const p = state.playbook;
  const fields = rules.playbookFields(p);
  const problems = p.tried ? rules.playbookProblems(fields) : {};
  const inUse = p.name ? rules.playbookInUse(state.board.agents, p.name) : "";
  const field = ([key, label, hint, example, kind]) => h("label", { class: "field" },
    h("strong", null, label),
    h("span", { class: "hint", id: `pb-${key}-hint` }, hint),
    h(kind, { class: kind === "input" ? "input" : "textarea", name: key, value: p[key], placeholder: example,
      "data-keep": `pb-${key}`, "aria-invalid": problems[key] ? "true" : null, "aria-describedby": `pb-${key}-hint pb-${key}-error`,
      rows: kind === "textarea" ? 7 : null, oninput: (e) => { p[key] = e.target.value; refreshPlaybook(); } }),
    h("span", { class: "error-text", id: `pb-${key}-error`, hidden: !problems[key] }, problems[key] || ""));
  const choice = (acts, label, text) => h("label", { class: "choice" },
    h("input", { type: "radio", name: "acts", value: acts, checked: p.acts === acts, onchange: () => { p.acts = acts; refreshPlaybook(); } }),
    h("span", null, h("strong", null, label), h("span", { class: "hint" }, text)));
  const save = (e) => { e.preventDefault(); savePlaybook(); };

  return drawerBack(closePlaybook,
    h("div", { class: "drawer frame playbook-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "playbook-title", "aria-busy": p.busy ? "true" : null },
      h("header", null, h("h2", { id: "playbook-title" }, p.name ? `Edit “${skillByName(p.name)?.title || p.title}”` : "Add your own playbook"),
        h("button", { class: "btn ghost small", type: "button", onclick: closePlaybook }, "Close")),
      h("form", { class: "drawer-body", id: "playbook-form", onsubmit: save, novalidate: true },
        h("p", null, "Write down how your team handles something, and agents with this playbook follow it. Agents look with read access: they explain what they find and say what a person should do."),
        PLAYBOOK_FIELDS.map(field),
        h("fieldset", { class: "choices" },
          h("legend", null, h("strong", null, "What may it do?")),
          choice("looks", "Looks and explains", "Checks what you describe, then says what it found and what to do."),
          choice("suggests", "Suggests a change", state.board.codeFixes
            ? "Also proposes the change that fixes it, which can become a pull request for a person to approve."
            : "Also proposes the change that fixes it, as a GitHub issue on the project or in the findings, for a person to make. Code fixes are off, so no pull request.")),
        h("details", { class: "more preview", "data-keep": "pb-reads" }, h("summary", null, "What the agent reads"),
          h("pre", { class: "preview-text", id: "pb-preview" }, rules.playbookBody(fields)))),
      h("footer", null,
        p.error ? [h("p", { class: "error-text", role: "alert" }, p.error), askAbout({ error: p.error })] : null,
        p.confirmClose
          ? h("div", { class: "confirm-row", role: "alert" }, h("p", null, "Close without saving? What you wrote will be lost."),
              h("div", { class: "foot-row" },
                h("button", { class: "btn", type: "button", "data-keep": "pb-write", onclick: keepWriting }, "Keep writing"),
                h("button", { class: "btn danger", type: "button", onclick: dropPlaybook }, "Close without saving")))
        : p.confirmDelete
          ? h("div", { class: "confirm-row", role: "alert" }, h("p", null, `Delete “${skillByName(p.name)?.title}” for good? Agents won't be able to use it again. This can't be undone.`),
              h("div", { class: "foot-row" },
                h("button", { class: "btn", type: "button", disabled: p.busy, "data-keep": "pb-keep", onclick: () => {
                  p.confirmDelete = false;
                  renderRoom();
                  document.querySelector('[data-keep="pb-delete"]')?.focus();
                } }, "Keep it"),
                h("button", { class: `btn danger ${p.busy ? "loading" : ""}`, type: "button", "aria-disabled": p.busy ? "true" : null,
                  "data-keep": "pb-delete-sure", onclick: deletePlaybook }, p.busy ? "Deleting…" : "Delete for good")))
          : h("div", { class: "foot-row" },
              h("button", { class: `btn go ${p.busy ? "loading" : ""}`, type: "submit", form: "playbook-form", "data-keep": "pb-save", "aria-disabled": p.busy ? "true" : null },
                p.busy ? "Saving…" : "Save playbook"),
              h("button", { class: "btn", type: "button", disabled: p.busy, onclick: closePlaybook }, "Cancel"),
              p.name ? h("button", { class: "btn ghost danger", type: "button", disabled: p.busy, "aria-disabled": inUse ? "true" : null, "data-keep": "pb-delete",
                onclick: () => {
                  Object.assign(p, inUse ? { error: inUse } : { confirmDelete: true, error: "" });
                  renderRoom();
                  document.querySelector('[data-keep="pb-keep"]')?.focus();
                } }, "Delete") : null))));
}

// Typing updates the preview and, after a first Save, the messages: never the whole room.
function refreshPlaybook() {
  const p = state.playbook;
  const fields = rules.playbookFields(p);
  const preview = document.getElementById("pb-preview");
  if (preview) preview.textContent = rules.playbookBody(fields);
  if (!p.tried) return;
  const problems = rules.playbookProblems(fields);
  for (const [key] of PLAYBOOK_FIELDS) {
    const error = document.getElementById(`pb-${key}-error`);
    if (!error) continue;
    error.textContent = problems[key] || "";
    error.hidden = !problems[key];
    document.querySelector(`.playbook-dialog [name=${key}]`)?.setAttribute("aria-invalid", String(Boolean(problems[key])));
  }
}

async function savePlaybook() {
  const p = state.playbook;
  if (p.busy) return;
  p.tried = true;
  const fields = rules.playbookFields(p);
  const first = Object.keys(rules.playbookProblems(fields))[0];
  if (first) { refreshPlaybook(); document.querySelector(`.playbook-dialog [name=${first}]`)?.focus(); return; }
  p.busy = true; p.error = ""; renderRoom();
  const mine = visit;
  try {
    const saved = await api(p.name ? "PUT" : "POST", p.name ? `/api/skills/${encodeURIComponent(p.name)}` : "/api/skills", fields);
    if (mine !== visit) return;
    shell.changes++; // a board read before this does not know the playbook
    const i = state.board.skills.findIndex((s) => s.name === saved.name);
    if (i >= 0) state.board.skills[i] = saved; else state.board.skills.unshift(saved);
    const agent = agentById(state.selected);
    if (!p.name && agent && state.draft) state.draft.skills = [...state.draft.skills, saved.name];
    if (!p.name) state.skillFilter = ""; // so the new row shows and takes focus
    state.playbook = null;
    toast(playbookNews(saved, p.name ? null : agent), "good");
    await refreshBoard(); // agents running the older text now show it as a change to save
    renderRoom();
    document.querySelector(`[data-keep="skill-${CSS.escape(saved.name)}"]`)?.focus();
  } catch (e) {
    if (e.signedOut || mine !== visit) return;
    p.busy = false; p.error = e.message;
    renderRoom();
  }
}

function playbookNews(saved, pickedFor) {
  if (pickedFor) return `${saved.title} is saved and picked for ${pickedFor.name}. Press ${saveLabel(pickedFor)} to give it to ${pickedFor.name}.`;
  const users = state.board.agents.filter((a) => a.deployedSkills.includes(saved.name)).map((a) => a.name);
  return users.length ? `Saved. ${users.join(", ")} will follow the new version after you press Save changes on ${users.length === 1 ? users[0] : "each"}.` : "Saved.";
}

async function deletePlaybook() {
  const p = state.playbook;
  if (p.busy) return;
  const title = skillByName(p.name)?.title || p.title;
  p.busy = true; p.error = ""; renderRoom();
  const mine = visit;
  try {
    await api("DELETE", `/api/skills/${encodeURIComponent(p.name)}`);
    if (mine !== visit) return;
    shell.changes++;
    state.board.skills = state.board.skills.filter((s) => s.name !== p.name);
    syncDrafts();
    state.playbook = null;
    toast(`${title} deleted.`);
    renderRoom();
    document.querySelector('[data-keep="add-playbook"]')?.focus();
  } catch (e) {
    if (e.signedOut || mine !== visit) return;
    Object.assign(p, { busy: false, confirmDelete: false, error: e.message });
    renderRoom();
  }
}

function diffLine(c) {
  const parts = [];
  const join = (xs) => xs.join(", ");
  if (c.addRepos.length) parts.push(["will join ", join(c.addRepos)]);
  if (c.dropRepos.length) parts.push(["will leave ", join(c.dropRepos)]);
  if (c.againRepos.length) parts.push(["will connect again to ", join(c.againRepos)]);
  if (c.addSkills.length) parts.push(["will learn ", join(c.addSkills.map(titleOf))]);
  if (c.dropSkills.length) parts.push(["will stop ", join(c.dropSkills.map(titleOf))]);
  if (c.updateSkills.length) parts.push(["will follow the new version of ", join(c.updateSkills.map(titleOf))]);
  if (c.updateOrders && !c.orders) parts.push(["will follow ", "the new standing instructions"]);
  if (c.addTools.length) parts.push(["will read ", join(c.addTools.map(sees.toolName))]);
  if (c.dropTools.length) parts.push(["will stop reading ", join(c.dropTools.map(sees.toolName))]);
  if (c.addAccounts.length) parts.push(["will look at ", join(c.addAccounts.map(sees.accountName))]);
  if (c.dropAccounts.length) parts.push(["will stop looking at ", join(c.dropAccounts.map(sees.accountName))]);
  if (c.hears) parts.push(["", "who hears about it"]);
  if (c.againAccounts) parts.push(["will try again: ", "AWS accounts"]);
  if (c.againTools) parts.push(["will try again: ", "other tools"]);
  if (c.orders) parts.push(["", "new instructions"]);
  if (c.review) parts.push(["checking every change: ", state.draft.codeReview ? "on" : "off"]);
  if (c.model) parts.push(["will use ", models.nameOf(state.draft.model, agentById(state.selected))]);
  if (c.name) parts.push(["new name: ", state.draft.name.trim()]);
  return parts;
}

const saveLabel = (agent) => (agent.status === "draft" ? "Start agent" : agent.status === "error" ? "Try again" : "Save changes");

function renderFoot(agent, c) {
  const parts = diffLine(c);
  const busy = isDeploying(agent);
  const saving = busy && rules.onlyModel(c, agent); // nothing starts again for that
  const label = saving ? "Saving…" : busy ? "Starting…" : saveLabel(agent);
  const unlinked = c.any ? "" : agent.deployedRepos.map((name) => rules.slackLeft(state.board.repos.find((r) => r.name === name), agent)).find(Boolean);
  const idle = busy || !(c.any || unlinked); // aria-disabled, not disabled, so the keyboard stays on the button
  return h("div", { class: "sheet-foot", id: "sheet-foot" },
    h("p", { class: "diff" }, saving ? "Saving the model." : busy ? "Starting up. This can take a minute or two."
      : parts.length ? [`${state.draft.name.trim() || agent.name} `, parts.map(([a, b], i) => [i ? " · " : "", a, h("b", null, b)])]
      : unlinked ? unlinked
      : agent.status === "ready" ? "All saved. Nothing to do." : "Ready to start."),
    h("div", { class: "foot-row" },
      h("button", { class: `btn go ${busy ? "loading" : ""}`, "data-keep": "save", "data-place": "agents.start", "aria-disabled": idle ? "true" : null, onclick: () => { if (!idle) deploy(agent.id); } }, label),
      !busy && rules.unsaved(state.drafts[agent.id])
        ? h("button", { class: "btn ghost", "aria-label": `Discard your changes to ${agent.name}`, onclick: () => discardEdit(agent.id) }, "Discard") : null,
      h("button", { class: "btn ghost danger", "aria-disabled": busy ? "true" : null,
        onclick: () => busy ? toast(`${agent.name} is still starting up. You can remove it once it's done.`) : askToRemove(agent.id) }, "Remove")),
  );
}

function discardEdit(agentId) {
  const edit = state.drafts[agentId];
  const typed = structuredClone(edit.draft);
  rules.discard(edit);
  models.forget(agentId);
  renderRoom();
  document.querySelector('[data-keep="save"]')?.focus();
  toast("Your changes were discarded.", "", { label: "Undo", run: () => {
    if (state.drafts[agentId] !== edit) return; // the agent is gone
    Object.assign(edit.draft, typed);
    renderRoom();
  } }, 6000);
}

function refreshFoot() {
  const agent = agentById(state.selected);
  const foot = document.getElementById("sheet-foot");
  if (agent && foot) foot.replaceWith(renderFoot(agent, rules.changes(agent, state.draft)));
  // Islands show pending moves; re-render them without touching the sheet.
  const map = document.querySelector(".map");
  if (map) map.replaceWith(renderMap());
}

// ----------------------------------------------------------- drag and drop

let drag = null;
let pressTaken = false; // the drag code already acts on this press, so the click that follows it does nothing

// Taps, and the clicks that screen readers and voice control send, open the agent.
function openOnClick(event, agent) {
  const taken = pressTaken && event.detail !== 0;
  pressTaken = false;
  if (!taken && !agent.pending) select(agent.id, "loadout");
}

function beginDrag(event, agentId, fromRepo) {
  pressTaken = false;
  if (event.pointerType === "touch") return; // a swipe scrolls the page, a tap clicks
  const agent = agentById(agentId);
  if (event.button !== 0 || !agent || agent.pending || isDeploying(agent)) return;
  event.preventDefault(); // no text selection or native image drag
  pressTaken = true;
  const origin = event.currentTarget;
  origin.focus({ preventScroll: true });
  cancelDrag();
  drag = { agentId, fromRepo, x: event.clientX, y: event.clientY, origin, moved: false, ghost: null, over: null };
  // Window listeners: the drag survives re-renders and pointers leaving the card.
  window.addEventListener("pointermove", onDragMove);
  window.addEventListener("pointerup", onDragEnd);
  window.addEventListener("pointercancel", cancelDrag);
  window.addEventListener("blur", cancelDrag);
  window.addEventListener("keydown", onDragKey);
}

function onDragKey(event) { if (event.key === "Escape") cancelDrag(); }

// Pointer moves arrive faster than frames: do the work once per frame, with the latest position.
function onDragMove(event) {
  if (!drag) return;
  drag.latest = event;
  if (!drag.frame) drag.frame = requestAnimationFrame(() => { if (!drag) return; drag.frame = 0; dragStep(drag.latest); });
}

function dragStep(event) {
  if (!drag) return;
  if (!drag.moved && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 6) return;
  if (!drag.moved) {
    drag.moved = true;
    const agent = agentById(drag.agentId);
    drag.ghost = h("div", { class: "drag-ghost" },
      h("div", { class: "ghost-sign", hidden: true }, "No room"),
      models.figure(agent, { size: 84, eyes: "happy", motion: "walk" }), h("div", { class: "nametag" }, agent.name));
    document.body.append(drag.ghost);
    drag.origin.classList.add("lifted");
    fx.sound("pick");
    document.querySelectorAll(".island").forEach((el) => {
      const no = refusal(el.dataset.repo, drag.agentId);
      el.classList.add(no ? "drop-blocked" : "drop-ready");
      if (no) el.append(h("div", { class: "taken-stamp", "aria-hidden": "true" }, svg(ICON.lock), h("span", null, no.stamp), h("small", null, no.note)));
    });
  }
  drag.ghost.style.transform = `translate(${event.clientX - 42}px, ${event.clientY - 50}px)`;
  // Lean into the move, in whole steps, and kick up a speck of dust now and then.
  const dx = event.clientX - (drag.lastX ?? event.clientX);
  const dy = event.clientY - (drag.lastY ?? event.clientY);
  drag.lastX = event.clientX; drag.lastY = event.clientY;
  if (!reducedMotion()) {
    drag.lean = Math.max(-12, Math.min(12, (drag.lean || 0) * 0.6 + dx * 0.8));
    drag.ghost.style.setProperty("--lean", `${Math.round(drag.lean / 6) * 6}deg`);
    clearTimeout(drag.settle); // stand up straight again once the pointer rests
    const ghost = drag.ghost;
    drag.settle = setTimeout(() => { if (drag?.ghost === ghost) { drag.lean = 0; ghost.style.setProperty("--lean", "0deg"); } }, 140);
  }
  drag.travel = (drag.travel || 0) + Math.hypot(dx, dy);
  // dust falls behind the agent, clear of the sprite itself
  if (drag.travel > 34) { drag.travel = 0; fx.trail(event.clientX - Math.sign(dx || 1) * 48, event.clientY + 18); }
  const under = document.elementFromPoint(event.clientX, event.clientY); // the ghost ignores the pointer
  const island = under?.closest(".island");
  const free = island && !refusal(island.dataset.repo, drag.agentId);
  const target = free ? island.dataset.repo : island ? null : under?.closest("[data-drop='barracks']") ? "@barracks" : null;
  if (target !== drag.over) {
    document.querySelectorAll(".island.drop-over").forEach((el) => el.classList.remove("drop-over"));
    if (free) island.classList.add("drop-over");
    drag.over = target;
  }
  const denied = island && !free ? island : null;
  if (denied !== drag.denied) {
    drag.denied?.classList.remove("deny-over");
    denied?.classList.add("deny-over");
    drag.denied = denied;
    setGhostMood(!!denied);
  }
}

// The dragged agent shakes its head with X eyes while it is over a project it can't join.
function setGhostMood(denied) {
  if (!drag?.ghost) return;
  drag.ghost.classList.toggle("denied", denied);
  drag.ghost.querySelector(".agent-sprite").replaceWith(
    models.figure(agentById(drag.agentId) || {}, { size: 84, eyes: denied ? "dizzy" : "happy", motion: denied ? "shake" : "walk" }));
  drag.ghost.querySelector(".ghost-sign").hidden = !denied;
}

// Dropped where it can't go: buzz, shake "no", then walk back to where it came from.
function refuseDrop(d, no) {
  ClickSounds.fail();
  toast(no.message, "bad");
  const ghost = d.ghost;
  if (!ghost || reducedMotion()) { ghost?.remove(); return; }
  d.ghost = null; // keep it on screen after the drag ends
  const from = ghost.style.transform;
  const origin = d.origin.isConnected ? d.origin : document.querySelector(`[data-agent="${d.agentId}"]`);
  if (!origin) { ghost.remove(); return; }
  const box = origin.getBoundingClientRect();
  const home = `translate(${box.left + box.width / 2 - 42}px, ${box.top + box.height / 2 - 50}px)`;
  const shake = [0, -10, 10, -8, 8, -4, 0].map((dx) => ({ transform: `${from} translateX(${dx}px)` }));
  ghost.animate(shake, { duration: 420, easing: "ease-in-out" }).finished
    .then(() => ghost.animate([{ transform: from }, { transform: home, opacity: 0.2 }], { duration: 420, easing: "cubic-bezier(0.34, 1.56, 0.64, 1)" }).finished)
    .catch(() => {})
    .finally(() => ghost.remove());
}

function onDragEnd(event) {
  if (drag?.moved) dragStep(event); // the release point decides the target
  const d = drag;
  if (d) d.ending = true; // onDragEnd decides what happens to the ghost
  cancelDrag();
  if (!d) return;
  if (!d.moved) { select(d.agentId, "loadout"); return; }
  try {
    const no = d.denied && refusal(d.denied.dataset.repo, d.agentId);
    if (no) refuseDrop(d, no);
    else if (d.denied) assign(d.agentId, d.denied.dataset.repo); // freed while dragging
    else if (d.over && d.over !== "@barracks") assign(d.agentId, d.over);
    else if (d.over === "@barracks" && d.fromRepo) unassign(d.agentId, d.fromRepo);
  } finally {
    d.ghost?.remove();
  }
}

function cancelDrag() {
  window.removeEventListener("pointermove", onDragMove);
  window.removeEventListener("pointerup", onDragEnd);
  window.removeEventListener("pointercancel", cancelDrag);
  window.removeEventListener("blur", cancelDrag);
  window.removeEventListener("keydown", onDragKey);
  if (!drag) return;
  clearTimeout(drag.settle);
  cancelAnimationFrame(drag.frame);
  drag.origin.classList.remove("lifted");
  if (drag.ghost && !drag.ending) drag.ghost.remove();
  document.querySelectorAll(".drop-ready, .drop-over, .drop-blocked, .deny-over").forEach((el) => el.classList.remove("drop-ready", "drop-over", "drop-blocked", "deny-over"));
  document.querySelectorAll(".taken-stamp").forEach((el) => el.remove());
  drag = null;
  if (renderLater) { renderLater = false; renderRoom(); }
}

function assign(agentId, repo) {
  const agent = agentById(agentId);
  if (!agent) return; // dismissed in another tab
  const no = refusal(repo, agentId);
  if (no) {
    ClickSounds.fail();
    toast(no.message, "bad");
    document.querySelectorAll(`[data-agent="${agentId}"] .agent-sprite, .sheet-head .agent-sprite`).forEach((el) => {
      el.classList.remove("shake-once"); void el.getBoundingClientRect(); el.classList.add("shake-once");
    });
    return;
  }
  if (state.selected !== agentId) select(agentId);
  if (!state.draft) return;
  const leaving = state.draft.repos.filter((r) => r !== repo);
  const arriving = !state.draft.repos.includes(repo);
  state.draft.repos = [repo]; // one repository per agent: assigning moves the agent
  if (arriving) rules.hear(state.draft, state.board.repos); // this project has its own channels
  state.tab = "loadout";
  renderRoom();
  // "Send … here" is gone once pressed: starting or saving is the next step.
  if (document.activeElement === document.body) document.querySelector('[data-keep="save"]')?.focus({ preventScroll: true });
  if (arriving) landOn(agentId, repo);
  if (fromSetup !== agentId && (!agent.deployedRepos.includes(repo) || leaving.length)) {
    toast(`${agent.name} is heading to ${repo}${leaving.length ? ` and leaving ${leaving.join(", ")}` : ""}. Check what it can do, then press ${saveLabel(agent)}.`);
  }
}

// The agent drops onto the repository's platform, squashes, and kicks up dust.
function miniOn(agentId, repo) {
  return document.querySelector(`.island[data-repo="${CSS.escape(repo)}"] [data-mini="${CSS.escape(agentId)}"]`);
}

function landOn(agentId, repo) {
  const el = miniOn(agentId, repo);
  if (!el) return;
  fx.sound("land");
  if (reducedMotion()) return;
  fx.replay(el, "land");
  setTimeout(() => { if (el.isConnected) fx.dust(...fx.feet(el.querySelector(".agent-sprite"))); }, 240);
}

function unassign(agentId, repo) {
  if (!agentById(agentId)) return;
  if (state.selected !== agentId) select(agentId);
  state.draft.repos = state.draft.repos.filter((r) => r !== repo);
  rules.hear(state.draft, state.board.repos);
  renderRoom();
}

// --------------------------------------------------------------- actions

// Adding an agent shows it at once in a "getting ready" state; if the server says no, it
// disappears again and the name is put back so nothing is lost.
let tempCount = 0;
async function onRecruit(event) {
  event.preventDefault();
  const name = String(new FormData(event.target).get("name")).trim();
  if (!name) return;
  const temp = { id: `pending-${++tempCount}`, name, pending: true, status: "draft", skills: [], orders: "", codeReview: true,
    repos: [], deployedRepos: [], deployedSkills: [], staleSkills: [], error: "", agentSpaceId: "", consoleUrl: "", busy: false };
  state.recruiting = false;
  state.board.agents.push(temp);
  state.spawned = temp.id;
  renderRoom();
  state.spawned = null;
  fx.sound("recruit");
  const mine = visit;
  try {
    const agent = await api("POST", "/api/agents", { name });
    if (mine !== visit) return;
    shell.changes++; // a board read before this does not know the agent
    state.recruitName = "";
    const i = state.board.agents.findIndex((a) => a.id === temp.id);
    if (i >= 0) state.board.agents[i] = agent; else state.board.agents.push(agent);
    select(agent.id, "loadout");
    const card = document.querySelector(`.agent-card[data-agent="${CSS.escape(agent.id)}"]`);
    card?.focus({ preventScroll: true });
    if (card) setTimeout(() => card.isConnected && fx.sparkle(card.getBoundingClientRect(), 14), 100);
    toast(`${agent.name} joined your team. ${byHand("Drag them onto a project.", "Next, send them to a project.")}`, "good");
  } catch (e) {
    if (mine !== visit) return;
    state.board.agents = state.board.agents.filter((a) => a.id !== temp.id);
    state.recruiting = true;
    state.recruitName = name;
    renderRoom();
    document.getElementById("recruit-name")?.focus();
    report(e, `${name} couldn't join just now. `);
  }
}

// The first agent of a project, from Setup: everything is filled in, so one press on "Start agent" is
// enough. `id`: an agent that was made before and works on nothing yet.
let fromSetup = "";
const FIRST_NAME = "Pixel";
async function firstAgent(repo, id) {
  let agent = agentById(id);
  if (!agent) {
    const mine = visit;
    agent = await api("POST", "/api/agents", { name: rules.freeName(FIRST_NAME, state.board.agents) });
    if (mine !== visit) return;
    shell.changes++;
    state.board.agents.push(agent);
  }
  await refreshBoard();
  if (!agentById(agent.id)) return;
  fromSetup = agent.id;
  openAgent(agent.id);
  assign(agent.id, repo);
  state.draft.skills = rules.withRecommended(state.draft.skills, state.board.skills);
  renderRoom();
  const name = document.getElementById("agent-name");
  name?.focus();
  name?.select();
}

function openAgent(id) {
  go("agents");
  openScreen(); // at once, so the panel is there when this returns
  select(id, "loadout");
}

function startAgain(id) {
  const agent = agentById(id);
  if (!agent) return;
  state.drafts[id] ||= rules.openEdit(agent, state.board.skills);
  deploy(id);
}

Object.assign(shell, { addProject: (then) => openImport({ then }), addAgent: firstAgent, openAgent, startAgent: startAgain });

// Each agent starts on its own: starting one never waits for, or blocks, another.
async function deploy(agentId) {
  const agent = agentById(agentId);
  if (!agent || isDeploying(agent)) return;
  models.forget(agentId);
  const edit = state.drafts[agentId];
  edit.sent = rules.edits(edit);
  // The revision lets the server refuse an edit that started from an older version.
  const body = rules.unsaved(edit) ? { ...edit.sent, revision: edit.revision } : {};
  // So does the list the channels were chosen from: a project's channels have no revision of their own.
  if (body.channels && edit.draft.heard) body.heard = { channels: edit.draft.heard.channels, mentions: edit.draft.heard.mentions };
  if (body.model && edit.draft.priceUnknownOk) body.priceUnknownOk = true;
  const onlyModel = rules.onlyModel(rules.changes(agent, edit.draft), agent);
  state.deploying.add(agentId);
  if (fromSetup === agentId && state.view === "agents") go("setup"); // its step shows how far it is
  fromSetup = "";
  renderRoom();
  const mine = visit;
  try {
    const updated = await api("PUT", `/api/agents/${agentId}`, body);
    if (mine !== visit) return;
    state.deploying.delete(agentId);
    // The board may have been replaced by a poll while deploying.
    const i = state.board.agents.findIndex((a) => a.id === agentId);
    if (i >= 0) state.board.agents[i] = updated;
    syncDrafts();
    if (edit.sent.channels || edit.sent.mentions) heardBy(updated, edit);
    edit.sent = {};
    rules.forgetNews(edit);
    if (onlyModel) toast(`Saved. ${MODEL_SAYS.applies}`, "good");
    else toast(`${updated.name} is ready to help${updated.deployedRepos.length ? ` on ${updated.deployedRepos.join(", ")}` : ""}.`, "good");
    renderRoom();
    const shown = state.selected === agentId ? ", .sheet-head .agent-sprite" : "";
    document.querySelectorAll(`[data-agent="${CSS.escape(agentId)}"] .agent-sprite${shown}`).forEach((el) => el.classList.add("cheer"));
    if (!onlyModel) celebrateDeploy(updated);
    if (state.view === "setup") setup.refresh();
    if ("tools" in body) refreshBoard(); // the fixes of its project wait for a person now, or no longer
  } catch (e) {
    if (mine !== visit) return;
    state.deploying.delete(agentId);
    report(e);
    await refreshBoard({ tell: e.status !== 409 }); // a refused save already said it
    renderRoom();
    if (state.view === "setup") setup.refresh();
    if (e.status === 409 && state.selected === agentId) document.getElementById("edit-news")?.scrollIntoView({ block: "center" });
  }
}

// The project has the channels now. What was ticked while the save ran stays an edit.
function heardBy(agent, edit) {
  const { channels: ids, mentions } = edit.sent, typed = rules.hearsOf(edit.draft, state.board.repos);
  const repo = state.board.repos.find((r) => r.name === agent.repos[0]);
  if (repo) Object.assign(repo, { channels: ids.map(channels.find).filter(Boolean), mentions });
  rules.hear(edit.draft, state.board.repos, typed);
  shell.changes++;
  sees.refresh();
}

// The deploy is the big moment: a beam of light drops onto each repository the
// agent now works on, the agent materialises in it, and confetti flies.
function celebrateDeploy(agent) {
  fx.sound("deploy");
  if (reducedMotion()) return;
  const minis = agent.deployedRepos.map((repo) => miniOn(agent.id, repo)).filter(Boolean);
  for (const mini of minis) {
    fx.beam(mini.closest(".platform").getBoundingClientRect());
    fx.replay(mini, "materialize");
    setTimeout(() => { if (mini.isConnected) fx.confetti(...fx.feet(mini.querySelector(".agent-sprite"))); }, 420);
  }
  if (!minis.length && state.selected === agent.id) {
    const head = document.querySelector(".sheet-head .agent-sprite");
    if (head) fx.confetti(...fx.feet(head), 30);
  }
}

function askToRemove(agentId) {
  state.confirm = agentId;
  renderRoom();
  document.querySelector(".confirm-dialog .btn:not(.danger)")?.focus();
}

function closeConfirm() {
  if (state.removing) return; // the answer belongs to this dialog
  state.confirm = null;
  renderRoom();
  document.querySelector(".sheet .btn.danger")?.focus();
}

function renderConfirm() {
  const agent = agentById(state.confirm);
  if (!agent) { state.confirm = null; return null; }
  const busy = state.removing;
  return drawerBack(closeConfirm,
    h("div", { class: "drawer frame confirm-dialog", role: "alertdialog", "aria-modal": modal(), "aria-busy": busy ? "true" : null,
      "aria-labelledby": "confirm-title", "aria-describedby": "confirm-text" },
      h("div", { class: "drawer-body" },
        models.figure(agent, { size: 64, eyes: "hollow", seed: agent.id }),
        h("h2", { id: "confirm-title" }, `Say goodbye to ${agent.name}?`),
        h("p", { id: "confirm-text" }, `${agent.name}, what they can do and your chats with them will be removed for good. This can't be undone.`),
        h("div", { class: "foot-row" },
          h("button", { class: "btn", type: "button", disabled: busy, onclick: closeConfirm }, `Keep ${agent.name}`),
          h("button", { class: `btn danger ${busy ? "loading" : ""}`, type: "button", "aria-disabled": busy ? "true" : null,
            "data-keep": "confirm-remove", onclick: () => dismiss(agent.id) }, busy ? "Removing…" : `Remove ${agent.name}`)))));
}

// One removal per confirmation: the dialog stays, busy, until the server answers.
async function dismiss(agentId) {
  if (state.removing) return;
  const agent = agentById(agentId);
  state.removing = true;
  renderRoom();
  const mine = visit;
  try {
    await api("DELETE", `/api/agents/${agentId}`);
    if (mine !== visit) return;
    shell.changes++;
    state.removing = false;
    state.confirm = null;
    fx.sound("dismiss");
    document.querySelectorAll(`.agent-card[data-agent="${CSS.escape(agentId)}"] .agent-sprite, [data-mini="${CSS.escape(agentId)}"] .agent-sprite, .sheet-head .agent-sprite`)
      .forEach((el) => fx.disintegrate(el));
    state.board.agents = state.board.agents.filter((a) => a.id !== agentId);
    delete state.drafts[agentId];
    toast(`${agent.name} left your team.`);
    closeSheet();
  } catch (e) {
    if (mine !== visit) return;
    state.removing = false;
    state.confirm = null;
    report(e);
    renderRoom();
    keepFocusHere(".sheet .btn.danger", "#content");
  }
}

// Removing is instant and can be undone for a few seconds; only then is it made final.
const hiddenRepos = new Map(); // name -> the removal still waiting: its timer and its message with "Undo"
function removeRepo(name) {
  const timer = setTimeout(async () => {
    try {
      await api("DELETE", `/api/repos/${encodeURIComponent(name)}`);
      shell.changes++;
      if (state.board) state.board.repos = state.board.repos.filter((r) => r.name !== name);
      const row = importState.repos?.find((r) => r.name === name);
      if (row) row.imported = false;
    } catch (e) { if (state.board) report(e); }
    hiddenRepos.delete(name);
    renderRoom();
  }, 7000); // after the message has gone, so an Undo in its last moment still counts
  const removal = { timer };
  hiddenRepos.set(name, removal);
  renderRoom();
  keepFocusHere(".drawer button", '.map-head [data-opens="import"]', "#content");
  removal.message = toast(`${name} removed.`, "", { label: "Undo", run: () => keepRepo(name) }, 6000);
}

// Whoever leaves while "Undo" is still shown has removed it all the same.
function finishRemovals() {
  for (const [name, { timer, message }] of hiddenRepos) {
    clearTimeout(timer);
    message?.remove();
    callApi("DELETE", `/api/repos/${encodeURIComponent(name)}`, undefined, { keepalive: true }).catch(() => {});
    if (state.board) state.board.repos = state.board.repos.filter((r) => r.name !== name);
  }
  hiddenRepos.clear();
}
window.addEventListener("pagehide", finishRemovals);

function keepRepo(name) {
  clearTimeout(hiddenRepos.get(name)?.timer);
  hiddenRepos.get(name)?.message?.remove();
  hiddenRepos.delete(name);
  renderRoom();
}

// ---------------------------------------------------------------- import

// `privateVisible`: GitHub shows private projects too, null until the list has come (see rules.addByNameHint).
// `askNumber`: GitHub couldn't find the typed name, so the form asks for its number.
// `then`: Setup waits for one project; the dialog closes once it is added. `added`: something was.
const importState = { loading: false, repos: null, privateVisible: null, keyRefused: false, error: "", filter: "", name: "", number: "", askNumber: false, then: null, added: false };

function openImport({ then = null } = {}) {
  // Ask GitHub again each time: the list may have changed, or the last try failed.
  Object.assign(importState, { loading: false, repos: null, privateVisible: null, keyRefused: false, error: "", filter: "", name: "", number: "", askNumber: false, then, added: false });
  state.importOpen = true;
  renderRoom();
  document.querySelector(".drawer button")?.focus();
}

function closeImport() {
  const { then, added } = importState;
  state.importOpen = false;
  renderRoom();
  (document.querySelector('.map-head [data-opens="import"], [data-opens="import"]') || document.querySelector('[data-keep="card-github"], [data-keep="setup-more"]'))?.focus();
  if (then && added) then();
}

window.addEventListener("keydown", (e) => {
  const dialog = document.querySelector(".drawer");
  if (e.key === "Tab" && dialog) {
    // Keyboard focus stays inside an open dialog. What a closed fold hides cannot take it.
    const items = [...dialog.querySelectorAll("button, input, select, textarea, a[href], summary, [tabindex]:not([tabindex='-1'])")].filter((el) => !el.disabled && el.offsetParent && !el.closest("details:not([open]) > :not(summary)"));
    const first = items[0], last = items.at(-1);
    if (!dialog.contains(document.activeElement)) { e.preventDefault(); first?.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    return;
  }
  if (e.key !== "Escape") return;
  if (state.confirm) closeConfirm();
  else if (state.playbook) { if (state.playbook.confirmClose) keepWriting(); else closePlaybook(); }
  else if (actionsState.open) closeActions();
  else if (state.importOpen) closeImport();
  else DIALOGS.find((d) => d.isOpen())?.close();
});

// Dialogs of the other modules, drawn over whatever screen is open.
const DIALOGS = [channels, policy, setup.dialog, getapp];

// ------------------------------------------------ alerts from GitHub Actions

// The secret is kept only here, and only while the dialog is open: the server never shows it again.
const actionsState = { open: false, loading: false, loadError: "", saveError: "", url: "", configured: false, last: null,
  secret: "", busy: false, replacing: false };

function openActions() {
  Object.assign(actionsState, { open: true, loading: true, loadError: "", saveError: "", secret: "", busy: false, replacing: false });
  renderRoom();
  document.querySelector(".actions-dialog button")?.focus();
  loadActions();
}

async function loadActions() {
  try {
    const hook = await api("GET", "/api/github/webhook");
    Object.assign(actionsState, { url: hook.url, configured: hook.configured, last: hook.lastDelivery });
  } catch (e) { if (!e.signedOut) actionsState.loadError = e.message; }
  actionsState.loading = false;
  if (actionsState.open) renderRoom();
}

function closeActions() {
  if (actionsState.busy) return; // the secret on its way belongs to this dialog
  Object.assign(actionsState, { open: false, secret: "" });
  renderRoom();
  document.querySelector('.map-head [data-opens="actions"]')?.focus();
}

// A replaced secret stops alerts until it is pasted in GitHub, so replacing asks first.
function askToReplace(replacing) {
  actionsState.replacing = replacing;
  renderRoom();
  document.querySelector(".actions-dialog .make-secret")?.focus();
}

async function makeSecret() {
  if (actionsState.busy) return;
  Object.assign(actionsState, { busy: true, saveError: "", replacing: false });
  renderRoom();
  const mine = visit;
  try {
    const made = await api("POST", "/api/github/webhook");
    if (mine !== visit) return; // the secret goes with the person who asked for it
    Object.assign(actionsState, { url: made.url, secret: made.secret, configured: true });
    state.board.github.actionsHook = true;
  } catch (e) {
    if (mine !== visit) return;
    if (!e.signedOut) actionsState.saveError = e.message;
  }
  actionsState.busy = false;
  renderRoom();
  document.querySelector(actionsState.secret ? ".actions-dialog .copy-secret" : ".actions-dialog .make-secret")?.focus();
}

function secretStep(s) {
  if (s.secret) {
    return [h("span", { class: "hint" }, "Paste this as the Webhook secret, then press Save changes in GitHub. It won't be shown again."),
      copyRow(s.secret, "Copy the webhook secret", "copy-secret")];
  }
  if (s.replacing) {
    return [h("span", { class: "hint", id: "replace-text" }, "Replace the secret? Alerts stop until you paste the new one in GitHub."),
      h("div", { class: "foot-row" },
        h("button", { class: "btn", type: "button", onclick: () => askToReplace(false) }, "Keep it"),
        h("button", { class: "btn make-secret", type: "button", "aria-describedby": "replace-text", onclick: makeSecret }, "Replace secret"))];
  }
  return [h("span", { class: "hint" }, s.configured
    ? "A secret is already set. Replace it only if it was lost."
    : "GitHub also needs a secret, so that only GitHub can send alerts here."),
  h("div", null, h("button", { class: `btn make-secret ${s.busy ? "loading" : ""}`, type: "button", "data-keep": "make-secret", "aria-disabled": s.busy ? "true" : null,
    onclick: s.configured ? () => askToReplace(true) : makeSecret },
  s.busy ? "Making it…" : s.configured ? "Replace secret" : "Create secret")),
  s.saveError ? [h("p", { class: "error-text", role: "alert" }, s.saveError), askAbout({ error: s.saveError, place: "agents.actions" })] : null];
}

const DELIVERY_CLASS = { quiet: "hint", good: "notice", bad: "error-text" };

function renderActions() {
  const s = actionsState;
  const ready = !s.loading && !s.loadError;
  const last = rules.lastDelivery(s.last);
  // A click beside the dialog must not throw away a secret that is shown only once.
  return drawerBack(() => { if (!s.secret) closeActions(); },
    h("div", { class: "drawer frame actions-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "actions-title" },
      h("header", null, h("h2", { id: "actions-title" }, "Alerts from GitHub Actions"), h("button", { class: "btn ghost small", onclick: closeActions }, "Close")),
      h("div", { class: "drawer-body", "aria-busy": s.loading ? "true" : null },
        h("p", null, "When a workflow run fails on one of your projects, GitHub tells that project's agent, and it starts finding out what went wrong."),
        s.loading ? h("p", { class: "hint", role: "status" }, "Looking up the connection…") : null,
        s.loadError ? [h("p", { class: "error-text", role: "alert" }, s.loadError), askAbout({ error: s.loadError, place: "agents.actions" })] : null,
        ready ? h("div", { class: "steps" },
          h("div", null,
            h("strong", null, "1. Turn on your GitHub App's webhook"),
            h("span", { class: "hint" }, "In GitHub, open Settings (your organization's, or your own if the app is yours), then Developer settings, GitHub Apps, your app, and Edit. Under Webhook, tick Active and paste this Webhook URL:"),
            copyRow(s.url, "Copy the webhook URL"),
            secretStep(s)),
          h("div", null,
            h("strong", null, "2. Let it see workflow runs"),
            h("span", { class: "hint" }, "Under Permissions, set Actions to Read-only. Under Subscribe to events, tick Workflow runs. Save, then accept the new permission where the app is installed.")),
          h("div", null,
            h("strong", null, "3. That's all"),
            h("span", { class: "hint" }, "From now on, a failed run on a project goes to that project's agent. Projects without a started agent are skipped. An agent started before this was set up gets its webhook the next time you save a change to it. Reopen this dialog to see GitHub's first check-in."))) : null,
        ready ? h("p", { class: DELIVERY_CLASS[last.tone] }, last.text) : null)));
}

function importRows() {
  const all = importState.repos || [];
  const needle = importState.filter.trim().toLowerCase();
  const found = needle ? all.filter((r) => `${r.name} ${r.description || ""}`.toLowerCase().includes(needle)) : all;
  return h("div", { class: "repo-list" },
    found.map((r) => h("div", { class: "repo-row" },
      h("div", null, h("strong", null, r.name), h("span", null, r.description || r.language || "No description yet")),
      importAction(r))),
    importState.repos && !all.length ? h("p", { class: "hint" }, rules.noProjectsText(importState.privateVisible, importState.keyRefused)) : null,
    all.length && !found.length ? h("p", { class: "hint", role: "status" }, `No project matches “${importState.filter.trim()}”.`) : null);
}

// Added projects can be taken off again from here, the same way as from their card.
function importAction(r) {
  const keep = `import-${r.name}`; // one focus key for Add and Remove, so focus stays on the row
  if (hiddenRepos.has(r.name)) {
    return h("button", { class: "btn small", "aria-label": `Add ${r.name} back`, "data-keep": keep, onclick: () => keepRepo(r.name) }, "Add");
  }
  if (!r.imported) {
    return h("button", { class: "btn small", "aria-label": `Add ${r.name}`, "data-keep": keep, onclick: (e) => importRepo({ name: r.name }, e.currentTarget) }, "Add");
  }
  const holder = holderOf(r.name);
  return h("div", { class: "row-added" }, h("span", { class: "label" }, svg(ICON.check), "Added"),
    h("button", { class: "btn ghost small", "aria-label": `Remove ${r.name}`, "data-keep": keep, "aria-disabled": holder ? "true" : null,
      title: holder ? removeFirst(holder, r.name) : null,
      onclick: () => holder ? toast(removeFirst(holder, r.name)) : removeRepo(r.name) }, "Remove"));
}

function renderImport() {
  if (!importState.repos && !importState.loading && !importState.error) loadImportable();
  const { owner } = state.board.github;
  const hidden = importState.privateVisible === false; // GitHub shows public projects only, so the name comes first
  const byName = renderAddByName(owner, hidden);
  return drawerBack(closeImport,
    h("div", { class: "drawer frame import-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "import-title" },
      h("header", null, h("h2", { id: "import-title" }, importState.then ? "Choose a project" : "Add a project"), h("button", { class: "btn ghost small", type: "button", onclick: closeImport }, importState.then ? "Close" : "Done")),
      h("div", { class: "drawer-body", "aria-busy": importState.loading ? "true" : null },
        hidden ? byName : null,
        importState.loading ? h("p", { class: "hint", role: "status" }, "Looking up your projects…") : null,
        importState.error ? h("div", { class: "banner bad", role: "alert" }, h("p", null, importState.error),
          h("button", { class: "btn small", type: "button", onclick: () => openImport({ then: importState.then }) }, "Try again"), askAbout({ error: importState.error })) : null,
        (importState.repos?.length || 0) > FILTER_FROM
          ? h("input", { class: "input", type: "search", placeholder: "Find a project", "aria-label": "Find a project", value: importState.filter,
              "data-keep": "import-filter", oninput: (e) => { importState.filter = e.target.value; $app.querySelector(".repo-list")?.replaceWith(importRows()); } })
          : null,
        hidden && importState.repos?.length ? h("h3", null, "Public projects") : null,
        importRows()),
      hidden ? null : byName));
}

// The name is enough, unless GitHub can't show the project; then its number too, with the command that prints it.
function renderAddByName(owner, first) {
  const ask = importState.askNumber;
  return h(first ? "section" : "footer", { class: `import-foot ${first ? "first" : ""}` },
    h("div", null,
      h("h3", null, first ? "Type its name" : "Not in the list?"),
      h("p", { class: "hint", id: "add-by-name-hint" }, ask
        ? "GitHub can't show this project to us. Add its number, the ID GitHub gives every project, and press Add again."
        : rules.addByNameHint(importState.privateVisible, importState.keyRefused))),
    h("form", { class: `manual ${ask ? "with-number" : ""}`, onsubmit: addByName },
      h("input", { class: "input", name: "name", placeholder: "Project name", required: true, "aria-label": "Project name",
        "aria-describedby": "add-by-name-hint", autocomplete: "off", spellcheck: "false", value: importState.name, "data-keep": "import-name",
        oninput: (e) => {
          importState.name = e.target.value;
          const command = $app.querySelector(".import-foot .command");
          if (command) command.textContent = rules.numberCommand(owner, importState.name);
        } }),
      ask ? h("input", { class: "input num", name: "id", placeholder: "Number", inputmode: "numeric", "aria-label": "Project number",
        "aria-describedby": "add-by-name-hint", pattern: "[0-9]+", autocomplete: "off", value: importState.number, "data-keep": "import-id",
        oninput: (e) => { importState.number = e.target.value; } }) : null,
      h("button", { class: `btn ${first ? "go" : ""}`, type: "submit", "data-keep": "import-add" }, "Add")),
    ask ? h("details", { class: "more", "data-keep": "import-help" },
      h("summary", null, "How do I find it?"),
      h("p", null, "Ask someone who can open the project on GitHub to run this on their computer. It prints the number."),
      h("code", { class: "command" }, rules.numberCommand(owner, importState.name))) : null);
}

async function addByName(e) {
  e.preventDefault();
  const name = importState.name.trim();
  const id = importState.askNumber ? importState.number.trim() : "";
  const asked = importState.askNumber;
  await importRepo(id ? { name, id } : { name }, e.currentTarget.querySelector("[type=submit]"), (error) => {
    if (!error) Object.assign(importState, { name: "", number: "", askNumber: false });
    else if (rules.asksForNumber(error)) importState.askNumber = true;
  });
  if (importState.askNumber && !asked) $app.querySelector('[data-keep="import-id"]')?.focus();
}

async function loadImportable() {
  importState.loading = true;
  try {
    const found = await api("GET", "/api/github/repos");
    Object.assign(importState, { repos: found.repos, privateVisible: found.privateVisible, keyRefused: Boolean(found.keyRefused), error: "" });
  } catch (e) { importState.error = e.message; }
  importState.loading = false;
  if (state.importOpen) renderRoom();
}

// `settle(error)` sees how it went (null when added) before the room is drawn again.
async function importRepo(body, button, settle = () => {}) {
  if (button.classList.contains("loading")) return;
  button.classList.add("loading");
  button.setAttribute("aria-disabled", "true");
  button.textContent = "Adding…";
  const removed = [...hiddenRepos.keys()].find((name) => name.toLowerCase() === body.name.toLowerCase());
  if (removed) { // added again while its removal waits: it stays
    clearTimeout(hiddenRepos.get(removed).timer);
    hiddenRepos.get(removed).message?.remove();
    hiddenRepos.delete(removed);
  }
  const mine = visit;
  try {
    const repo = await api("POST", "/api/repos", body);
    if (mine !== visit) return;
    shell.changes++;
    const known = state.board.repos.findIndex((r) => r.name === repo.name);
    if (known >= 0) state.board.repos[known] = { ...state.board.repos[known], ...repo };
    else { state.board.repos.push(repo); state.arrived = repo.name; }
    const row = importState.repos?.find((r) => r.name === repo.name);
    if (row) row.imported = true;
    if (!importState.then) toast(`${repo.name} was added.`, "good"); // Setup says it itself
    settle(null);
    importState.added = true;
    if (importState.then && state.importOpen) { closeImport(); state.arrived = null; return; }
  } catch (e) {
    if (mine !== visit) return;
    report(e);
    settle(e);
  }
  renderRoom();
  state.arrived = null;
}

// ------------------------------------------------------------------ talk

const chatOf = (agentId) => state.chat[agentId]
  || (state.chat[agentId] = { lines: new Map(), seen: new Set(), draft: "", ready: false, sending: false, asking: false, clearing: false, pollFailed: false });

// The plain sentence, and what AWS or the server actually said one click away, so an
// operator can pass it on (or fix it) without opening the logs.
function errorBanner(agent) {
  const said = plain(agent.error);
  const detail = agent.errorDetail || (said !== agent.error ? agent.error : "");
  const watches = rules.stillWatches(agent);
  return h("div", { class: "banner bad", role: "alert" }, h("p", null, said),
    watches ? h("p", null, `${agent.name} still looks into the alarms of ${watches}. Only your last change is missing.`) : null,
    detail ? h("details", { class: "why", "data-keep": `why-${agent.id}` }, h("summary", null, "Details"), h("code", null, detail)) : null,
    askAbout({ error: said, item: agent.id, question: `Why does ${agent.name} need a hand, and what should I do?` }));
}

function renderTalk(agent) {
  const chat = chatOf(agent.id);
  const lines = [...chat.lines.values()];
  const deployed = Boolean(agent.agentSpaceId);
  const waiting = agent.busy || chat.sending;
  const asking = chat.asking && lines.length > 0;
  const ask = (text) => sendMessage(agent.id, text);
  const quick = ["How are my projects doing?", "What changed since yesterday?", "Take a look at the newest change waiting for review"];

  const same = (a, b) => a?.role === b.role && (a.by || "") === (b.by || ""); // everyone shares one chat
  const runs = lines.map((line, i) => ({ first: !same(lines[i - 1], line), last: !same(lines[i + 1], line) }));
  const dialog = h("div", { class: "dialog", id: "dialog" },
    chat.older && lines.length ? h("p", { class: "hint older" }, "Older messages are not shown.") : null,
    lines.length ? lines.map((line, i) => renderLine(agent, line, chat, runs[i])) : h("div", { class: "empty-talk" }, renderNoLines(agent, chat)));

  const status = chat.clearing ? "Starting over…" : chat.sending ? "Sending…" : agent.busy ? `${agent.name} is answering…` : "";
  return h("div", { class: "sheet-body talk", id: "sheet-panel", role: "tabpanel", "aria-labelledby": "tab-talk" },
    dialog,
    deployed ? h("form", { class: "composer", onsubmit: (e) => {
      e.preventDefault();
      const text = e.target.elements.text.value.trim();
      if (text) ask(text);
    } },
      asking ? askNewConversation(agent, chat) : null,
      lines.length || !chat.ready ? null : h("div", { class: "quick" }, quick.map((q) => h("button", { type: "button", class: "chip-ask", onclick: () => ask(q) }, q))),
      h("div", { class: "composer-box" },
        h("label", { class: "sr", for: "talk" }, `Your message to ${agent.name}`),
        h("textarea", { id: "talk", name: "text", rows: 1, maxlength: rules.MESSAGE_MAX, value: chat.draft, "data-keep": "talk", placeholder: `Message ${agent.name}`,
          readonly: waiting || chat.clearing, "aria-busy": waiting || chat.clearing ? "true" : null, "aria-describedby": "talk-status",
          oninput: (e) => { chat.draft = e.target.value; fitComposer(e.target); if (!status) document.getElementById("talk-status").replaceChildren(composerHint(chat)); },
          // On a phone Enter is a new line and the button sends, as in other messaging apps.
          onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !touchScreen()) { e.preventDefault(); e.target.form.requestSubmit(); } } }),
        h("button", { class: `send ${waiting ? "loading" : ""}`, type: "submit", "aria-disabled": waiting ? "true" : null, "data-keep": "send",
          "aria-label": waiting ? status : `Send to ${agent.name}` }, svg(ICON.send))),
      h("div", { class: "composer-meta" },
        h("span", { id: "talk-status", role: "status" }, status || composerHint(chat)),
        lines.length && !asking ? h("button", { class: "link-btn", type: "button", "aria-disabled": waiting || chat.clearing ? "true" : null,
          title: "Clears this chat and starts over", "data-keep": "new-chat", onclick: () => askFirst(agent, chat) }, "New conversation") : null)) : null,
  );
}

const composerHint = (chat) => {
  const left = rules.roomLeft(chat.draft);
  return h("span", { class: left ? null : "kbd-hint" }, left || "Enter to send, Shift+Enter for a new line");
};

// A chat that is on its way, or could not be read, must not look like an empty one.
function renderNoLines(agent, chat) {
  const face = (eyes) => models.figure(agent, { size: 72, eyes, seed: agent.id });
  if (!agent.agentSpaceId) return [face("hollow"), h("p", null, `Start ${agent.name} first (under What it does), then you can chat.`)];
  if (chat.ready) return [face("square"), h("p", null, `${agent.name} is ready to chat. Ask anything: how things are going, what went wrong, what to do next.`)];
  if (!chat.pollFailed) return [face("square"), h("p", { role: "status" }, "Loading the chat…")];
  return [face("dizzy"), h("p", { role: "alert" }, "We couldn't load this chat."),
    h("button", { class: "btn", type: "button", "data-keep": "load-chat", onclick: async () => {
      chat.pollFailed = false;
      renderRoom();
      await loadChat(agent.id);
      keepFocus('[data-keep="load-chat"]', "#talk");
    } }, "Try again")];
}

function askFirst(agent, chat) {
  if (chat.clearing) return;
  if (agent.busy || chat.sending) { toast(`Wait for ${agent.name} to finish answering, then start a new conversation.`); return; }
  chat.asking = true;
  renderRoom();
  focusOn('[data-keep="chat-keep"]');
}

function askNewConversation(agent, chat) {
  return h("div", { class: "ask", role: "group", "aria-labelledby": "new-chat-text" },
    h("p", { id: "new-chat-text" }, `Start a new conversation? This clears the chat with ${agent.name} for everybody.`),
    h("div", { class: "button-row" },
      h("button", { class: "btn small", type: "button", "data-keep": "chat-keep", onclick: () => { chat.asking = false; renderRoom(); focusOn('[data-keep="new-chat"]'); } }, "Keep this chat"),
      h("button", { class: "btn small danger", type: "button", "data-keep": "chat-clear", onclick: () => newConversation(agent.id) }, "New conversation")));
}

// The message box grows with what is typed, up to a few lines, then scrolls.
function fitComposer(field) {
  field.style.height = "auto";
  field.style.height = `${Math.min(field.scrollHeight, 168)}px`;
}

const fullTime = new Intl.DateTimeFormat(undefined, { dateStyle: "full", timeStyle: "short" });

// Messaging-app lines: yours and your colleagues' on the right (theirs with their name), the agent's on the left with its face on the
// last bubble of a run, Crew Room notices in the middle.
function renderLine(agent, line, chat, run) {
  const fresh = chat.ready && !chat.seen.has(line.key); // arrived since the chat opened
  const base = { class: `line ${line.role} ${run.first ? "first" : ""} ${run.last ? "last" : ""} ${fresh ? "enter" : ""}`, dataset: { key: line.key } };
  if (line.role === "system") {
    // Only the newest failure offers AWS's agent: it sends the question before it once more.
    const question = [...chat.lines.values()].findLast((l) => l.role === "operator");
    const offer = question && !agent.busy && !chat.sending && line.code !== "paused" && [...chat.lines.keys()].at(-1) === line.key;
    return h("div", base, h("div", { class: "notice-col" }, h("p", { class: "notice-line", role: "note" }, line.text),
      models.renderChatNote(line, offer ? () => sendMessage(agent.id, question.text, { aws: true }) : null)));
  }
  const time = run.last && line.at ? h("time", { class: "stamp", datetime: new Date(line.at).toISOString(), title: fullTime.format(line.at) }, rules.shortTime(line.at)) : null;
  if (line.role === "operator") {
    const mine = !line.by || line.by === session.email;
    return h("div", base, h("div", { class: "col" }, !mine && run.first ? h("div", { class: "who-tag", "aria-hidden": "true" }, line.by) : null,
      h("div", { class: "bubble" }, h("span", { class: "sr" }, mine ? "You: " : `${line.by}: `), renderMarkdownLite(line.text)), time));
  }
  const working = !line.done;
  const face = run.last ? models.figure(agent, { size: 32, eyes: working ? "happy" : "square", seed: agent.id }) : h("span", { class: "face-gap", "aria-hidden": "true" });
  const bubble = line.text
    ? h("div", { class: `bubble ${working ? "typing" : ""}` }, h("span", { class: "sr" }, `${agent.name}: `), renderMarkdownLite(line.text))
    : h("div", { class: "bubble dots", role: "status" }, h("span", { class: "sr" }, `${agent.name} is working on it. `), line.doing ? h("span", { class: "doing" }, line.doing) : null, h("i"), h("i"), h("i"));
  return h("div", base, face, h("div", { class: "col" }, run.first ? h("div", { class: "who-tag", "aria-hidden": "true" }, agent.name) : null, bubble, models.renderChatNote(line, null), line.note ? h("p", { class: "notice-line", role: "note" }, line.note) : null, time));
}

let chatTimer = null;

// The server's lines replace ours: a chat cleared in another window clears here too.
async function loadChat(agentId) {
  const mine = visit;
  try {
    const data = await api("GET", `/api/agents/${agentId}/messages`);
    if (mine !== visit) return;
    const chat = chatOf(agentId);
    if (chat.clearing) return; // these are the lines being cleared
    const lines = new Map(data.messages.map((m) => [m.key, m]));
    let changed = !chat.ready || lines.size !== chat.lines.size
      || data.messages.some((m) => { const old = chat.lines.get(m.key); return !old || old.text !== m.text || old.done !== m.done || old.role !== m.role || old.doing !== m.doing || old.code !== m.code || old.note !== m.note; });
    chat.lines = lines;
    chat.older = Boolean(data.older);
    const agent = agentById(agentId);
    if (agent && agent.busy !== data.busy) { agent.busy = data.busy; changed = true; }
    if (!lines.size) chat.asking = false; // cleared in another window
    if (!chat.ready) for (const key of lines.keys()) chat.seen.add(key); // only what comes later comes in with a move
    chat.ready = true;
    chat.pollFailed = false;
    if (changed && state.selected === agentId && state.tab === "talk") renderRoom();
    for (const key of lines.keys()) chat.seen.add(key);
    pollChat(agentId, data.busy, 1500);
  } catch (e) {
    if (e.signedOut || mine !== visit) return;
    const chat = chatOf(agentId);
    const first = !chat.pollFailed;
    chat.pollFailed = true;
    if (first) report(e); // once per outage; polling goes on quietly
    if (first && !chat.ready && state.selected === agentId && state.tab === "talk") renderRoom();
    pollChat(agentId, agentById(agentId)?.busy, 3000);
  }
}

function pollChat(agentId, busy, ms) {
  if (state.selected !== agentId) return; // a late answer; the timer belongs to another chat now
  clearTimeout(chatTimer);
  if (busy && state.tab === "talk") chatTimer = setTimeout(() => loadChat(agentId), ms);
}

// `aws`: AWS's agent answers this one message. The agent keeps its model.
async function sendMessage(agentId, text, { aws = false } = {}) {
  const agent = agentById(agentId);
  const chat = chatOf(agentId);
  if (!agent || chat.sending || chat.clearing) return;
  if (agent.busy) { toast(`Wait for ${agent.name} to finish answering, then send your next message.`); return; }
  chat.sending = true;
  renderRoom();
  const dialog = document.getElementById("dialog");
  if (dialog) dialog.scrollTop = dialog.scrollHeight; // their own message comes into view
  fx.sound("send");
  const mine = visit;
  try {
    await api("POST", `/api/agents/${agentId}/messages`, aws ? { text, aws } : { text });
    agent.busy = true;
    if (chat.draft.trim() === text) chat.draft = ""; // kept until it was sent, so a failure loses nothing
  } catch (e) {
    if (mine === visit) report(e);
  } finally {
    chat.sending = false;
  }
  if (mine !== visit) return;
  if (agent.busy) await loadChat(agentId);
  renderRoom();
}

async function newConversation(agentId) {
  const agent = agentById(agentId);
  const chat = chatOf(agentId);
  if (chat.clearing) return;
  if (agent.busy || chat.sending) { toast(`Wait for ${agent.name} to finish answering, then start a new conversation.`); return; }
  Object.assign(chat, { clearing: true, asking: false });
  renderRoom();
  const mine = visit;
  try {
    await api("DELETE", `/api/agents/${agentId}/messages`);
    if (mine !== visit) return;
    chat.lines = new Map();
    toast(`New conversation started. ${agent.name} starts fresh, without your earlier messages.`, "good");
  } catch (e) {
    if (mine !== visit) return;
    report(e);
  } finally {
    chat.clearing = false;
  }
  renderRoom();
  document.getElementById("talk")?.focus();
}

// --------------------------------------------------------------- polling

let boardTimer = null;

// Brings every open edit up to date with the board. True when the agent on screen changed.
// `tell`: say so when a field was changed on both sides, wherever the page is scrolled to.
function syncDrafts(tell = false) {
  let moved = false;
  for (const [id, edit] of Object.entries(state.drafts)) {
    const agent = agentById(id);
    if (!agent) { delete state.drafts[id]; continue; }
    const { took, kept } = rules.rebase(edit, agent, state.board.skills);
    rules.rehear(edit.draft, state.board.repos);
    if (tell && kept.length) toast(`${agent.name} was changed while you were editing. See the note at the top of What it does.`, "bad");
    if (id === state.selected && took.length + kept.length) moved = true;
  }
  return moved;
}

async function refreshBoard({ tell = true } = {}) {
  try {
    const { changes } = shell, mine = visit;
    const board = await api("GET", "/api/board");
    if (!session.access || mine !== visit || changes !== shell.changes) return; // read before something was saved here
    const typing = ["orders", "name", "skill-filter"].includes(document.activeElement?.dataset?.keep) || Boolean(state.playbook);
    // An answer that was on its way during a save may be older than what the save returned.
    board.agents = board.agents.map((a) => { const have = agentById(a.id); return have?.revision > a.revision ? have : a; });
    board.agents.push(...state.board.agents.filter((a) => a.pending));
    const hearing = () => state.draft && JSON.stringify(rules.hearsOf(state.draft, state.board.repos));
    const heard = hearing();
    state.board = board;
    if (state.selected && !agentById(state.selected)) { state.selected = null; state.draft = null; }
    // The ticks on the channels are drawn again also while somebody types: the next tick starts from them.
    const moved = syncDrafts(tell) || heard !== hearing();
    session.email = board.me;
    help.turn(board.help);
    setStale("");
    // Nothing new to show: leave the page, and what is selected or open in it, alone.
    if (!drag && (moved || (!typing && JSON.stringify(board) !== shownBoard))) renderRoom();
    if (state.selected && state.tab === "talk") loadChat(state.selected); // someone else may be chatting too
  } catch (e) { // the next tick tries again
    if (!e.signedOut && state.board) setStale(e.message);
  }
}

// A slow answer is waited for, not asked again.
let refreshing = false;
async function refreshScreen() {
  if (refreshing) return;
  refreshing = true;
  try { await SCREENS[state.view]?.refresh(); } finally { refreshing = false; }
}

function startPolling() {
  stopPolling();
  boardTimer = setInterval(() => {
    if (document.hidden) return;
    refreshBoard();
    refreshScreen();
    refreshTimes();
  }, 20000);
}

function stopPolling() { clearInterval(boardTimer); clearTimeout(chatTimer); }

// ------------------------------------------------------------------ boot

// Ambient loops (stars, idle agents) rest while the tab is hidden.
document.addEventListener("visibilitychange", () => document.documentElement.classList.toggle("asleep", document.hidden));

// Back from AWS in another tab: an account the agent waits for may be linked now.
window.addEventListener("focus", async () => {
  const agent = state.view === "agents" && state.board && agentById(state.selected);
  if (agent && session.access && sees.waits(agent)) { await sees.refresh(); refreshBoard(); }
});

listen(); // the sound of every press

async function boot() {
  try {
    const res = await fetch("/api/config");
    if (!res.ok) throw new Error();
    Object.assign(config, await res.json());
  } catch {
    showBootError("We can't reach your Crew Room", "Check your connection, or try again in a minute.", boot);
    return;
  }
  // Local demo server (scripts/crew_dev.py): no Cognito, simulated AWS.
  if (config.dev && !session.access) session.save({ AccessToken: "dev" }, "operator@example.com");
  if (config.dev) window.crewDev = { signin, renderStart, state }; // lets the demo show every sign-in step
  joinTabs(toStart);
  await borrowSession();
  if (session.access) await startRoom();
  else renderStart();
}
boot();
