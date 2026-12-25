// "Get the app": the crew room as an app on this computer or phone, or on another one.
// In a browser the button is there until the app is on this device. In the app itself it is gone.

import { h, svg } from "./dom.js";
import { qrSvg } from "./qr.js";
import { browserOf, desktopApp, deviceOf, megabytes } from "./device.js";
import { api, busyButton, copyRow, drawerBack, focusOn, keepFocus, modal, shell, toast } from "./ui.js";

const DOWNLOAD = '<svg width="14" height="14" viewBox="0 0 7 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M3 0h1v3h1v1H4v1H3V4H2V3h1zM0 5h1v1h5V5h1v2H0z"/></svg>';
// What to look for on the screen, drawn like the real buttons.
const SIGNS = {
  share: '<svg class="sign" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 9H5.5v11.5h13V9H16M12 15V3M8.5 6.5 12 3l3.5 3.5"/></svg>',
  add: '<svg class="sign" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" rx="4"/><path d="M12 8v8M8 12h8"/></svg>',
  menu: '<svg class="sign" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h10"/></svg>',
  dots: '<svg class="sign" viewBox="0 0 24 24" aria-hidden="true"><path class="dot" d="M5 12h.01M12 12h.01M19 12h.01"/></svg>',
  dotsUp: '<svg class="sign" viewBox="0 0 24 24" aria-hidden="true"><path class="dot" d="M12 5v.01M12 12v.01M12 19v.01"/></svg>',
};
const sign = (name) => svg(SIGNS[name]);

const DEVICES = [["iphone", "iPhone"], ["ipad", "iPad"], ["android", "Android phone or tablet"], ["mac", "Mac"], ["windows", "Windows"], ["linux", "Linux"], ["chromebook", "Chromebook"]];
const nameOf = (id) => DEVICES.find(([d]) => d === id)[1];
const HANDHELD = ["iphone", "ipad", "android"];

const ua = navigator.userAgent;
const here = deviceOf({ ua, touch: navigator.maxTouchPoints, coarse: matchMedia("(pointer: coarse)").matches });
const browser = browserOf(ua);
const address = `${location.origin}/`;

const s = { on: false, device: here, files: null, version: "", installing: false, accepted: false, visit: 0 };

// Said by a screen reader. It stays in the page, because the dialog is drawn anew each time.
const news = h("p", { class: "sr", role: "status" });
document.body.append(news);
const say = (text) => { news.textContent = text; };

// ------------------------------------------------------------ is this the app?

const shownAs = (mode) => matchMedia(`(display-mode: ${mode})`);
const WINDOWS = ["standalone", "minimal-ui", "window-controls-overlay"].map(shownAs);
const FULL = shownAs("fullscreen");

// In full screen a tab of the browser and the app say the same, so what this window was before counts.
const WINDOW = "crew.window";
function ownWindow() {
  if (WINDOWS.some((w) => w.matches)) sessionStorage.setItem(WINDOW, "app");
  else if (!FULL.matches) sessionStorage.removeItem(WINDOW);
  return sessionStorage.getItem(WINDOW) === "app";
}
const insideApp = () => desktopApp(ua) || navigator.standalone === true || ownWindow();

// The browser says when it installed the crew room. It offers installing again only once the
// app was removed, so that takes the note away. An iPhone says neither: there the person tells us.
const INSTALLED = "crew.app"; // "installed", or "removed" after "Not there any more?"
const installedHere = () => localStorage.getItem(INSTALLED) === "installed";
const offered = () => !insideApp() && !installedHere();

let offer = null; // what the browser gave us to open its own "Install" question; works once

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault(); // our button asks, not a bar of the browser
  offer = e;
  s.accepted = false;
  localStorage.removeItem(INSTALLED);
  shell.render();
});
window.addEventListener("appinstalled", () => {
  offer = null;
  localStorage.setItem(INSTALLED, "installed");
  gone();
  toast("Crew Room is installed. You find it with your other apps.", "good");
});
// Chrome moves the open page into the app's window when it installs it.
for (const w of [...WINDOWS, FULL]) w.addEventListener("change", () => gone());

