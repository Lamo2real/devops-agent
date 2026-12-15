// Crew Room: recruit AWS DevOps Agents, equip skills, drag them onto
// repositories, deploy, and talk to them. No framework, no build step: the
// Lambda serves these files as they are.

import { qrSvg } from "./qr.js";
import * as fx from "./fx.js";

const $app = document.getElementById("app");
const $toasts = document.getElementById("toasts");

// ---------------------------------------------------------------- helpers

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value === null || value === undefined) continue;
    if (key === "class") el.className = value;
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key.startsWith("on")) el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "value") el.value = value;
    else if (key === "style") el.style.cssText = value; // CSSOM, allowed by the CSP
    else if (key === "checked") el.checked = Boolean(value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function svg(markup) {
  // Only ever called with constant markup from this file.
  const t = document.createElement("template");
  t.innerHTML = markup.trim();
  return t.content.firstElementChild;
}

const ICON = {
  check: '<svg width="14" height="14" viewBox="0 0 7 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="#111" d="M5 1h1v1H5zM4 2h1v1H4zM3 3h1v1H3zM1 3h1v1H1zM2 4h1v1H2z"/></svg>',
  x: '<svg width="12" height="12" viewBox="0 0 5 5" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M0 0h1v1H0zM1 1h1v1H1zM2 2h1v1H2zM3 3h1v1H3zM4 4h1v1H4zM4 0h1v1H4zM3 1h1v1H3zM1 3h1v1H1zM0 4h1v1H0z"/></svg>',
  lock: '<svg width="14" height="16" viewBox="0 0 7 8" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M2 0h3v1H2zM1 1h1v2H1zM5 1h1v2H5zM0 3h7v5H0z"/><path fill="#fff" d="M3 5h1v2H3z"/></svg>',
  bell: '<svg width="14" height="14" viewBox="0 0 7 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M3 0h1v1H3zM2 1h3v1H2zM1 2h5v3H1zM0 5h7v1H0zM3 6h1v1H3z"/></svg>',
  sound: '<svg width="16" height="14" viewBox="0 0 8 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M0 2h2v3H0zM2 1h1v5H2zM3 0h1v7H3zM5 2h1v3H5zM6 1h1v1H6zM6 5h1v1H6zM7 2h1v3H7z"/></svg>',
  mute: '<svg width="16" height="14" viewBox="0 0 8 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M0 2h2v3H0zM2 1h1v5H2zM3 0h1v7H3zM5 2h1v1H5zM7 2h1v1H7zM6 3h1v1H6zM5 4h1v1H5zM7 4h1v1H7z"/></svg>',
  plus: '<svg width="20" height="20" viewBox="0 0 5 5" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M2 0h1v5H2zM0 2h5v1H0z"/></svg>',
};

function toast(text, kind = "", action = null, ms = 0) {
  const face = agentSprite({ size: 28, eyes: kind === "bad" ? "dizzy" : kind === "good" ? "happy" : "square", motion: kind === "good" ? "cheer" : "" });
  const el = h("div", { class: `toast ${kind}`, role: kind === "bad" ? "alert" : null }, face, h("span", null, text),
    action ? h("button", { class: "btn small", type: "button", onclick: () => { action.run(); el.remove(); } }, action.label) : null);
  $toasts.append(el);
  // At most three at once; routine news makes room first, so an error stays readable.
  while ($toasts.children.length > 3) ([...$toasts.children].find((t) => !t.classList.contains("bad") && !t.querySelector("button")) || $toasts.firstElementChild).remove();
  setTimeout(() => {
    if (!el.isConnected) return;
    if (fx.still()) { el.remove(); return; }
    el.classList.add("out");
    el.addEventListener("animationend", () => el.remove(), { once: true });
    setTimeout(() => el.remove(), 600);
  }, ms || (kind === "bad" ? 9000 : 4500));
}

// A short low "nope" buzz, made in the browser (no sound files). Only ever played
// right after the operator drops an agent, so browsers allow it.
const buzz = () => fx.sound("buzz");
const reducedMotion = fx.still;

// Loading shows the room's real geometry, so nothing moves when the board arrives.
function skeleton() {
  const bones = (n, cls) => Array.from({ length: n }, () => h("div", { class: `bone ${cls}` }));
  return h("div", { class: "room skeleton", "aria-busy": "true" },
    h("header", { class: "hud" }, h("div", { class: "bone t" }), h("div", { class: "meters" }, bones(2, "m")), h("div")),
    h("main", { class: "stage", id: "content" },
      h("aside", { class: "barracks frame" }, h("div", { class: "roster" }, bones(2, "card"))),
      h("section", { class: "map" }, h("div", { class: "islands" }, bones(2, "island-bone")))),
    h("p", { class: "sr", role: "status" }, "Opening the crew room…"));
}

// One shape for every empty or failed state: a faded agent, one sentence, one action.
function stateCard({ title, text, action, eyes = "hollow", wide = false, tone = "" }) {
  return h("div", { class: `empty-state ${wide ? "wide" : ""} ${tone}`, role: tone === "bad" ? "alert" : null },
    agentSprite({ size: 64, eyes, ghost: true }),
    h("h3", null, title), text ? h("p", null, text) : null, action);
}

function showBootError(title, text, retry) {
  $app.replaceChildren(h("main", { class: "boot-error", id: "content" },
    stateCard({ title, text, eyes: "dizzy", tone: "bad", action: h("button", { class: "btn go", onclick: retry }, "Try again") })));
  $app.querySelector(".boot-error .btn")?.focus();
}

// The API speaks in technical terms; people see plain ones. The technical name stays in `details`.
const SKILL_COPY = {
  "disk-space": ["Fix full disks", "Notices when a server runs out of space and safely makes room, without deleting anything you haven't approved."],
  "incident-investigation": ["Find out what went wrong", "When something breaks, looks into it step by step and explains what happened."],
  "platform-context": ["Know your setup", "Learns how your apps and services fit together, so answers fit your situation."],
  "pull-request-review": ["Check changes before they go live", "Reads each proposed change and tells you if it looks safe."],
  "repo-maintenance": ["Keep projects tidy", "Takes care of routine upkeep, like updating parts that are getting old."],
};
const skillTitle = (s) => SKILL_COPY[s.name]?.[0] || s.name.replace(/-/g, " ").replace(/^./, (c) => c.toUpperCase());
const skillText = (s) => SKILL_COPY[s.name]?.[1] || s.description;

// Server messages that talk about repositories, deploys or settings files become plain sentences.
function plain(message) {
  const m = String(message || "");
  const rules = [
    [/rate limit/i, "GitHub is busy right now. Please try again in a few minutes."],
    [/not found on GitHub/i, "We couldn't find that project. Private projects need their number too."],
    [/could not be reached/i, "We couldn't reach GitHub. Please check your connection and try again."],
    [/^name: 1 to 24/i, "Names can have letters, numbers, spaces, - and _ (up to 24 characters)."],
    [/the crew is full/i, "Your team is full (12 helpers). Remove one to add another."],
    [/could not be deployed/i, `${m.split(" could not")[0]} couldn't get started. Please try again. If it keeps happening, ask your admin.`],
    [/could not be dismissed/i, `${m.split(" could not")[0]} couldn't be removed just now. Please try again.`],
    [/is already being deployed|is being deployed/i, "That helper is still starting up. Give it a moment."],
    [/is still answering/i, "This helper is still working on your last message."],
    [/GITHUB_|project\.env|Terraform|Agent Space|ARN|SLACK_TEAM_ID/i, "This needs a quick change by your admin. Please let them know."],
    [/something broke/i, "Something went wrong on our side. Please try again in a moment."],
    [/^Request failed/i, "Something went wrong. Please try again."],
  ];
  return rules.find(([re]) => re.test(m))?.[1] || m;
}

function pct(used, limit) { return limit ? Math.min(100, Math.round((used / limit) * 100)) : 0; }

// ------------------------------------------------------------ agent sprite

const EYES = {
  square: '<g class="eyes"><rect x="10" y="7" width="3" height="3"/><rect x="19" y="7" width="3" height="3"/></g>',
  happy: '<g class="eyes-happy"><path d="M10 6h1v1h-1zM11 7h1v1h-1zM12 8h1v1h-1zM11 9h1v1h-1zM10 10h1v1h-1zM21 6h1v1h-1zM20 7h1v1h-1zM19 8h1v1h-1zM20 9h1v1h-1zM21 10h1v1h-1z"/></g>',
  dizzy: '<g><path d="M10 7h1v1h-1zM12 7h1v1h-1zM11 8h1v1h-1zM10 9h1v1h-1zM12 9h1v1h-1zM19 7h1v1h-1zM21 7h1v1h-1zM20 8h1v1h-1zM19 9h1v1h-1zM21 9h1v1h-1z"/></g>',
  hollow: '<g><path d="M10 7h3v1h-3zM10 9h3v1h-3zM10 8h1v1h-1zM12 8h1v1h-1zM19 7h3v1h-3zM19 9h3v1h-3zM19 8h1v1h-1zM21 8h1v1h-1z"/></g>',
};

// A stable number from a name, so each agent blinks and glances on its own beat.
function beat(seed) {
  let n = 7;
  for (const ch of String(seed || "")) n = (n * 31 + ch.charCodeAt(0)) % 9973;
  return n;
}

function agentSprite({ size = 64, eyes = "square", motion = "idle", ghost = false, seed = "" } = {}) {
  const body = ghost ? "#e6ded0" : "#ec7a47";
  const hi = ghost ? "#eee7da" : "#f59a6b";
  const lo = ghost ? "#d9cfbd" : "#b9572c";
  const eyeFill = ghost ? "#b9ad98" : "#111111";
  const height = Math.round((size * 26) / 32);
  const el = svg(`
    <svg class="agent-sprite ${motion}" width="${size}" height="${height}" viewBox="0 0 32 26" shape-rendering="crispEdges" aria-hidden="true">
      <g class="leg-a" fill="${body}"><rect x="8" y="17" width="2" height="7"/><rect x="19" y="17" width="2" height="7"/></g>
      <g class="leg-b" fill="${body}"><rect x="11" y="17" width="2" height="7"/><rect x="22" y="17" width="2" height="7"/></g>
      <g class="body-group">
        <rect class="arm-l" x="2" y="8" width="4" height="4" fill="${body}"/>
        <rect class="arm-r" x="26" y="8" width="4" height="4" fill="${body}"/>
        <rect x="6" y="2" width="20" height="16" fill="${body}"/>
        <rect x="6" y="2" width="20" height="1" fill="${hi}"/>
        <rect x="6" y="17" width="20" height="1" fill="${lo}"/>
        <g class="look" fill="${eyeFill}">${EYES[eyes] || EYES.square}</g>
      </g>
    </svg>`);
  if (!ghost) {
    // Own rhythm per agent: no two blink or glance at the same time.
    const n = beat(seed);
    el.style.setProperty("--beat", `-${(n % 50) / 10}s`);
    el.style.setProperty("--glance", `-${(n % 90) / 10}s`);
  }
  return el;
}

function moodOf(agent) {
  if (!agent) return { eyes: "square", motion: "idle" };
  if (agent.status === "error") return { eyes: "dizzy", motion: "" };
  if (agent.status === "deploying" || state.deploying === agent.id) return { eyes: "happy", motion: "walk" };
  if (agent.busy) return { eyes: "happy", motion: "idle" };
  if (agent.status === "draft") return { eyes: "hollow", motion: "idle" };
  return { eyes: "square", motion: "idle" };
}

function statusText(agent) {
  if (agent.pending) return ["deploying", "Getting ready…"];
  if (state.deploying === agent.id || agent.status === "deploying") return ["deploying", "Starting up…"];
  if (agent.status === "error") return ["error", "Needs a hand"];
  if (agent.busy) return ["busy", "Working on it…"];
  if (agent.status === "draft") return ["", "Getting ready"];
  return ["ready", agent.deployedRepos.length ? "Ready to help" : "Ready, no project yet"];
}

// ---------------------------------------------------------------- sign in

const session = {
  get access() { return sessionStorage.getItem("crew.access"); },
  get refresh() { return sessionStorage.getItem("crew.refresh"); },
  get email() { return sessionStorage.getItem("crew.email") || ""; },
  save(result, email) {
    sessionStorage.setItem("crew.access", result.AccessToken);
    if (result.RefreshToken) sessionStorage.setItem("crew.refresh", result.RefreshToken);
    if (email) sessionStorage.setItem("crew.email", email);
  },
  clear() { ["crew.access", "crew.refresh", "crew.email"].forEach((k) => sessionStorage.removeItem(k)); },
};

let config = null;

async function cognito(action, body) {
  const res = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
    method: "POST",
    headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}` },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const type = String(data.__type || "").split("#").pop();
    const known = {
      NotAuthorizedException: notAuthorized(data.message),
      CodeMismatchException: "That code didn't match. Use the newest code from your app.",
      EnableSoftwareTokenMFAException: "That code didn't match. Use the newest code from your app.",
      InvalidPasswordException: data.message || "That password is too weak.",
      ExpiredCodeException: "That code has expired. Use the newest one.",
      TooManyRequestsException: "Too many tries. Wait a minute and try again.",
      LimitExceededException: "Too many tries. Wait a minute and try again.",
    };
    const error = new Error(known[type] || data.message || "Sign-in failed.");
    error.type = type;
    throw error;
  }
  return data;
}

// Cognito answers NotAuthorizedException for several different problems.
function notAuthorized(message = "") {
  if (/temporary password has expired/i.test(message)) return "Your invitation has expired. Ask an admin to send a new one.";
  if (/attempts exceeded/i.test(message)) return "Too many tries. Wait a few minutes and try again.";
  if (/disabled/i.test(message)) return "This account is turned off. Ask an admin.";
  if (/session/i.test(message)) return "Your sign-in timed out. Please enter your email and password again.";
  return "That email or password isn't right.";
}

async function refreshTokens() {
  if (!session.refresh) return false;
  try {
    const data = await cognito("InitiateAuth", {
      AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: config.clientId, AuthParameters: { REFRESH_TOKEN: session.refresh },
    });
    session.save(data.AuthenticationResult);
    return true;
  } catch {
    return false;
  }
}

const signin = { step: "start", email: "", session: "", secret: "", error: "", busy: false };

// Sound effects on or off, remembered in this browser.
function soundToggle(rerender) {
  const on = fx.soundOn();
  return h("button", { class: "btn ghost small sound-toggle", type: "button", "aria-pressed": String(on), "aria-label": "Sound",
    title: on ? "Sound is on" : "Sound is off",
    onclick: () => { fx.setSound(!on); if (!on) fx.sound("pick"); rerender(); } }, svg(on ? ICON.sound : ICON.mute));
}

function renderStart() {
  const s = signin;
  const err = s.error ? h("p", { class: "error-text", role: "alert" }, s.error) : null;
  const submit = (fn) => async (event) => {
    event.preventDefault();
    if (s.busy) return;
    s.busy = true; s.error = ""; renderStart();
    try { await fn(new FormData(event.target)); } catch (e) {
      // Each sign-in step expires after a while (15 minutes); after that only a fresh start works.
      if (s.step !== "signin" && e.type === "NotAuthorizedException") {
        s.step = "signin"; s.session = ""; s.error = "Your sign-in timed out. Please enter your email and password again.";
      } else s.error = e.message;
    }
    s.busy = false;
    if (!session.access) renderStart();
  };

  let body;
  if (s.step === "start") {
    body = h("div", { class: "start-hero" },
      h("button", { class: "btn go press-start", onclick: () => { fx.sound("start"); s.step = "signin"; renderStart(); } }, "Get started"),
    );
  } else if (s.step === "signin") {
    body = h("form", { onsubmit: submit(onSignIn) },
      h("label", { class: "field" }, h("span", { class: "label" }, "Email"),
        h("input", { class: "input", name: "email", type: "email", autocomplete: "username", required: true, value: s.email, autofocus: true })),
      h("label", { class: "field" }, h("span", { class: "label" }, "Password"),
        h("input", { class: "input", name: "password", type: "password", autocomplete: "current-password", required: true })),
      err,
      h("button", { class: `btn go ${s.busy ? "loading" : ""}`, type: "submit", "aria-disabled": s.busy ? "true" : null }, s.busy ? "One moment…" : "Sign in"),
      h("p", { class: "hint" }, "First time here? Use the temporary password from your invitation email."),
    );
  } else if (s.step === "newpw") {
    body = h("form", { onsubmit: submit(onNewPassword) },
      h("p", null, "Choose a new password that only you know. Use at least 12 characters, with capital letters, small letters and a number."),
      h("label", { class: "field" }, h("span", { class: "label" }, "New password"),
        h("input", { class: "input", name: "password", type: "password", autocomplete: "new-password", minlength: 12, required: true, autofocus: true })),
      err,
      h("button", { class: `btn go ${s.busy ? "loading" : ""}`, type: "submit", "aria-disabled": s.busy ? "true" : null }, s.busy ? "Saving…" : "Save password"),
    );
  } else if (s.step === "mfasetup") {
    const uri = `otpauth://totp/${encodeURIComponent(`Crew Room (${config.project})`)}:${encodeURIComponent(s.email)}?secret=${s.secret}&issuer=${encodeURIComponent("Crew Room")}`;
    body = h("form", { onsubmit: submit(onVerifyTotp) },
      h("p", null, "For your safety, we ask for a second step when you sign in: a short code from an app on your phone. Open an authenticator app (like Microsoft Authenticator or Google Authenticator), choose “add account”, then scan this picture."),
      h("div", { class: "qr" }, qrSvg(uri, { label: "Picture to scan with your authenticator app" })),
      h("details", { class: "manual-key" },
        h("summary", null, "Can't scan? Type a code instead"),
        h("div", { class: "secret", "aria-label": "Code to type into your authenticator app" }, s.secret.replace(/(.{4})/g, "$1 ").trim()),
        h("a", { href: uri }, "Open in authenticator app")),
      h("label", { class: "field" }, h("span", { class: "label" }, "Now enter the 6-digit code your app shows"),
        h("input", { class: "input num", name: "code", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}", maxlength: 6, required: true, autofocus: true })),
      err,
      h("button", { class: `btn go ${s.busy ? "loading" : ""}`, type: "submit", "aria-disabled": s.busy ? "true" : null }, s.busy ? "One moment…" : "Finish setting up"),
    );
  } else if (s.step === "mfa") {
    body = h("form", { onsubmit: submit(onMfa) },
      h("label", { class: "field" }, h("span", { class: "label" }, "Enter the 6-digit code from your app"),
        h("input", { class: "input num", name: "code", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}", maxlength: 6, required: true, autofocus: true })),
      err,
      h("button", { class: `btn go ${s.busy ? "loading" : ""}`, type: "submit", "aria-disabled": s.busy ? "true" : null }, s.busy ? "One moment…" : "Continue"),
    );
  }

  const hero = agentSprite({ size: 112, eyes: s.step === "start" ? "square" : "happy", motion: s.step === "start" ? "idle wave" : "idle", seed: "hero" });
  $app.replaceChildren(h("main", { class: "start", id: "content", tabindex: "-1" },
    h("div", { class: "start-card frame" },
      h("div", { class: "start-corner" }, soundToggle(renderStart)),
      h("div", { class: "start-hero" }, hero, h("h1", null, "Crew Room"),
        h("p", null, "Your team of helpers")),
      body,
    )));
  $app.querySelector("[autofocus]")?.focus();
}

async function handleChallenge(data) {
  if (data.AuthenticationResult) {
    session.save(data.AuthenticationResult, signin.email);
    signin.step = "start";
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
  } else throw new Error(`Unsupported sign-in step: ${data.ChallengeName}`);
}

async function onSignIn(form) {
  signin.email = String(form.get("email")).trim();
  await handleChallenge(await cognito("InitiateAuth", {
    AuthFlow: "USER_PASSWORD_AUTH", ClientId: config.clientId,
    AuthParameters: { USERNAME: signin.email, PASSWORD: String(form.get("password")) },
  }));
}

async function onNewPassword(form) {
  await handleChallenge(await cognito("RespondToAuthChallenge", {
    ClientId: config.clientId, ChallengeName: "NEW_PASSWORD_REQUIRED", Session: signin.session,
    ChallengeResponses: { USERNAME: signin.email, NEW_PASSWORD: String(form.get("password")) },
  }));
}

async function onVerifyTotp(form) {
  const verified = await cognito("VerifySoftwareToken", {
    Session: signin.session, UserCode: String(form.get("code")).trim(), FriendlyDeviceName: "Crew Room",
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
    ChallengeResponses: { USERNAME: signin.email, SOFTWARE_TOKEN_MFA_CODE: String(form.get("code")).trim() },
  }));
}

function leaveRoom() {
  session.clear();
  stopPolling();
  cancelDrag();
  Object.assign(state, { board: null, selected: null, draft: null, deploying: null, recruiting: false, importOpen: false, chat: {} });
}

async function signOut() {
  const token = session.refresh;
  leaveRoom();
  if (token) cognito("RevokeToken", { ClientId: config.clientId, Token: token }).catch(() => {});
  signin.step = "start";
  renderStart();
}

// ------------------------------------------------------------------- API

class ApiError extends Error {}

async function api(method, path, body) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const res = await fetch(path, {
      method,
      headers: { Authorization: `Bearer ${session.access}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (res.status === 401 && attempt === 0 && (await refreshTokens())) continue;
    if (res.status === 401) {
      leaveRoom(); signin.step = "signin"; signin.error = "Your session ended. Sign in again."; renderStart();
      throw new ApiError("signed out");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(plain(data.error || `Request failed (${res.status})`));
    return data;
  }
}

// ----------------------------------------------------------------- state

const state = {
  board: null,
  selected: null,   // agent id
  tab: "loadout",
  draft: null,      // loadout being edited for the selected agent
  deploying: null,  // agent id
  recruiting: false,
  recruitName: "",
  chat: {},         // agent id -> {lines: Map(key -> line), busy}
  importOpen: false,
  confirm: null,    // agent id waiting for "Remove" to be confirmed
};

const agentById = (id) => state.board?.agents.find((a) => a.id === id);

const takenMessage = (holder, repo) => wantsOf(holder).includes(repo)
  ? `${repo} already has ${holder.name}, and each project has one helper. To swap, drag ${holder.name} back to your helpers and press Save changes.`
  : `${holder.name} is still moving away from ${repo}. Open ${holder.name}, press Save changes, then try again.`;

// One agent per repository: the other agent that wants or still holds this repo, if any.
// The selected agent counts with its unsaved draft, exactly as the map draws it.
const wantsOf = (a) => (a.id === state.selected && state.draft ? state.draft.repos : a.repos);
const holderOf = (repo, exceptId) => state.board?.agents.find((a) => a.id !== exceptId
  && (wantsOf(a).includes(repo) || a.deployedRepos.includes(repo)));

function select(id, tab) {
  const agent = agentById(id);
  if (!agent) return;
  const opening = state.selected !== id;
  if (opening) {
    state.selected = id;
    state.draft = { name: agent.name, skills: [...agent.skills], orders: agent.orders, codeReview: agent.codeReview, repos: [...agent.repos] };
    }
  if (tab) state.tab = tab;
  renderRoom();
  // One column on a phone: bring the sheet into view instead of leaving it below the map.
  if (opening && window.matchMedia("(max-width: 860px)").matches) {
    document.querySelector(".sheet")?.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
  }
  if (state.tab === "talk") loadChat(id);
}

function closeSheet() { state.selected = null; state.draft = null; renderRoom(); }

function changes(agent, draft) {
  if (!agent || !draft) return null;
  const deployedRepos = new Set(agent.deployedRepos);
  const deployedSkills = new Set(agent.deployedSkills);
  const c = {
    addRepos: draft.repos.filter((r) => !deployedRepos.has(r)),
    dropRepos: agent.deployedRepos.filter((r) => !draft.repos.includes(r)),
    addSkills: draft.skills.filter((s) => !deployedSkills.has(s)),
    dropSkills: agent.deployedSkills.filter((s) => !draft.skills.includes(s)),
    orders: draft.orders !== agent.orders,
    review: draft.codeReview !== agent.codeReview,
    name: draft.name.trim() !== agent.name,
  };
  c.any = agent.status !== "ready" || c.addRepos.length || c.dropRepos.length || c.addSkills.length || c.dropSkills.length || c.orders || c.review || c.name;
  return c;
}

// ------------------------------------------------------------------ room

async function startRoom({ wipe = false } = {}) {
  $app.replaceChildren(skeleton());
  try {
    state.board = await api("GET", "/api/board");
  } catch (e) {
    if (e.message !== "signed out") showBootError("The crew room could not load", e.message, () => startRoom({ wipe }));
    return;
  }
  // After sign-in the pixel wipe is the entrance; on a reload the room drops in.
  const show = () => { state.entering = !wipe && !fx.still(); renderRoom(); state.entering = false; };
  if (wipe) await fx.pixelWipe(show); else show();
  setTimeout(() => document.querySelector(".room.enter")?.classList.remove("enter"), 1400);
  startPolling();
}

let lastSheetKey = "";
// Fields whose text lives only in the page (not in state.draft): kept across re-renders.
const FREE_TEXT = ["recruit", "talk", "import-name", "import-id"];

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
function renderRoom() {
  if (!state.board || !session.access) return;
  // A render mid-drag would replace the islands and their TAKEN stamps under the pointer.
  if (drag?.moved) { renderLater = true; return; }
  const typed = {};
  for (const el of $app.querySelectorAll("[data-keep]")) if (FREE_TEXT.includes(el.dataset.keep) && el.value) typed[el.dataset.keep] = el.value;
  const focused = document.activeElement;
  const focus = focusKey(focused);
  const selection = focused && "selectionStart" in focused ? [focused.selectionStart, focused.selectionEnd] : null;
  // Keep the sheet's scroll position only while the same agent and tab stay open.
  const sheetKey = `${state.selected}:${state.tab}`;
  const keepScroll = sheetKey === lastSheetKey ? document.querySelector(".sheet-body")?.scrollTop : undefined;
  lastSheetKey = sheetKey;
  $app.replaceChildren(h("div", { class: `room ${state.entering ? "enter" : ""}` },
    renderHud(),
    h("main", { id: "content", tabindex: "-1", class: `stage ${state.selected ? "with-sheet" : ""}` },
      renderBarracks(),
      renderMap(),
      state.selected ? renderSheet() : null,
    ),
    state.importOpen ? renderImport() : null,
    ownerState.repo ? renderOwner() : null,
    state.confirm ? renderConfirm() : null,
  ));
  watchHud();
  if (keepScroll !== undefined) { const body = document.querySelector(".sheet-body"); if (body) body.scrollTop = keepScroll; }
  for (const [key, value] of Object.entries(typed)) {
    const el = $app.querySelector(`[data-keep="${key}"]`);
    if (el && !el.value) el.value = value;
  }
  if (focus) {
    const again = [...$app.querySelectorAll("button, input, textarea, a, [tabindex]")].find((el) => focusKey(el) === focus);
    if (again) {
      again.focus({ preventScroll: true });
      if (selection && "setSelectionRange" in again) { try { again.setSelectionRange(...selection); } catch { /* not a text field */ } }
    }
  }
}

function renderHud() {
  const u = state.board.usage || {};
  // Amounts as words; the exact hours are one hover away.
  const words = (m) => { const p = pct(m.used, m.limit); return p >= 100 ? "All used up" : p >= 80 ? "Running low" : p >= 50 ? "Getting lower" : "Plenty left"; };
  const meter = (label, m) => m && h("div", { class: "meter", title: `${m.used} of ${m.limit} hours used this month` },
    h("div", { class: "row" }, h("span", { class: "label" }, label), h("span", { class: "num" }, words(m))),
    h("div", { class: "bar", role: "meter", "aria-valuemin": 0, "aria-valuenow": m.used, "aria-valuemax": m.limit, "aria-valuetext": `${words(m)}. ${m.used} of ${m.limit} hours used this month`, "aria-label": label },
      h("div", { class: `fill ${pct(m.used, m.limit) > 90 ? "bad" : pct(m.used, m.limit) > 70 ? "warn" : ""} ${state.entering ? "grow" : ""}`, style: `width:${pct(m.used, m.limit)}%` })));

  return h("header", { class: "hud" },
    h("div", { class: "brand" }, agentSprite({ size: 36, seed: "brand" }),
      h("div", null, h("h1", null, "Crew Room"), h("span", { class: "label" }, config.project))),
    h("div", { class: "meters" },
      meter("Chat time this month", u.monthlyAccountOnDemandHours),
      meter("Problem-solving time", u.monthlyAccountInvestigationHours)),
    h("div", { class: "who" }, h("span", { class: "email", title: session.email }, session.email),
      soundToggle(renderRoom),
      h("button", { class: "btn ghost small", type: "button", onclick: signOut }, "Sign out")),
  );
}

function renderBarracks() {
  const agents = state.board.agents;
  const cards = agents.map((agent) => {
    const [cls, text] = statusText(agent);
    const mood = moodOf(agent);
    return h("div", {
      class: `agent-card ${state.selected === agent.id ? "selected" : ""} ${state.spawned === agent.id ? "spawn" : ""} ${agent.pending ? "pending" : ""}`,
      role: "button", tabindex: 0, "aria-busy": agent.pending ? "true" : null, "aria-disabled": agent.pending ? "true" : null,
      "aria-label": agent.pending ? `${agent.name}, ${text}` : `${agent.name}, ${text}. Drag onto a project, or press Enter to open.`,
      dataset: { agent: agent.id },
      onpointerdown: (e) => beginDrag(e, agent.id, null),
      onkeydown: (e) => { if (!agent.pending && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(agent.id, "loadout"); } },
    },
      agentSprite({ size: 72, ...mood, seed: agent.id }),
      h("span", { class: "nametag" }, agent.name),
      h("span", { class: `status-pill ${cls}` }, text));
  });

  const recruit = state.recruiting
    ? h("form", { class: "recruit-form agent-card", onsubmit: onRecruit },
        agentSprite({ size: 56, ghost: true }),
        h("label", { class: "sr", for: "recruit-name" }, "Helper name"),
        h("input", { id: "recruit-name", class: "input", name: "name", placeholder: "Give your helper a name", maxlength: 24, required: true, autofocus: true, value: state.recruitName, "data-keep": "recruit" }),
        h("div", { class: "foot-row" },
          h("button", { class: "btn go small", type: "submit" }, "Add"),
          h("button", { class: "btn ghost small", type: "button", onclick: () => { state.recruiting = false; renderRoom(); } }, "Cancel")))
    : agents.length < 12 && h("button", { class: "recruit-slot", onclick: () => { state.recruiting = true; renderRoom(); document.getElementById("recruit-name")?.focus(); } },
        agentSprite({ size: 56, ghost: true }), "Add a helper");

  return h("aside", { class: "barracks frame", "aria-label": "Your helpers", dataset: { drop: "barracks" } },
    h("header", null, h("h2", null, "Your helpers"), h("span", { class: "label num" }, `${agents.length} of 12`)),
    agents.length ? null : h("p", { class: "hint" }, "Add your first helper, then drag it onto a project."),
    h("div", { class: "roster" }, cards, recruit),
  );
}

// First run: three plain steps, ticked off as they happen. Hidden for good once dismissed.
const welcomeHidden = () => localStorage.getItem("crew.welcome") === "hidden";
function showWelcome() {
  const { repos, agents } = state.board;
  return !welcomeHidden() && !(agents.length && repos.length && agents.some((a) => a.deployedRepos.length));
}

function renderWelcome() {
  const { repos, agents, github } = state.board;
  const steps = [
    [agents.length > 0, "Add a helper", "Give your first helper a name. It's the little orange fellow on the left.",
      () => { state.recruiting = true; renderRoom(); document.getElementById("recruit-name")?.focus(); }, "Add a helper"],
    [repos.length > 0, "Add a project", "Pick the project you'd like help with.", github.owner ? openImport : null, "Add a project"],
    [agents.some((a) => a.deployedRepos.length), "Put your helper to work", "Drag your helper onto the project, then press Start.", null, null],
  ];
  const current = steps.findIndex(([done]) => !done);
  return h("section", { class: "welcome", "aria-label": "Getting started" },
    h("div", { class: "welcome-head" },
      h("div", null, h("h3", null, "Welcome! Let's get you started"), h("p", null, "It only takes three small steps.")),
      h("button", { class: "btn ghost small", type: "button", onclick: () => { localStorage.setItem("crew.welcome", "hidden"); renderRoom(); } }, "Hide")),
    h("ol", { class: "steps" }, steps.map(([done, title, text, act, label], i) =>
      h("li", { class: `step ${done ? "done" : ""} ${i === current ? "now" : ""}`, "aria-current": i === current ? "step" : null },
        h("span", { class: "step-dot", "aria-hidden": "true" }, done ? svg(ICON.check) : String(i + 1)),
        h("div", null, h("strong", null, title, done ? h("span", { class: "sr" }, " (done)") : null), h("p", null, text),
          i === current && act ? h("button", { class: "btn go small", type: "button", onclick: act }, label) : null)))));
}

function renderMap() {
  const { repos, agents, github } = state.board;
  const welcome = showWelcome();
  const selected = agentById(state.selected);
  const draft = state.draft;

  const islands = repos.filter((r) => !hiddenRepos.has(r.name)).map((repo) => {
    const here = [];
    for (const agent of agents) {
      const deployed = agent.deployedRepos.includes(repo.name);
      const wanted = agent.id === state.selected && draft ? draft.repos.includes(repo.name) : agent.repos.includes(repo.name);
      if (!deployed && !wanted) continue;
      const pending = deployed !== wanted;
      here.push(h("button", {
        class: `mini-agent ${pending ? "pending" : ""} ${agent.busy ? "busy" : ""}`,
        "aria-label": `${agent.name} on ${repo.name}${pending ? (wanted ? ", waiting to start" : ", leaving once you save") : ""}`,
        onpointerdown: (e) => beginDrag(e, agent.id, repo.name),
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(agent.id, "loadout"); } },
        dataset: { mini: agent.id },
      },
        agent.busy ? h("span", { class: "think", "aria-hidden": "true" }, h("i"), h("i"), h("i")) : null,
        agentSprite({ size: 44, ...moodOf(agent), motion: pending ? "walk" : `${moodOf(agent).motion} roam`, seed: agent.id }),
        h("span", { class: "nametag" }, agent.name)));
    }
    const reviewed = agents.some((a) => a.deployedRepos.includes(repo.name) && a.codeReview);
    const taken = selected ? holderOf(repo.name, selected.id) : null;
    const working = agents.some((a) => (state.deploying === a.id || a.status === "deploying")
      && (a.deployedRepos.includes(repo.name) || wantsOf(a).includes(repo.name)));
    return h("article", { class: `island ${working ? "working" : ""} ${state.arrived === repo.name ? "arrive" : ""}`, dataset: { repo: repo.name }, "aria-label": `Project ${repo.name}` },
      h("div", { class: "island-top" },
        h("div", { class: "title" }, h("h3", null, repo.name),
          repo.url ? h("a", { href: repo.url, target: "_blank", rel: "noopener noreferrer", class: "label" }, "GitHub") : null),
        repo.description ? h("p", null, repo.description) : null,
        h("div", { class: "tags" },
          repo.language ? h("span", { class: "tag" }, repo.language) : null,
          repo.private ? h("span", { class: "tag" }, "Private") : null,
          reviewed ? h("span", { class: "tag review" }, "Checks changes") : null,
          here.length ? h("span", { class: "tag full", title: "Each project has one helper" }, "Has a helper") : null)),
      h("div", { class: "platform" }, here.length ? here : h("p", { class: "platform-empty" }, "Drop a helper here")),
      h("div", { class: `owner-line ${repo.slackChannel ? "" : "missing"}` },
        repo.slackChannel
          ? h("span", { title: `Slack channel ${repo.slackChannel}${repo.slackMention ? `, tags ${repo.slackMention}` : ""}` }, svg(ICON.bell), "Your team is notified in Slack")
          : h("span", null, svg(ICON.bell), "No one is notified yet"),
        h("button", { class: "btn ghost small", onclick: () => openOwner(repo.name),
          "aria-label": `${repo.slackChannel ? "Change" : "Choose"} who is notified about ${repo.name}` },
          repo.slackChannel ? "Change" : "Choose who")),
      h("div", { class: "island-foot" },
        selected && !taken && !(draft?.repos || []).includes(repo.name)
          ? h("button", { class: "btn small", onclick: () => assign(selected.id, repo.name) }, `Send ${selected.name} here`)
          : taken ? h("span", { class: "taken-note" }, svg(ICON.lock),
              wantsOf(taken).includes(repo.name) ? `${taken.name} is on this project` : `${taken.name} is moving away. Save first.`) : h("span"),
        h("button", { class: "btn ghost small", onclick: () => removeRepo(repo.name), "aria-label": `Remove ${repo.name}` }, "Remove")),
    );
  });

  return h("section", { class: "map", "aria-label": "Your projects" },
    h("div", { class: "map-head" },
      h("div", null, h("h2", null, "Your projects"),
        h("p", null, github.owner ? "Each project gets one helper. Drag a helper onto a project, choose what it can do, then press Start." : "Your admin needs to finish connecting GitHub before you can add projects.")),
      github.owner ? h("button", { class: "btn", onclick: openImport }, svg(ICON.plus), "Add a project") : null),
    github.connected ? null : h("div", { class: "banner", role: "note" },
      h("p", null, "GitHub isn't connected yet. Your helpers can still answer questions about your cloud account, but they can only work on your projects once your admin finishes connecting GitHub.")),
    welcome ? renderWelcome() : null,
    h("div", { class: "islands" },
      islands,
      repos.every((r) => hiddenRepos.has(r.name)) && github.owner
        ? (welcome ? null : stateCard({ wide: true, title: "No projects yet",
            text: "Add your first project, then drag a helper onto it.",
            action: h("button", { class: "btn go", onclick: openImport }, svg(ICON.plus), "Add your first project") }))
        : null),
  );
}

function renderSheet() {
  const agent = agentById(state.selected);
  if (!agent) return null;
  const draft = state.draft;
  const c = changes(agent, draft);
  const [cls, text] = statusText(agent);
  const tabs = [["loadout", "Setup"], ["talk", "Chat"]];

  const tabBar = h("div", { class: "tabs", role: "tablist", "aria-label": `About ${agent.name}`,
    onkeydown: (e) => {
      const i = tabs.findIndex(([id]) => id === state.tab);
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select(agent.id, tabs[(next + tabs.length) % tabs.length][0]);
      document.querySelector(".tab[aria-selected=true]")?.focus();
    } }, tabs.map(([id, label]) =>
    h("button", { class: "tab", role: "tab", id: `tab-${id}`, "aria-controls": "sheet-panel", tabindex: state.tab === id ? 0 : -1,
      "aria-selected": String(state.tab === id), onclick: () => select(agent.id, id) }, label)));

  return h("aside", { class: "sheet frame", "aria-label": `Helper ${agent.name}` },
    h("div", { class: "sheet-inner" },
      h("div", { class: "sheet-head" },
        agentSprite({ size: 64, ...moodOf(agent), motion: state.deploying === agent.id ? "walk" : moodOf(agent).motion, seed: agent.id }),
        h("div", null,
          h("label", { class: "sr", for: "agent-name" }, "Helper name"),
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
  const skills = state.board.skills;
  const toggleSkill = (name) => (e) => {
    const on = draft.skills.includes(name);
    draft.skills = on ? draft.skills.filter((s) => s !== name) : [...draft.skills, name];
    e.currentTarget.setAttribute("aria-pressed", String(!on));
    refreshFoot();
  };
  const deployed = new Set(agent.deployedRepos);
  const allRepos = [...new Set([...draft.repos, ...agent.deployedRepos])].sort();

  return h("div", { class: "sheet-body", id: "sheet-panel", role: "tabpanel", "aria-labelledby": "tab-loadout" },
    agent.error ? h("div", { class: "banner bad", role: "alert" }, agent.error) : null,
    h("section", { class: "section" },
      h("header", null, h("h3", null, "What it can do"), h("span", { class: "label num" }, `${draft.skills.length} of ${skills.length} turned on`)),
      h("div", { class: "cartridges" }, skills.map((s) =>
        h("button", { class: "cartridge", "aria-pressed": String(draft.skills.includes(s.name)), onclick: toggleSkill(s.name) },
          h("span", { class: "slot" }, svg(ICON.check)),
          h("span", null, h("strong", null, skillTitle(s)), h("span", null, skillText(s))))))),
    h("section", { class: "section" },
      h("header", null, h("h3", null, "Project"), h("span", { class: "label" }, "one helper per project")),
      allRepos.length
        ? h("div", { class: "chips" }, allRepos.map((name) => {
            const wanted = draft.repos.includes(name);
            const state_ = wanted && !deployed.has(name) ? "adding" : !wanted ? "removing" : "";
            return h("span", { class: `chip ${state_}` }, name,
              wanted
                ? h("button", { "aria-label": `Take ${agent.name} off ${name}`, onclick: () => unassign(agent.id, name) }, svg(ICON.x))
                : h("button", { "aria-label": `Keep ${agent.name} on ${name}`, onclick: () => assign(agent.id, name) }, "Undo"));
          }))
        : h("p", { class: "hint" }, `${agent.name} isn't on a project yet. Drag them onto one, or press “Send ${agent.name} here” on a project.`)),
    h("section", { class: "section" },
      h("label", { class: "switch" },
        h("input", { type: "checkbox", checked: draft.codeReview, onchange: (e) => { draft.codeReview = e.target.checked; refreshFoot(); } }),
        h("span", null, h("strong", null, "Check every change"), h("br"),
          h("span", { class: "hint" }, "Looks over each change to your code and says whether it looks safe, risky or needs a closer look.")))),
    h("section", { class: "section" },
      h("label", { class: "field" },
        h("h3", null, "Special instructions"),
        h("span", { class: "hint" }, "Anything only this helper should keep in mind. It's on top of what all your helpers know."),
        h("textarea", { class: "textarea", maxlength: 4000, "data-keep": "orders", value: draft.orders,
          placeholder: "For example: you look after our checkout. Tell me before anything changes there.",
          oninput: (e) => { draft.orders = e.target.value; refreshFoot(); } }))),
    agent.consoleUrl ? h("details", { class: "more" }, h("summary", null, "Technical details"), h("a", { href: agent.consoleUrl, target: "_blank", rel: "noopener noreferrer" }, "Open in the AWS console")) : null,
  );
}

function diffLine(c) {
  const parts = [];
  const join = (xs) => xs.join(", ");
  if (c.addRepos.length) parts.push(["will join ", join(c.addRepos)]);
  if (c.dropRepos.length) parts.push(["will leave ", join(c.dropRepos)]);
  if (c.addSkills.length) parts.push(["will learn ", join(c.addSkills.map((n) => skillTitle({ name: n })))]);
  if (c.dropSkills.length) parts.push(["will stop ", join(c.dropSkills.map((n) => skillTitle({ name: n })))]);
  if (c.orders) parts.push(["", "new instructions"]);
  if (c.review) parts.push(["checking every change: ", state.draft.codeReview ? "on" : "off"]);
  if (c.name) parts.push(["new name: ", state.draft.name.trim()]);
  return parts;
}

function renderFoot(agent, c) {
  const parts = diffLine(c);
  const busy = state.deploying === agent.id;
  const label = busy ? "Starting…" : agent.status === "draft" ? "Start helper" : agent.status === "error" ? "Try again" : "Save changes";
  return h("div", { class: "sheet-foot", id: "sheet-foot" },
    h("p", { class: "diff" }, parts.length
      ? [`${state.draft.name.trim() || agent.name} `, parts.map(([a, b], i) => [i ? " · " : "", a, h("b", null, b)])]
      : agent.status === "ready" ? "All saved. Nothing to do." : "Ready to start."),
    h("div", { class: "foot-row" },
      h("button", { class: `btn go ${busy ? "loading" : ""}`, disabled: !busy && !c.any, "aria-disabled": busy ? "true" : null, onclick: () => deploy(agent.id) }, label),
      h("button", { class: "btn ghost danger", disabled: busy, onclick: () => askToRemove(agent.id) }, "Remove")),
  );
}

function refreshFoot() {
  const agent = agentById(state.selected);
  const foot = document.getElementById("sheet-foot");
  if (agent && foot) foot.replaceWith(renderFoot(agent, changes(agent, state.draft)));
  // Islands show pending moves; re-render them without touching the sheet.
  const map = document.querySelector(".map");
  if (map) map.replaceWith(renderMap());
}

// ----------------------------------------------------------- drag and drop

let drag = null;

function beginDrag(event, agentId, fromRepo) {
  if (event.button !== 0 || state.deploying === agentId || agentById(agentId)?.pending) return;
  event.preventDefault(); // no text selection or native image drag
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
      agentSprite({ size: 84, eyes: "happy", motion: "walk" }), h("div", { class: "nametag" }, agent.name));
    document.body.append(drag.ghost);
    drag.origin.classList.add("lifted");
    fx.sound("pick");
    document.querySelectorAll(".island").forEach((el) => {
      const holder = holderOf(el.dataset.repo, drag.agentId);
      el.classList.add(holder ? "drop-blocked" : "drop-ready");
      if (holder) el.append(h("div", { class: "taken-stamp", "aria-hidden": "true" }, svg(ICON.lock), h("span", null, "Taken"), h("small", null, `${holder.name} is here`)));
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
  const free = island && !holderOf(island.dataset.repo, drag.agentId);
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

// The dragged agent shakes its head with X eyes while it is over a taken repo.
function setGhostMood(denied) {
  if (!drag?.ghost) return;
  drag.ghost.classList.toggle("denied", denied);
  drag.ghost.querySelector(".agent-sprite").replaceWith(
    agentSprite({ size: 84, eyes: denied ? "dizzy" : "happy", motion: denied ? "shake" : "walk" }));
  drag.ghost.querySelector(".ghost-sign").hidden = !denied;
}

// Dropped on a taken repo: buzz, shake "no", then walk back to where it came from.
function refuseDrop(d, repo) {
  const holder = holderOf(repo, d.agentId);
  buzz();
  toast(takenMessage(holder, repo), "bad");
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
    if (d.denied && holderOf(d.denied.dataset.repo, d.agentId)) refuseDrop(d, d.denied.dataset.repo);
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
  const holder = holderOf(repo, agentId);
  if (holder) {
    buzz();
    toast(takenMessage(holder, repo), "bad");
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
  state.tab = "loadout";
  renderRoom();
  if (arriving) landOn(agentId, repo);
  if (!agent.deployedRepos.includes(repo) || leaving.length) {
    toast(`${agent.name} is heading to ${repo}${leaving.length ? ` and leaving ${leaving.join(", ")}` : ""}. Check what it can do, then press Start.`);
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
  renderRoom();
}

// --------------------------------------------------------------- actions

// Adding a helper shows it at once in a "getting ready" state; if the server says no, it
// disappears again and the name is put back so nothing is lost.
let tempCount = 0;
async function onRecruit(event) {
  event.preventDefault();
  const name = String(new FormData(event.target).get("name")).trim();
  if (!name) return;
  const temp = { id: `pending-${++tempCount}`, name, pending: true, status: "draft", skills: [], orders: "", codeReview: true,
    repos: [], deployedRepos: [], deployedSkills: [], error: "", agentSpaceId: "", consoleUrl: "", busy: false };
  state.recruiting = false;
  state.board.agents.push(temp);
  state.spawned = temp.id;
  renderRoom();
  state.spawned = null;
  fx.sound("recruit");
  try {
    const agent = await api("POST", "/api/agents", { name });
    const i = state.board.agents.findIndex((a) => a.id === temp.id);
    if (i >= 0) state.board.agents[i] = agent; else state.board.agents.push(agent);
    select(agent.id, "loadout");
    const card = document.querySelector(`.agent-card[data-agent="${CSS.escape(agent.id)}"]`);
    if (card) setTimeout(() => card.isConnected && fx.sparkle(card.getBoundingClientRect(), 14), 100);
    toast(`${agent.name} joined your team. Drag them onto a project.`, "good");
  } catch (e) {
    state.board.agents = state.board.agents.filter((a) => a.id !== temp.id);
    state.recruiting = true;
    state.recruitName = name;
    renderRoom();
    document.getElementById("recruit-name")?.focus();
    if (e.message !== "signed out") toast(`${name} couldn't join just now. ${plain(e.message)}`, "bad");
  }
}

async function deploy(agentId) {
  if (state.deploying) return;
  const draft = state.draft;
  const agent = agentById(agentId);
  state.deploying = agentId;
  agent.status = "deploying";
  renderRoom();
  try {
    const updated = await api("PUT", `/api/agents/${agentId}`, {
      name: draft.name.trim(), skills: draft.skills, orders: draft.orders, codeReview: draft.codeReview, repos: draft.repos,
    });
    // The board may have been replaced by a poll while deploying.
    const i = state.board.agents.findIndex((a) => a.id === agentId);
    if (i >= 0) state.board.agents[i] = updated;
    toast(`${updated.name} is ready to help${updated.deployedRepos.length ? ` on ${updated.deployedRepos.join(", ")}` : ""}.`, "good");
    state.deploying = null;
    renderRoom();
    document.querySelectorAll(`[data-agent="${agentId}"] .agent-sprite, .sheet-head .agent-sprite`).forEach((s) => s.classList.add("cheer"));
    celebrateDeploy(updated);
  } catch (e) {
    state.deploying = null;
    if (e.message !== "signed out") toast(e.message, "bad");
    await refreshBoard();
  }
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
  if (!minis.length) {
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
  const id = state.confirm;
  state.confirm = null;
  renderRoom();
  document.querySelector(`.sheet .btn.danger`)?.focus();
  return id;
}

function renderConfirm() {
  const agent = agentById(state.confirm);
  if (!agent) { state.confirm = null; return null; }
  return h("div", { class: "drawer-back", onclick: (e) => { if (e.target === e.currentTarget) closeConfirm(); } },
    h("div", { class: "drawer frame confirm-dialog", role: "alertdialog", "aria-modal": "true", "aria-labelledby": "confirm-title", "aria-describedby": "confirm-text" },
      h("div", { class: "drawer-body" },
        agentSprite({ size: 64, eyes: "hollow", seed: agent.id }),
        h("h2", { id: "confirm-title" }, `Say goodbye to ${agent.name}?`),
        h("p", { id: "confirm-text" }, `${agent.name}, what they can do and your chats with them will be removed for good. This can't be undone.`),
        h("div", { class: "foot-row" },
          h("button", { class: "btn", type: "button", onclick: closeConfirm }, `Keep ${agent.name}`),
          h("button", { class: "btn danger", type: "button", onclick: () => dismiss(agent.id) }, `Remove ${agent.name}`)))));
}

async function dismiss(agentId) {
  state.confirm = null;
  const agent = agentById(agentId);
  try {
    await api("DELETE", `/api/agents/${agentId}`);
    fx.sound("dismiss");
    document.querySelectorAll(`.agent-card[data-agent="${CSS.escape(agentId)}"] .agent-sprite, [data-mini="${CSS.escape(agentId)}"] .agent-sprite, .sheet-head .agent-sprite`)
      .forEach((el) => fx.disintegrate(el));
    state.board.agents = state.board.agents.filter((a) => a.id !== agentId);
    toast(`${agent.name} left your team.`);
    closeSheet();
  } catch (e) { toast(e.message, "bad"); renderRoom(); }
}

// Removing is instant and can be undone for a few seconds; only then is it made final.
const hiddenRepos = new Set();
function removeRepo(name) {
  hiddenRepos.add(name);
  renderRoom();
  const timer = setTimeout(async () => {
    try {
      await api("DELETE", `/api/repos/${encodeURIComponent(name)}`);
      state.board.repos = state.board.repos.filter((r) => r.name !== name);
      const row = importState.repos?.find((r) => r.name === name);
      if (row) row.imported = false;
    } catch (e) { toast(e.message, "bad"); }
    hiddenRepos.delete(name);
    renderRoom();
  }, 6000);
  toast(`${name} removed.`, "", { label: "Undo", run: () => { clearTimeout(timer); hiddenRepos.delete(name); renderRoom(); } }, 6000);
}

// ---------------------------------------------------------------- import

const importState = { loading: false, repos: null, error: "" };

function openImport() {
  // Ask GitHub again each time: the list may have changed, or the last try failed.
  Object.assign(importState, { loading: false, repos: null, error: "" });
  state.importOpen = true;
  renderRoom();
  document.querySelector(".drawer button")?.focus();
}

function closeImport() {
  state.importOpen = false;
  renderRoom();
  document.querySelector(".map-head .btn")?.focus();
}

window.addEventListener("keydown", (e) => {
  const dialog = document.querySelector(".drawer");
  if (e.key === "Tab" && dialog) {
    // Keyboard focus stays inside an open dialog.
    const items = [...dialog.querySelectorAll("button, input, textarea, a[href], [tabindex]:not([tabindex='-1'])")].filter((el) => !el.disabled && el.offsetParent);
    const first = items[0], last = items.at(-1);
    if (!dialog.contains(document.activeElement)) { e.preventDefault(); first?.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    return;
  }
  if (e.key !== "Escape") return;
  if (state.confirm) closeConfirm();
  else if (ownerState.repo) closeOwner();
  else if (state.importOpen) closeImport();
});

// ------------------------------------------------- owner in Slack (per repository)

// The dialog keeps what is typed itself, so a re-render neither loses nor resurrects it.
const ownerState = { repo: null, busy: false, error: "", channel: "", mention: "" };

function openOwner(name) {
  const repo = state.board.repos.find((r) => r.name === name) || {};
  Object.assign(ownerState, { repo: name, busy: false, error: "", channel: repo.slackChannel || "", mention: repo.slackMention || "" });
  renderRoom();
  document.querySelector(".owner-dialog input")?.focus();
}

function closeOwner() {
  if (ownerState.busy) return; // the answer belongs to this dialog
  const name = ownerState.repo;
  ownerState.repo = null;
  renderRoom();
  document.querySelector(`.island[data-repo="${CSS.escape(name || "")}"] .owner-line button`)?.focus();
}

function renderOwner() {
  const repo = state.board.repos.find((r) => r.name === ownerState.repo);
  if (!repo) { ownerState.repo = null; return null; }
  const connected = state.board.slack?.connected;
  const save = async (e) => {
    e.preventDefault();
    await saveOwner(repo.name, ownerState.channel.trim(), ownerState.mention.trim());
  };
  return h("div", { class: "drawer-back", onclick: (e) => { if (e.target === e.currentTarget) closeOwner(); } },
    h("div", { class: "drawer frame owner-dialog", role: "dialog", "aria-modal": "true", "aria-labelledby": "owner-title" },
      h("header", null, h("h2", { id: "owner-title" }, `Who should hear about ${repo.name}?`), h("button", { class: "btn ghost small", onclick: closeOwner }, "Close")),
      h("form", { class: "drawer-body", onsubmit: save },
        h("p", null, "When something goes wrong with this project, we post in one Slack channel: when a helper starts on it, when it's fixed, and when a person needs to step in."),
        connected ? null : h("div", { class: "banner", role: "note" },
          h("p", null, "Slack isn't connected yet. Ask your admin to connect it once, then come back here.")),
        h("label", { class: "field" },
          h("strong", null, "1. Which Slack channel?"),
          h("span", { class: "hint" }, "In Slack, click the channel name and scroll down in About to find the Channel ID (it looks like C0123ABCD). Then type /invite @Amazon Q in that channel."),
          h("input", { class: "input mono", name: "channel", value: ownerState.channel, oninput: (e) => { ownerState.channel = e.target.value; }, placeholder: "C0123ABCD", maxlength: 13,
            autocomplete: "off", spellcheck: "false", "data-keep": "owner-channel" })),
        h("label", { class: "field" },
          h("strong", null, "2. Who should we tag when a person needs to step in? (optional)"),
          h("span", { class: "hint" }, "In Slack, open their profile, click ⋮, then Copy member ID. It looks like U0123ABCD."),
          h("input", { class: "input mono", name: "mention", value: ownerState.mention, oninput: (e) => { ownerState.mention = e.target.value; }, placeholder: "U0123ABCD", maxlength: 13,
            autocomplete: "off", spellcheck: "false", "data-keep": "owner-mention" })),
        ownerState.error ? h("p", { class: "error-text", role: "alert" }, ownerState.error) : null,
        h("div", { class: "foot-row" },
          h("button", { class: `btn go ${ownerState.busy ? "loading" : ""}`, type: "submit", disabled: !connected, "aria-disabled": ownerState.busy ? "true" : null }, ownerState.busy ? "Saving…" : "Save"),
          repo.slackChannel ? h("button", { class: "btn", type: "button", disabled: ownerState.busy, onclick: () => testOwner(repo.name) }, "Send a test message") : null,
          repo.slackChannel ? h("button", { class: "btn ghost", type: "button", disabled: ownerState.busy, onclick: () => saveOwner(repo.name, "", "") }, "Notify no one") : null))));
}

function focusOwner() {
  document.querySelector(".owner-dialog input[name=channel]")?.focus();
}

async function saveOwner(name, channel, mention) {
  if (ownerState.busy) return;
  ownerState.busy = true; ownerState.error = ""; renderRoom();
  try {
    const repo = await api("PUT", `/api/repos/${encodeURIComponent(name)}/owner`, { slackChannel: channel, slackMention: mention });
    const i = state.board.repos.findIndex((r) => r.name === name);
    if (i >= 0) state.board.repos[i] = repo;
    Object.assign(ownerState, { channel: repo.slackChannel || "", mention: repo.slackMention || "" });
    const later = !repo.agent || repo.agentRelinked ? ""
      : channel ? " The helper starts posting there after you next press Save changes."
        : " The helper stops posting there after you next press Save changes.";
    toast((channel ? `Saved. Updates about ${name} will go to your Slack channel. Try “Send test message”.` : `Saved. No one is notified about ${name} any more.`) + later, "good");
  } catch (e) { if (e.message !== "signed out") ownerState.error = e.message; }
  ownerState.busy = false;
  renderRoom();
  focusOwner();
}

async function testOwner(name) {
  if (ownerState.busy) return;
  ownerState.busy = true; ownerState.error = ""; renderRoom();
  try {
    await api("POST", `/api/repos/${encodeURIComponent(name)}/owner/test`);
    toast("Test message sent. It should show up in your Slack channel within a minute.", "good");
  } catch (e) { if (e.message !== "signed out") ownerState.error = e.message; }
  ownerState.busy = false;
  renderRoom();
  focusOwner();
}

function renderImport() {
  if (!importState.repos && !importState.loading && !importState.error) loadImportable();
  const close = closeImport;
  const rows = (importState.repos || []).map((r) => h("div", { class: "repo-row" },
    h("div", null, h("strong", null, r.name), h("span", null, r.description || r.language || "No description yet")),
    r.imported ? h("span", { class: "label" }, "Added")
      : h("button", { class: "btn small", onclick: (e) => importRepo({ name: r.name }, e.currentTarget) }, "Add")));

  return h("div", { class: "drawer-back", onclick: (e) => { if (e.target === e.currentTarget) close(); } },
    h("div", { class: "drawer frame", role: "dialog", "aria-modal": "true", "aria-labelledby": "import-title" },
      h("header", null, h("h2", { id: "import-title" }, "Add a project"), h("button", { class: "btn ghost small", onclick: close }, "Done")),
      h("div", { class: "drawer-body" },
        importState.loading ? h("p", { class: "hint", role: "status" }, "Looking up your projects…") : null,
        importState.error ? h("div", { class: "banner bad", role: "alert" }, h("p", null, importState.error),
          h("button", { class: "btn small", type: "button", onclick: openImport }, "Try again")) : null,
        rows,
        importState.repos && !rows.length ? h("p", { class: "hint" }, "We didn't find any projects to add. If yours is private, add it by name below.") : null),
      h("footer", null,
        h("form", { class: "manual", onsubmit: (e) => {
          e.preventDefault();
          const f = new FormData(e.target);
          importRepo({ name: String(f.get("name")).trim(), id: String(f.get("id")).trim() || undefined }, e.target.querySelector("button"), e.target);
        } },
          h("input", { class: "input", name: "name", placeholder: "Private project name", required: true, "aria-label": "Private project name", "data-keep": "import-name" }),
          h("input", { class: "input num", name: "id", placeholder: "Project number", inputmode: "numeric", "aria-label": "Project number", pattern: "[0-9]+", "data-keep": "import-id" }),
          h("button", { class: "btn", type: "submit" }, "Add")))));
}

async function loadImportable() {
  importState.loading = true;
  try { importState.repos = (await api("GET", "/api/github/repos")).repos; importState.error = ""; }
  catch (e) { importState.error = e.message; }
  importState.loading = false;
  if (state.importOpen) renderRoom();
}

async function importRepo(body, button, form) {
  if (button) { button.disabled = true; button.textContent = "Adding…"; }
  try {
    const repo = await api("POST", "/api/repos", body);
    const known = state.board.repos.findIndex((r) => r.name === repo.name);
    if (known >= 0) state.board.repos[known] = { ...state.board.repos[known], ...repo };
    else { state.board.repos.push(repo); state.arrived = repo.name; }
    const row = importState.repos?.find((r) => r.name === repo.name);
    if (row) row.imported = true;
    form?.reset();
    toast(`${repo.name} was added.`, "good");
  } catch (e) { if (e.message !== "signed out") toast(e.message, "bad"); }
  renderRoom();
  state.arrived = null;
}

// ------------------------------------------------------------------ talk

function renderMarkdownLite(text) {
  const out = [];
  const blocks = text.split(/```[a-zA-Z0-9_-]*\n?/);
  blocks.forEach((block, i) => {
    if (i % 2 === 1) { out.push(h("pre", null, block.replace(/\n$/, ""))); return; }
    for (const para of block.split(/\n{2,}/)) {
      if (!para.trim()) continue;
      const p = h("p");
      para.split(/(`[^`]+`|\*\*[^*]+\*\*)/).forEach((tok, j) => {
        if (j % 2 === 0) { tok.split("\n").forEach((line, k) => { if (k) p.append(h("br")); p.append(line); }); }
        else if (tok.startsWith("`")) p.append(h("code", null, tok.slice(1, -1)));
        else p.append(h("strong", null, tok.slice(2, -2)));
      });
      out.push(p);
    }
  });
  return out;
}

function renderTalk(agent) {
  const chat = state.chat[agent.id] || { lines: new Map(), busy: false, seen: new Set() };
  const lines = [...chat.lines.values()];
  const deployed = Boolean(agent.agentSpaceId);
  const ask = (text) => sendMessage(agent.id, text);
  const quick = ["How are my projects doing?", "What changed since yesterday?", "Take a look at the newest change waiting for review"];

  const dialog = h("div", { class: "dialog", id: "dialog" },
    lines.length ? lines.map((line) => renderLine(agent, line, chat)) : h("div", { class: "empty-talk" },
      agentSprite({ size: 72, eyes: deployed ? "square" : "hollow", seed: agent.id }),
      h("p", null, deployed ? `${agent.name} is ready to chat. Ask anything: how things are going, what went wrong, what to do next.` : `Start ${agent.name} first (on the Setup tab), then you can chat.`)));

  return h("div", { class: "sheet-body", id: "sheet-panel", role: "tabpanel", "aria-labelledby": "tab-talk" },
    dialog,
    deployed ? h("form", { class: "talk-form", onsubmit: (e) => {
      e.preventDefault();
      const field = e.target.elements.text;
      if (field.value.trim() && !agent.busy) { ask(field.value.trim()); field.value = ""; }
    } },
      lines.length ? null : h("div", { class: "quick" }, quick.map((q) => h("button", { type: "button", class: "btn ghost small", onclick: () => ask(q) }, q))),
      h("label", { class: "sr", for: "talk" }, `Your message to ${agent.name}`),
      h("textarea", { id: "talk", class: "textarea", name: "text", maxlength: 8000, "data-keep": "talk", placeholder: `Ask ${agent.name} anything…`, disabled: agent.busy,
        onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.target.form.requestSubmit(); } } }),
      h("button", { class: `btn go ${agent.busy ? "loading" : ""}`, type: "submit", "aria-disabled": agent.busy ? "true" : null }, agent.busy ? `${agent.name} is working on it…` : "Send")) : null,
  );
}

function renderLine(agent, line, chat) {
  const face = line.role === "operator"
    ? h("div", { class: "operator-face", "aria-hidden": "true" }, (line.by || session.email || "?").slice(0, 1).toUpperCase())
    : agentSprite({ size: 40, eyes: line.role === "system" ? "dizzy" : line.done ? "square" : "happy", seed: agent.id });
  const who = line.role === "operator" ? "You" : line.role === "system" ? "Crew Room" : agent.name;
  const bubble = h("div", { class: `bubble ${line.role === "agent" && !line.done ? "typing" : ""}` },
    line.text ? renderMarkdownLite(line.text) : line.role === "agent" ? h("span", { class: "hint" }, "Working on it") : "");
  const fresh = chat?.ready && !chat.seen.has(line.key); // arrived since the chat opened
  return h("div", { class: `line ${line.role} ${fresh ? "enter" : ""}`, dataset: { key: line.key } }, face, h("div", null, h("div", { class: "who-tag" }, who), bubble));
}

async function loadChat(agentId) {
  try {
    const data = await api("GET", `/api/agents/${agentId}/messages`);
    const chat = state.chat[agentId] || (state.chat[agentId] = { lines: new Map(), busy: false, seen: new Set() });
    let changed = data.messages.length !== chat.lines.size;
    for (const m of data.messages) {
      const old = chat.lines.get(m.key);
      if (!old || old.text !== m.text || old.done !== m.done) { chat.lines.set(m.key, m); changed = true; }
    }
    const agent = agentById(agentId);
    if (agent && agent.busy !== data.busy) { agent.busy = data.busy; changed = true; }
    if (changed && state.selected === agentId && state.tab === "talk") {
      const draftText = document.getElementById("talk")?.value;
      renderRoom();
      const field = document.getElementById("talk");
      if (field && draftText) field.value = draftText;
      document.getElementById("dialog")?.lastElementChild?.scrollIntoView({ block: "end" });
    }
    for (const key of chat.lines.keys()) chat.seen.add(key);
    chat.ready = true;
    clearTimeout(chatTimer);
    if (data.busy && state.selected === agentId && state.tab === "talk") chatTimer = setTimeout(() => loadChat(agentId), 1500);
  } catch (e) { if (e.message !== "signed out") toast(e.message, "bad"); }
}

let chatTimer = null;

async function sendMessage(agentId, text) {
  const agent = agentById(agentId);
  try {
    fx.sound("send");
    await api("POST", `/api/agents/${agentId}/messages`, { text });
    agent.busy = true;
    await loadChat(agentId);
    clearTimeout(chatTimer);
    chatTimer = setTimeout(() => loadChat(agentId), 1200);
  } catch (e) { toast(e.message, "bad"); }
}

// --------------------------------------------------------------- polling

let boardTimer = null;

async function refreshBoard() {
  try {
    const board = await api("GET", "/api/board");
    if (!session.access) return;
    const typing = ["orders", "name"].includes(document.activeElement?.dataset?.keep);
    board.agents.push(...state.board.agents.filter((a) => a.pending));
    state.board = board;
    if (state.selected && !agentById(state.selected)) { state.selected = null; state.draft = null; }
    if (!drag && !typing && !state.deploying) renderRoom();
  } catch { /* the next tick tries again */ }
}

function startPolling() {
  stopPolling();
  boardTimer = setInterval(() => { if (!document.hidden) refreshBoard(); }, 20000);
}

function stopPolling() { clearInterval(boardTimer); clearTimeout(chatTimer); }

// ------------------------------------------------------------------ boot

// Ambient loops (stars, idle agents) rest while the tab is hidden.
document.addEventListener("visibilitychange", () => document.documentElement.classList.toggle("asleep", document.hidden));

async function boot() {
  try {
    config = await (await fetch("/api/config")).json();
  } catch {
    showBootError("Cannot reach the crew room", "Check your connection, then try again.", boot);
    return;
  }
  // Local demo server (scripts/crew_dev.py): no Cognito, simulated AWS.
  if (config.dev && !session.access) session.save({ AccessToken: "dev" }, "operator@example.com");
  if (config.dev) window.crewDev = { signin, renderStart, state }; // lets the demo show every sign-in step
  if (session.access) await startRoom();
  else renderStart();
}
boot();
