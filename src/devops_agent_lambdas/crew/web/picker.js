// Picture tiles with a tick: what an agent may see and who hears about it, chosen from what is connected.
//
//   tiles({ label, items, toggle })               one row of tiles, for channels, accounts or tools.
//                                                 null when there is nothing to choose
//     items: [{ id, title, note, picture, on, locked, bad, action: { label, run } }]
//   channelRow({ all, defaults, chosen, mentions, change, tag })
//                                                 the row "Channels": all is what GET /api/channels gives

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";

const box = (inner) => `<svg width="28" height="28" viewBox="0 0 14 14" shape-rendering="crispEdges" aria-hidden="true">${inner}</svg>`;
export const PICTURE = {
  slack: box('<path fill="currentColor" d="M4 1h2v12H4zM8 1h2v12H8zM1 4h12v2H1zM1 8h12v2H1z"/>'),
  teams: box('<path fill="currentColor" d="M1 1h12v1H1zM1 12h12v1H1zM1 2h1v10H1zM12 2h1v10h-1zM4 4h6v2H8v5H6V6H4z"/>'),
  email: box('<path fill="currentColor" d="M1 3h12v1H1zM1 10h12v1H1zM1 4h1v6H1zM12 4h1v6h-1zM3 5h1v1H3zM4 6h2v1H4zM6 7h2v1H6zM8 6h2v1H8zM10 5h1v1h-1z"/>'),
};

export function tiles({ label, items, toggle }) {
  if (!items.length) return null;
  return h("fieldset", { class: "tiles" }, h("legend", null, label),
    h("div", { class: "cartridges" }, items.map((it) => {
      const about = `tile-${it.id}-about`;
      return h("div", { class: "tile", dataset: { tile: it.id } },
        h("label", { class: `cartridge ${it.bad ? "bad" : ""}` },
          h("input", { type: "checkbox", class: "sr", checked: it.on, disabled: it.locked, "data-keep": `tile-${it.id}`, "aria-describedby": about,
            onchange: (e) => toggle(it.id, e.target.checked) }),
          h("span", { class: "slot", "aria-hidden": "true" }, svg(ICON.check)),
          h("span", { class: "tile-text" }, it.picture ? svg(it.picture) : null,
            h("span", null, h("strong", null, it.title), h("span", { class: "about", id: about }, it.note)))),
        it.action ? h("button", { class: "link-btn", type: "button", "data-keep": `tile-${it.id}-action`, "aria-label": `${it.action.label}: ${it.title}`, onclick: it.action.run }, it.action.label) : null);
    })));
}

// change({ channels, mentions }) gets the new choice. tag(id): somebody wants to tag a person there.
export function channelRow({ all, defaults = [], chosen, mentions = {}, change, tag, label = "Channels" }) {
  const toggle = (id, on) => change(rules.withChannel(chosen, mentions, id, on));
  const row = tiles({ label, toggle, items: all.map((c) => {
    const on = chosen.includes(c.id), state = rules.tileState(c, on);
    return { id: c.id, title: rules.channelName(c), note: state.note, bad: state.bad, on, picture: PICTURE[c.kind], locked: !on && chosen.length >= rules.MAX_CHANNELS,
      action: on && tag && c.kind === "slack" ? { label: mentions[c.id] ? "Change who is tagged" : "Tag someone", run: () => tag(c.id) } : null };
  }) });
  if (!row) return null;
  return h("div", { class: "channel-row" }, row, chosen.length ? null : h("p", { class: "hint", role: "status" }, rules.defaultsLine(all, defaults)));
}