// The button went away, or came back: an open dialog about it closes too.
function gone() {
  if (!offered()) {
    clearTimeout(waiting);
    Object.assign(s, { on: false, installing: false, accepted: false, visit: s.visit + 1 });
  }
  shell.render();
  if (shell.state?.board) keepFocus("#content");
}

// The answer to the question comes first, and "appinstalled" only when the browser is done.
const INSTALL_TIME = 30000;
let waiting = 0;

async function install() {
  const ask = offer;
  if (!ask || s.installing) return;
  offer = null;
  Object.assign(s, { installing: true, accepted: false });
  shell.render();
  try {
    await ask.prompt();
    s.accepted = (await ask.userChoice).outcome === "accepted";
  } catch { /* the steps in the menu are shown instead */ }
  if (!s.accepted || !offered()) return stopWaiting();
  shell.render();
  say("Your browser is installing Crew Room.");
  waiting = setTimeout(stopWaiting, INSTALL_TIME);
}

// Not installed, or not that we know: the steps in the menu of the browser.
function stopWaiting() {
  s.installing = false;
  shell.render();
  keepFocus('[data-keep="app-install"]', ".app-dialog header button");
}

// ------------------------------------------------------------ the button and the dialog

export const button = () => (offered()
  ? h("button", { class: "btn ghost small get-app", type: "button", "data-keep": "get-app", "aria-haspopup": "dialog", onclick: open }, svg(DOWNLOAD), "Get the app") : null);

export const isOpen = () => s.on;
export function reset() { Object.assign(s, { on: false, device: here, visit: s.visit + 1 }); }

function open() {
  Object.assign(s, { on: true, device: here, files: null, visit: s.visit + 1 });
  say("");
  shell.render();
  focusOn(".app-dialog header button");
  look(s.visit);
}

export function close() {
  reset();
  shell.render();
  focusOn('[data-keep="get-app"]');
}

// Without an answer in time there is no download, and installing from the browser comes first.
const LOOK_TIME = 6000;

async function look(visit) {
  let found;
  try { found = await Promise.race([api("GET", "/api/app"), new Promise((done) => { setTimeout(done, LOOK_TIME); })]); } catch (e) { if (e.signedOut) return; }
  if (visit !== s.visit) return;
  Object.assign(s, { files: found?.files || [], version: found?.version || "" });
  shell.render();
  if (DOWNLOADS[s.device]) say(DOWNLOADS[s.device]() ? "The download is ready." : "There is no download right now. Install it from your browser.");
}

function show(device) {
  s.device = device;
  shell.render();
  document.querySelector(".app-dialog .drawer-body")?.scrollTo(0, 0);
  focusOn("#app-device");
}

const file = (name) => s.files?.find((f) => f.name === name);
const steps = (...lines) => h("ol", { class: "app-steps" }, lines.filter(Boolean).map((line) => h("li", null, h("div", null, line))));
const b = (text) => h("strong", null, text);
const part = (title, ...children) => h("section", { class: "app-part" }, h("h3", null, title), children);

const downloadButton = (f, label, kind = "go") => h("a", { class: `btn ${kind}`, href: f.url, rel: "noreferrer", "data-keep": `app-${f.name}` }, svg(DOWNLOAD), label);
const about = (f, more) => h("p", { class: "hint" }, `Version ${s.version}, ${megabytes(f.size)}. ${more}`);
const paste = () => [b("Give it this address"), " when it asks for your crew room:", copyRow(address, "Copy the address of your crew room")];
const unsigned = (who) => h("p", { class: "hint" }, `Why the extra question? The app has no paid ${who} certificate yet, so your computer does not know who made it. You only do this once. If your company blocks it, install from the browser instead.`);

// ------------------------------------------------------------ the downloads

function macDownload() {
  const f = file("Crew-Room.dmg");
  return f && part("Download the app", h("div", null, downloadButton(f, "Download for Mac")), about(f, "For macOS 13 or newer, with an Apple or an Intel chip."),
    steps(
      [b("Open the file"), " Crew-Room.dmg from your Downloads, and drag Crew Room into Applications."],
      [b("Open Crew Room"), " from Applications. Your Mac says it can't check the app. Press ", b("Done"), ", not Move to Trash."],
      ["Open ", b("System Settings"), ", then ", b("Privacy & Security"), ". Scroll down to Security, press ", b("Open Anyway"), ", confirm, and type the password of your Mac. The button is there for about an hour after you tried to open the app."],
      paste()),
    unsigned("Apple"));
}

