// Windows gives a key press to the page and not to the app's menu. This passes on the menu's own
// shortcuts, as an address that main.rs answers and never opens. (AltGr is Ctrl and Alt: it types.)
addEventListener("keydown", (e) => {
  const key = e.key.toLowerCase();
  const ctrl = e.ctrlKey && !e.altKey && !e.shiftKey;
  const chosen = key === "f5" || (ctrl && key === "r") ? "reload" : ctrl && key === "q" ? "quit" : "";
  if (!chosen) return;
  e.preventDefault();
  location.href = `crewroom:${chosen}`;
}, true);
