// The orange block creature: square eyes, side arms, four legs, drawn as crisp SVG.

import { svg } from "./dom.js";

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

export function agentSprite({ size = 64, eyes = "square", motion = "idle", ghost = false, seed = "" } = {}) {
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
  if (!ghost) keepTime(el, seed);
  return el;
}

// Own rhythm per agent: no two blink or glance at the same time.
export function keepTime(el, seed) {
  const n = beat(seed);
  el.style.setProperty("--beat", `-${(n % 50) / 10}s`);
  el.style.setProperty("--glance", `-${(n % 90) / 10}s`);
}