function windowsDownload() {
  const f = file("Crew-Room-Setup.exe");
  return f && part("Download the app", h("div", null, downloadButton(f, "Download for Windows")), about(f, "For Windows 10 or 11, with an Intel or AMD chip."),
    steps(
      [b("Open the file"), " Crew-Room-Setup.exe from your Downloads. If Edge holds it back, point at the file in the list of downloads, press the three dots and ", b("Keep"), ", then ", b("Show more"), " and ", b("Keep anyway"), "."],
      ["If Windows says ", b("Windows protected your PC"), ", press ", b("More info"), ", then ", b("Run anyway"), ". Follow the installer."],
      paste()),
    unsigned("Windows"),
    h("p", { class: "hint" }, "If the message is from Smart App Control, Windows lets nobody make an exception. Leave that protection on, and install from the browser instead."));
}

function linuxDownload() {
  const deb = file("Crew-Room.deb"), image = file("Crew-Room.AppImage");
  if (!deb && !image) return null;
  const debSteps = deb && [h("div", null, downloadButton(deb, "Download for Ubuntu or Debian")), about(deb, "The .deb file, for computers with an Intel or AMD chip."),
    steps(
      [b("Open the file"), " Crew-Room.deb from your Downloads, press ", b("Install"), " and type your password. Your computer may warn that the app does not come from its own store.",
        h("p", { class: "hint" }, "It doesn't open? Install it in the Terminal:"), copyRow("sudo apt install ~/Downloads/Crew-Room.deb", "Copy the command")],
      [b("Open Crew Room"), " from your apps."],
      paste())];
  const imageSteps = image && [h("div", null, downloadButton(image, "Download for other Linux", deb ? "" : "go")), about(image, "The .AppImage file, for computers with an Intel or AMD chip."),
    steps(
      [b("Allow it to start"), ": right-click Crew-Room.AppImage in your Downloads, choose ", b("Properties"), ", and turn on ", b("Executable as Program"), " (it can also be under Permissions)."],
      [b("Double-click the file."), " If nothing happens, your Linux misses a part that such files need. Install from the browser instead."],
      paste())];
  return part("Download the app", debSteps || imageSteps,
    debSteps && imageSteps ? h("details", { class: "app-more", "data-keep": "app-other-linux" }, h("summary", null, "Not Ubuntu or Debian?"), h("div", null, imageSteps)) : null);
}

const DOWNLOADS = { mac: macDownload, windows: windowsDownload, linux: linuxDownload };

// ------------------------------------------------------------ installing from the browser

const CHROME = ["In ", b("Chrome"), ", press the three dots ", sign("dotsUp"), " at the top right, then ", b("Cast, save and share"), ", then ", b("Install page as app"), "."];
const EDGE = ["In ", b("Edge"), ", press the three dots ", sign("dots"), " at the top right, then ", b("More tools"), ", ", b("Apps"), ", ", b("Install this site as an app"), "."];
const SAFARI = ["In ", b("Safari"), ", choose ", b("File"), " in the menu bar, then ", b("Add to Dock"), ", then ", b("Add"), "."];
const WAYS = { mac: { safari: SAFARI, chrome: CHROME, edge: EDGE }, windows: { edge: EDGE, chrome: CHROME }, linux: { chrome: CHROME, edge: EDGE }, chromebook: { chrome: CHROME } };

function computerSteps(device) {
  const ways = WAYS[device];
  const mine = device === here && ways[browser];
  const copyOf = (line) => line.map((x) => (x instanceof Node ? x.cloneNode(true) : x)); // a line can be drawn again
  if (mine) return steps(copyOf(mine), "Open Crew Room from your apps, and sign in if it asks.");
  return steps(["Open this address in one of the browsers below:", copyRow(address, "Copy the address for the browser")],
    Object.values(ways).map((line) => h("p", null, copyOf(line))), "Open Crew Room from your apps, and sign in if it asks.");
}

