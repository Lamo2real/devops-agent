// Just enough Markdown for chat replies: paragraphs, headings, lists, **bold**, `code`,
// links and fenced blocks. Everything is built with DOM nodes, never innerHTML, so replies
// cannot inject markup, and only http and https links become links.

import { h } from "./dom.js";

const INLINE = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]\n]+\]\(https?:\/\/(?:[^\s()]|\([^\s()]*\))+\)|https?:\/\/[^\s<>`]+)/i;
const HEADING = /^\s{0,3}#{1,6}\s+(.+?)\s*#*$/;
const ITEM = /^\s*(?:[-*]|(\d{1,3})[.)])\s+(.+)$/;

const link = (href, label) => h("a", { href, target: "_blank", rel: "noopener noreferrer" }, label);

const may = (links, url) => (typeof links === "function" ? links(url) : links);

// A bare address, without the full stop or bracket that ends the sentence around it.
function bareLink(text, links) {
  const end = text.match(text.includes("(") ? /[.,;:!?'"\]*_]+$/ : /[.,;:!?'"\])*_]+$/)?.[0] || "";
  const url = text.slice(0, text.length - end.length);
  return may(links, url) ? [link(url, url), end] : text;
}

function inline(text, links = true) {
  return text.split(INLINE).map((tok, i) => {
    if (i % 2 === 0) return tok;
    if (tok.startsWith("`")) return h("code", null, tok.slice(1, -1));
    if (tok.startsWith("**")) return h("strong", null, inline(tok.slice(2, -2), links));
    if (!links) return tok;
    if (!tok.startsWith("[")) return bareLink(tok, links);
    const cut = tok.indexOf("]("), url = tok.slice(cut + 2, -1), words = inline(tok.slice(1, cut), false);
    return may(links, url) ? link(url, words) : words;
  });
}

// `open` is the paragraph or list item the next line continues; `list` the list it is in.
function prose(block, links) {
  const out = [];
  let open = null, list = null, blank = false;
  for (const line of block.split("\n")) {
    if (!line.trim()) { blank = true; continue; }
    const heading = line.match(HEADING);
    const item = line.match(ITEM);
    if (heading) {
      out.push(h("p", { dir: "auto" }, h("strong", null, inline(heading[1], links))));
      open = list = null;
    } else if (item) {
      const tag = item[1] ? "OL" : "UL";
      if (list?.tagName !== tag) out.push(list = h(tag, { start: item[1] && item[1] !== "1" ? item[1] : null }));
      list.append(open = h("li", { dir: "auto" }, inline(item[2], links)));
    } else if (open && (!blank || (list && /^\s/.test(line)))) {
      open.append(h("br"), ...inline(line, links).flat());
    } else {
      out.push(open = h("p", { dir: "auto" }, inline(line, links)));
      list = null;
    }
    blank = false;
  }
  return out;
}

// `links: false`: for text that may quote a ticket or a log, where an address is somebody else's. It can also be
// a function that says for each address whether it may be a link.
export function renderMarkdownLite(text, { links = true } = {}) {
  return text.split(/```[a-zA-Z0-9_-]*\n?/).flatMap((block, i) => (i % 2 ? h("pre", null, block.replace(/\n$/, "")) : prose(block, links)));
}
