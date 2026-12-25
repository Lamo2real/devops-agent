// The start page: asks for the address, or opens the one the app remembers.
// src/main.rs checks the address and opens the window; this page only shows how it went.
const { invoke } = window.__TAURI_INTERNALS__;
const $ = (id) => document.getElementById(id);
const parts = ["opening", "failed", "ask"];
const show = (part) => parts.forEach((id) => { $(id).hidden = id !== part; });

function ask(problem = "") {
  show("ask");
  $("wrong").textContent = problem;
  $("address").setAttribute("aria-invalid", String(Boolean(problem)));
  $("address").focus();
  $("address").select();
}

function failed(problem) {
  show("failed");
  document.querySelector("#failed .problem").textContent = problem;
  $("again").focus();
}

async function open(onProblem) {
  show("opening");
  try {
    await invoke("open_room", { address: $("address").value, agent: navigator.userAgent });
  } catch (problem) { onProblem(String(problem)); }
}

$("ask").addEventListener("submit", (e) => { e.preventDefault(); open(ask); });
$("again").addEventListener("click", () => open(failed));
$("change").addEventListener("click", () => ask());

const view = await invoke("start_view");
$("address").value = view.address;
if (view.open) open(failed);
else if (view.problem) failed(view.problem);
else ask();