// A picture of what to tap: a piece of the phone's own screen, the thing to tap in orange.
const pic = (...parts) => h("div", { class: "app-pic", "aria-hidden": "true" }, parts);
const spot = (...parts) => h("span", { class: "app-spot" }, parts);
const row = (label, mark) => pic(h("span", { class: "app-row app-spot" }, h("span", null, label), sign(mark)));
const PICS = {
  bar: () => pic(["menu", "dots", "share"].map((mark, i) => [i ? h("span", { class: "app-or" }, "or") : null, spot(sign(mark))])),
  share: () => row("Share", "share"),
  address: (mark) => pic(h("span", { class: "app-address" }, location.host), spot(sign(mark))),
  home: () => row("Add to Home Screen", "add"),
  more: () => pic(spot(sign("dots"), "View More")),
  add: (web) => pic(web ? h("span", { class: "app-row" }, h("span", null, "Open as Web App"), h("span", { class: "app-on" })) : null, h("span", { class: "app-end" }, spot("Add"))),
  shortcut: () => pic(spot("Install and create shortcut")),
  install: () => pic(h("span", { class: "app-end" }, spot("Install"))),
  icon: () => pic(h("span", { class: "app-icon" }, h("img", { src: "/icons/icon-192.png", alt: "", width: 52, height: 52 }), "Crew Room")),
};
const step = (picture, line, hint) => [h("p", null, line), hint ? h("p", { class: "hint" }, hint) : null, picture];
const openIt = () => step(PICS.icon(), ["Go to your Home Screen. Find ", b("Crew Room"), ", tap it and sign in."]);

function appleSteps(device) {
  const own = device === here ? browser : "safari";
  // Opened inside Slack, Teams or a mail: such a window has no way to the Home Screen.
  if (own === "other") {
    return steps([h("p", null, "Copy this address:"), copyRow(address, "Copy the address of your crew room")],
      ["Open ", b("Safari"), ", paste the address and sign in."], ["Tap ", b("Get the app"), " there. It shows the next steps."]);
  }
  const missing = "Not in the list? Tap Edit Actions at the very bottom and add it.";
  const ipad = device === "ipad";
  const share = own !== "safari" ? [own === "chrome" ? step(PICS.address("share"), ["Tap ", b("Share"), " to the right of the address."])
    : step(PICS.share(), ["Open the menu of your browser and tap ", b("Share"), "."])]
    : ipad ? [step(PICS.address("share"), ["Tap ", b("Share"), " at the top right."])]
      : [step(PICS.bar(), "Look at the bottom of the screen. Tap the sign you see there:", "Do you see none? Scroll up a little."),
        step(PICS.share(), ["Tap ", b("Share"), "."], "Did a list with apps and people open already? Go on with step 3.")];
  return steps(...share,
    ipad ? step(PICS.more(), ["Tap ", b("View More"), "."], "No View More? Tap the three dots, or go on with the next step.") : null,
    step(PICS.home(), ["Scroll down in the list. Tap ", b("Add to Home Screen"), "."], missing),
    step(PICS.add(own === "safari"), own === "safari" ? ["Leave ", b("Open as Web App"), " on. Tap ", b("Add"), " at the top right."] : ["Tap ", b("Add"), "."]),
    openIt());
}

function androidSteps(device) {
  if (device === here && browser !== "chrome") {
    return steps(["Open the menu of your browser. Tap ", b("Install"), " or ", b("Add to Home screen"), ". If you find neither, open this page in Chrome."], openIt());
  }
  return steps(step(PICS.address("dotsUp"), ["In Chrome, tap the ", b("three dots"), " to the right of the address."]),
    step(PICS.shortcut(), ["Tap ", b("Install and create shortcut"), "."], "In an older Chrome it is called Add to Home screen."),
    step(PICS.install(), ["Tap ", b("Install"), "."]), openIt());
}

// An iPhone never tells a page that it was added. So the person says it, and the button goes.
function added() {
  localStorage.setItem(INSTALLED, "installed");
  gone();
  toast("Get the app is gone from this browser. You find it again at the end of Setup.", "good");
}
const finished = () => h("section", { class: "app-part app-done" }, h("h3", null, HANDHELD.includes(here) ? "Is Crew Room on your Home Screen?" : "Is Crew Room with your other apps?"),
  h("p", null, "Then you don't need this button any more."),
  h("div", null, h("button", { class: "btn go", type: "button", "data-keep": "app-added", onclick: added }, "Yes, it is there")));

