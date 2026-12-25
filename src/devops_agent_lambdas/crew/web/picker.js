// Picture tiles with a tick: what an agent may see and who hears about it, chosen from what is connected.
//
//   tiles({ label, items, toggle })   one row of tiles, for channels, accounts, tools or agents.
//                                     null when there is nothing to choose
//     items: [{ id, title, note, picture, on, locked, bad, action: { label, run } }]; picture: a drawn one
//   channelRow({ place, all, defaults, chosen, mentions, change, label })
//                                     the row "Channels", with whom to tag there. all: the channels of
//                                     GET /api/channels. place: a name for this row on the page

import { h, svg, ICON } from "./dom.js";
import * as rules from "./rules.js";
import { focusOn, shell } from "./ui.js";
import { KIND, picture } from "./icons.js";

export function tiles({ label, items, toggle }) {
  if (!items.length) return null;
  return h("fieldset", { class: "tiles" }, h("legend", null, label),
    h("div", { class: "cartridges" }, items.map((it) => {
      const about = `tile-${it.id}-about`;
      return h("div", { class: "tile", dataset: { tile: it.id } },
        h("label", { class: `cartridge ${it.bad ? "bad" : ""}` },
          h("input", { type: "checkbox", class: "sr", checked: it.on, disabled: it.locked, "data-keep": `tile-${it.id}`, "aria-describedby": it.note ? about : null,
            onchange: (e) => toggle(it.id, e.target.checked) }),
          h("span", { class: "slot", "aria-hidden": "true" }, svg(ICON.check)),
          h("span", { class: "tile-text" }, it.picture || null,
            h("span", null, h("strong", null, it.title), it.note ? h("span", { class: "about", id: about }, it.note) : null))),
        it.action ? h("button", { class: "link-btn", type: "button", "data-keep": `tile-${it.id}-action`, "aria-label": `${it.action.label}: ${it.title}`, onclick: it.action.run }, it.action.label) : null);
    })));
}

// ------------------------------------------------------------------ whom to tag

let asking = null; // {key, text, error}: the one open question "Who should Slack tag?"
export const closeTag = () => { asking = null; };

function askTag(key, who) {
  asking = { key, text: who, error: "" };
  shell.render();
  focusOn(`[data-keep="tag-${CSS.escape(key)}"]`);
}

// save(person): "" for nobody. True when it worked.
function tagForm(key, name, had, save, back = key) {
  const mine = asking;
  const done = async (person) => {
    if (person && !rules.slackMember(person)) { mine.error = "A member ID starts with U, like U0123ABCD."; shell.render(); focusOn(`[data-keep="tag-${CSS.escape(key)}"]`); return; }
    if (await save(person.trim().toUpperCase()) === false) return;
    closeTag();
    shell.render();
    focusOn(`[data-keep="${CSS.escape(back)}"]`);
  };
  return h("div", { class: "ask", role: "group", "aria-label": `Who Slack tags in ${name}` },
    h("label", { class: "field" }, h("strong", null, `Who should Slack tag in ${name} when a person is needed?`),
      h("span", { class: "hint" }, "In Slack, open their profile, press ⋮, then Copy member ID. Without a name, no phone rings."),
      h("input", { class: "input mono", value: mine.text, placeholder: "U0123ABCD", maxlength: 13, autocomplete: "off", spellcheck: "false", "data-keep": `tag-${key}`,
        oninput: (e) => { mine.text = e.target.value; }, onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); done(mine.text); } } })),
    mine.error ? h("p", { class: "error-text", role: "alert" }, mine.error) : null,
    h("div", { class: "button-row" },
      h("button", { class: "btn small", type: "button", "data-keep": "tag-ok", onclick: () => done(mine.text) }, "Tag this person"),
      had ? h("button", { class: "btn small ghost", type: "button", "data-keep": "tag-nobody", onclick: () => done("") }, "Tag nobody") : null,
      h("button", { class: "btn small ghost", type: "button", "data-keep": "tag-cancel", onclick: () => { closeTag(); shell.render(); focusOn(`[data-keep="${CSS.escape(back)}"]`); } }, "Cancel")));
}

// A button "Tag someone" that opens the question in its place. key: its data-keep, one per place.
export function tagButton({ key, name, who, save }) {
  return asking?.key === key ? tagForm(key, name, who, save)
    : h("button", { class: "link-btn", type: "button", "data-keep": key, "aria-label": `${who ? "Change who is tagged" : "Tag someone"}: ${name}`, onclick: () => askTag(key, who || "") }, who ? `Tags ${who}. Change` : "Tag someone");
}

// change({ channels, mentions }) gets the new choice.
export function channelRow({ place, all, defaults = [], chosen, mentions = {}, change, label = "Channels", email = true, none = rules.defaultsLine(all, defaults, email) }) {
  const row = tiles({ label, toggle: (id, on) => change(rules.withChannel(chosen, mentions, id, on)), items: all.map((c) => {
    const on = chosen.includes(c.id), state = rules.tileState(c, on), key = `${place}-${c.id}`;
    return { id: c.id, title: rules.channelName(c), note: state.note, bad: state.bad, on, picture: picture(KIND[c.kind], 32), locked: !on && chosen.length >= rules.MAX_CHANNELS,
      action: on && c.kind === "slack" && asking?.key !== key ? { label: mentions[c.id] ? "Change who is tagged" : "Tag someone", run: () => askTag(key, mentions[c.id] || "") } : null };
  }) });
  if (!row) return null;
  const tagged = all.find((c) => asking?.key === `${place}-${c.id}` && chosen.includes(c.id));
  return h("div", { class: "channel-row" }, row,
    tagged ? tagForm(asking.key, rules.channelName(tagged), mentions[tagged.id], async (person) => {
      const people = { ...mentions };
      if (person) people[tagged.id] = person; else delete people[tagged.id];
      change({ channels: chosen, mentions: people });
    }, `tile-${tagged.id}-action`) : null,
    chosen.length ? null : h("p", { class: "hint", role: "status" }, none));
}
