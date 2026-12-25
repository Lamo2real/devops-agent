// Ctrl or Command with +, - and 0, on every keyboard: the menu knows only one place for the +.
// An address that main.rs answers and never opens, as in keys.js.
addEventListener("keydown", (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
  const chosen = new Map([["+", "larger"], ["=", "larger"], ["-", "smaller"], ["0", "normal"]]).get(e.key);
  if (!chosen) return;
  e.preventDefault();
  location.href = `crewroom:${chosen}`;
}, true);