/** At the end of Setup, while the button is hidden in a browser: the app was removed, or the tap was a mistake. */
export const bringBack = () => (installedHere() && !insideApp()
  ? h("p", { class: "hint" }, "Crew Room is on this device. ", h("button", { class: "link-btn", type: "button", "data-keep": "app-again", onclick: () => { localStorage.setItem(INSTALLED, "removed"); open(); } }, "Not there any more?")) : null);

// The sign-in is kept in sessionStorage (auth.js), which ends with the window.
const again = () => h("p", { class: "hint" }, "When you close the app, it forgets your sign-in. You sign in again the next time.");

function browserInstall(device, first) {
  const title = first ? `Put it on your ${HANDHELD.includes(device) ? "home screen" : "computer"}` : "Or install it from your browser";
  if (device === here && (offer || s.installing)) {
    return part(title, h("p", null, s.installing && s.accepted ? "Your browser is installing it. This can take a moment." : "Your browser can do it in one step. There is nothing to download."),
      h("div", null, busyButton({ busy: s.installing, label: "Install", busyLabel: "Installing…", kind: first ? "go" : "", "data-keep": "app-install", onclick: install })), again());
  }
  const how = device === "android" ? androidSteps(device) : HANDHELD.includes(device) ? appleSteps(device) : computerSteps(device);
  const start = device === here && s.accepted ? "Look for Crew Room with your other apps first. If it is not there, do this:"
    : first ? "" : "Nothing to download, and no extra questions.";
  return part(title, start ? h("p", null, start) : null, how, again());
}

// ------------------------------------------------------------ drawing it

const scan = (device) => h("section", { class: "app-scan" }, h("div", { class: "qr" }, qrSvg(address, { label: "Picture with the address of your crew room" })),
  h("div", null, h("h3", null, `Open the crew room on your ${device === "android" ? "phone or tablet" : nameOf(device)}`),
    h("p", null, `Point its camera at this picture and tap the address. Then follow the steps below on it${device === "android" ? "" : ", in Safari"}.`),
    copyRow(address, "Copy the address")));

function body() {
  const { device } = s;
  const handheld = HANDHELD.includes(device);
  if (handheld) {
    const mine = device === here;
    const byHand = mine && !offer && !s.installing && !(here !== "android" && browser === "other");
    return [mine ? null : scan(device), browserInstall(device, true), byHand ? finished() : null];
  }
  const download = DOWNLOADS[device] && !s.files ? part("Download the app", h("p", { class: "hint" }, "Looking for the newest version…")) : DOWNLOADS[device]?.();
  // A computer says itself when the app is installed, so it only asks after "Not there any more?".
  const mistaken = device === here && !offer && !s.installing && localStorage.getItem(INSTALLED) === "removed";
  return [device === here || !download ? null : h("p", { class: "hint" }, `Do this on the ${nameOf(device)} computer.`), download, browserInstall(device, !download), mistaken ? finished() : null];
}

export function render() {
  const { device } = s;
  return drawerBack(close, h("div", { class: "drawer frame app-dialog", role: "dialog", "aria-modal": modal(), "aria-labelledby": "app-title" },
    h("header", null, h("h2", { id: "app-title" }, "Get the app"), h("button", { class: "btn ghost small", type: "button", onclick: close }, "Close")),
    h("div", { class: "drawer-body" },
      h("p", null, "The crew room with its own icon and window, so it is always one press away."),
      h("p", { class: "app-device", id: "app-device", tabindex: "-1" }, device === here ? "For this device: " : "For another device: ", b(nameOf(device))),
      body(),
      h("details", { class: "app-more", "data-keep": "app-others" }, h("summary", null, "Other devices"),
        h("div", { class: "app-devices" }, DEVICES.filter(([id]) => id !== device).map(([id, label]) =>
          h("button", { class: "btn small", type: "button", "data-keep": `app-for-${id}`, onclick: () => show(id) }, label)))))));
}
