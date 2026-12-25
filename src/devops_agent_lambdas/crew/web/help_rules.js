// What Help works out without the page: which guide row fits an error, the steps of an answer,
// what kind of file something is, and what a guide's Markdown says. Pure functions, so
// tests/test_crew_web.py runs them in Node.

// ---------------------------------------------------------------- answers

// While an answer is still being written its last marker may be half there.
export const withoutHalfMarker = (text) => String(text).replace(/\[(?:\[[^\]\n]*\]?)?$/, "");

// An answer in parts: {text}, and {admin} for what is meant for the admin. That part starts with the line
// "**Copy for your admin**" and ends at the next heading or mark, or at the first plain line after its steps.
export function answerParts(text) {
  const parts = [{ text: "" }];
  let steps = false, code = false;
  for (const line of String(text).split("\n")) {
    const last = parts.at(-1);
    if (!code && /^\s*(?:#+\s*)?\**Copy for your admin:?\**:?\s*$/i.test(line)) { parts.push({ admin: "" }); steps = false; continue; }
    const fence = /^\s*```/.test(line);
    if ("admin" in last && !code) {
      const item = fence || /^\s*(?:[-*]|\d{1,3}[.)])\s/.test(line);
      if (/^#{1,6}\s|^\*\*[^*]+\*\*:?$|\[\[/.test(line) || (steps && !item && /^\S/.test(line))) parts.push({ text: "" });
      else if (item) steps = true;
    }
    if (fence) code = !code;
    const at = parts.at(-1), key = "admin" in at ? "admin" : "text";
    at[key] += `${line}\n`;
  }
  return parts.map((part) => ("admin" in part ? { admin: part.admin.trim() } : part)).filter((part) => (part.admin ?? part.text).trim());
}

// Which addresses of an answer may be links: only those the server found in the guide. The text is a model's,
// which read tickets and logs, so what it wrote does not decide it.
const end = (url) => url.replace(/[.,;:!?*_]+$/, "").replace(/\/+$/, "");
export const onlyLinks = (known) => (url) => (known || []).includes(end(url));

const bare = (text) => text.replace(/\s*\[\[[^\]\n]*\]\]/g, "").replace(/\*\*|`/g, "").replace(/\s+/g, " ").trim();

// The numbered steps of an answer, each with the place its "Show me" opens.
export function stepsOf(text) {
  const steps = [];
  let open = null;
  const own = answerParts(text).map((part) => part.text || "").join("\n"); // the admin's steps are not the person's
  for (const line of own.split("\n")) {
    const item = line.match(/^\s*\d{1,3}[.)]\s+(.+)$/);
    if (item) steps.push(open = { text: item[1] });
    else if (!line.trim() || /^\S/.test(line)) open = null;
    else if (open) open.text += ` ${line.trim()}`;
  }
  return steps.map((step) => ({ text: bare(step.text), place: step.text.match(/\[\[go:([^\]\s]+)\]\]/)?.[1] || "" }));
}

// ------------------------------------------------------------------ guide

const same = (text) => String(text).toLowerCase().replace(/[’‘]/g, "'").replace(/[“”"]/g, "").replace(/\s+/g, " ").trim();

// The row of the guide's error table that fits what is on the screen, by the row's fixed words:
// "*… couldn't get started*" fits "Scout couldn't get started. Please try again."
export function rowFor(rows, shown) {
  const text = same(shown);
  let best = null, most = 0;
  for (const row of rows || []) {
    for (const [, bold, italic, code] of String(row.see).matchAll(/\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`/g)) {
      const pieces = same(bold || italic || code).split("…").map((p) => p.trim()).filter(Boolean);
      const size = pieces.join("").length;
      let from = 0;
      const fits = pieces.every((p) => { const at = text.indexOf(p, from); from = at + p.length; return at >= 0; });
      if (fits && size >= 10 && size > most) { best = row; most = size; }
    }
  }
  return best;
}

// The guide is written for a wide page. Here its lines are joined, its links to other parts become plain
// words, and a table becomes rows: [{text}] and [{head, rows}].
export function guideBlocks(markdown) {
  const plain = (line) => line.replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]+)\]\((?!https?:)[^)]*\)/g, "$1")
    .replace(/(^|[^*\\])\*(?![*\s])([^*\n]+)\*(?!\*)/g, "$1“$2”").replace(/\\([|*_])/g, "$1");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((cell) => plain(cell.trim()));
  const blocks = [];
  let lines = [], table = null, code = false;
  const flush = () => { if (lines.join("").trim()) blocks.push({ text: lines.join("\n") }); lines = []; };
  for (const raw of String(markdown).split("\n")) {
    if (/^\s*```/.test(raw)) { table = null; code = !code; lines.push(raw.trim()); continue; }
    if (code) { lines.push(raw); continue; }
    if (/^\s*\|/.test(raw)) {
      if (!table) { flush(); blocks.push(table = { head: cells(raw), rows: [] }); }
      else if (!/^[\s|:-]+$/.test(raw)) table.rows.push(cells(raw));
      continue;
    }
    table = null;
    const line = plain(raw.replace(/^\s*>\s?/, "")).trimEnd();
    const starts = !line.trim() || /^\s*(?:#{1,6}\s|[-*]\s|\d{1,3}[.)]\s|-{3,}$)/.test(line);
    const before = lines.at(-1);
    if (/^-{3,}$/.test(line)) lines.push("");
    else if (starts || !before?.trim() || /^#|^```/.test(before)) lines.push(line);
    else lines[lines.length - 1] = `${before} ${line.trim()}`;
  }
  flush();
  return blocks;
}

// ------------------------------------------------------------------ money

// "" until most of today's money is used. `says`: HELP_SAYS.
export function moneyLeft(budget, says) {
  const { limitUsd: limit, usedUsd: used } = budget || {};
  return limit && used < limit && used >= limit * 0.8 ? says.low((limit - used).toFixed(2), limit) : "";
}

// `full`: the server says that not even a short question fits any more.
export const usedUp = (budget, now) => Boolean(budget && (budget.full || budget.usedUsd >= budget.limitUsd) && now < budget.resetsAt);

// ------------------------------------------------------------------ files

const DOCUMENTS = ["pdf", "csv", "doc", "docx", "xls", "xlsx"];
const NEVER = /^(zip|7z|rar|gz|tgz|tar|bz2|xz|zst|iso|dmg|pkg|deb|rpm|jar|war|apk|msi|exe|dll|com|scr|bin|so|dylib|class|docm|dotm|xlsm|xltm|xlsb|xlam|pptm|potm|ppsm)$/;
const PICTURE = /^(png|jpe?g|gif|webp|bmp|avif|heic|heif|tiff?)$/;

export const extension = (name) => (String(name).match(/\.([A-Za-z0-9]{1,8})$/)?.[1] || "").toLowerCase();

// "picture", "document", "text", or what is wrong with it: {problem}. `head`: its first bytes.
// The server looks again; this saves the person the wait.
export function kindOf(name, type, head) {
  const ext = extension(name);
  const starts = (...bytes) => bytes.every((b, i) => head[i] === b);
  const word = String.fromCharCode(...head.slice(0, 12));
  if (NEVER.test(ext)) return { problem: "program" };
  if (starts(0x89, 0x50, 0x4e, 0x47) || starts(0xff, 0xd8, 0xff) || /^GIF8/.test(word) || /^RIFF....WEBP/s.test(word)) return { kind: "picture" };
  if (/^....ftyp(hei|hev|mif|msf|avif)/s.test(word) || PICTURE.test(ext) || (/^image\//.test(type) && !/svg/.test(type))) return { kind: "picture" };
  if (word.startsWith("%PDF") || ext === "pdf") return word.includes("%PDF") ? { kind: "document" } : { problem: "unreadable" };
  if (starts(0xd0, 0xcf, 0x11, 0xe0)) return ["docx", "xlsx"].includes(ext) ? { problem: "password" } : ["doc", "xls"].includes(ext) ? { kind: "document" } : { problem: "program" };
  if (word.startsWith("PK")) return ["docx", "xlsx"].includes(ext) ? { kind: "document" } : { problem: "program" };
  if (word.startsWith("MZ") || starts(0x7f, 0x45, 0x4c, 0x46) || starts(0xcf, 0xfa, 0xed, 0xfe) || starts(0xca, 0xfe, 0xba, 0xbe) || starts(0x1f, 0x8b)
    || word.startsWith("7z") && head[2] === 0xbc || word.startsWith("Rar!")) return { problem: "program" };
  if (["doc", "docx", "xls", "xlsx"].includes(ext)) return { problem: "unreadable" };
  return { kind: DOCUMENTS.includes(ext) ? "document" : "text" };
}

// The text of a file, or null when it is no text. Windows often writes logs as UTF-16.
export function textOf(bytes) {
  const wide = bytes[0] === 0xff && bytes[1] === 0xfe ? "utf-16le" : bytes[0] === 0xfe && bytes[1] === 0xff ? "utf-16be" : "";
  try {
    const text = new TextDecoder(wide || "utf-8", { fatal: true }).decode(bytes);
    return text.includes("\u0000") ? null : text;
  } catch { return null; }
}

const SECRETS = [
  /\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|token|lösenord|passwort)\b["']?\s*[:=]\s*["']?(?!\s|["'*<$%{]|null\b|none\b|true\b|false\b|x{4,})[^\s"',;]{4,}/i,
  /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,})/,
  /\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@]+:[^\s:/@]{3,}@/i,
];
export const looksSecret = (text) => SECRETS.some((re) => re.test(text));

// What is over the limits of one message, by card: the first files keep their place. `cards`: {kind, size}.
export function overLimits(cards, limits) {
  const count = { picture: 0, document: 0 };
  let total = 0;
  return cards.map(({ kind, size }) => {
    if (kind !== "picture" && size > limits.documentBytes) return "size";
    if (kind === "picture" && count.picture >= limits.pictures) return "pictures";
    if (kind === "document" && count.document >= limits.documents) return "documents";
    if (total + size > limits.totalBytes) return "together";
    if (kind in count) count[kind]++;
    total += size;
    return "";
  });
}
