// Just enough Markdown for chat replies: paragraphs, **bold**, `code` and fenced blocks.
// Everything is built with DOM nodes, never innerHTML, so replies cannot inject markup.

import { h } from "./dom.js";

export function renderMarkdownLite(text) {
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
