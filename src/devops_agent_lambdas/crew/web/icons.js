// The pictures of Setup, in the pixel style of the agents. Each is drawn as rows of letters, one
// letter a pixel: k dark, o orange, d dark orange, w white, s sand, y yellow, g green, "." nothing.

import { svg } from "./dom.js";

const COLOURS = { k: "#2a2622", o: "#ec7a47", d: "#b9572c", w: "#ffffff", s: "#cdc2b0", y: "#e0a526", g: "#2f9e4f" };

const PICTURES = {
  cloud: ["............", ".....kkk....", "....kwwwk...", "..kkwwwwwk..", ".kwwwwwwwkk.", "kwwwwwwwwwwk", "kwwwwwwwwwwk", "kwwwwwwwwwsk", ".kkkkkkkkkk.", "............", "..oo.oo.oo..", "............"],
  clouds: ["......kkk...", ".....ksssk..", "...kkssssskk", "..kssssssssk", "..kkkkssssk.", ".kwwwwksssk.", "kwwwwwwkkk..", "kwwwwwwwwk..", "kwwwwwwwsk..", ".kkkkkkkk...", "............", "............"],
  branch: ["............", "..ooo..ooo..", "..owo..owo..", "..ooo..ooo..", "...k....k...", "...k...kk...", "...kkkkk....", "...k........", "..ooo.......", "..owo.......", "..ooo.......", "............"],
  folder: ["............", ".kkkkk......", ".koooook....", ".koooookkkk.", ".kooooooook.", ".kkkkkkkkkk.", ".kowwwwwwok.", ".kooooooook.", ".kooooooook.", ".kooooooook.", ".kkkkkkkkkk.", "............"],
  bubble: ["............", ".kkkkkkkkkk.", "kwwwwwwwwwwk", "kwwwwwwwwwwk", "kwoowoowoowk", "kwoowoowoowk", "kwwwwwwwwwwk", "kwwwwwwwwwwk", ".kkkwwkkkkk.", "...kwk......", "...kk.......", "............"],
  bell: [".....kk.....", "....kook....", "...kooook...", "..kooooook..", "..kooooook..", "..kooooook..", "..kooooook..", ".kooooooook.", "kddddddddddk", "kkkkkkkkkkkk", ".....yy.....", "............"],
  play: ["............", "..kkkkkkkk..", ".kwwwwwwwwk.", "kwwoowwwwwwk", "kwwoooowwwwk", "kwwoooooowwk", "kwwoooooowwk", "kwwoooowwwwk", "kwwoowwwwwwk", ".kwwwwwwwwk.", "..kkkkkkkk..", "............"],
  ticket: ["............", "............", "kkkkkkkkkkkk", "kwwwwkwwwwwk", ".kwwwwwooowk", ".kwwwkwwwwwk", ".kwwwkwooowk", ".kwwwwwwwwwk", "kwwwwkwwwwwk", "kkkkkkkkkkkk", "............", "............"],
  board: ["............", "kkkkkkkkkkkk", "kwwwkwwwkwwk", "kwowkwowkwwk", "kwowkwowkwwk", "kwwwkwwwkwwk", "kwowkwwwkwwk", "kwowkwwwkwwk", "kwwwkwwwkwwk", "kwwwkwwwkwwk", "kkkkkkkkkkkk", "............"],
  plug: ["............", "...kk..kk...", "...ks..sk...", "...kk..kk...", "..kkkkkkkk..", "..kooooook..", "..kooooook..", "...kooook...", "....kook....", ".....kk.....", ".....kk.....", ".....kk....."],
  wrench: ["............", ".......kkk..", "......kss...", "......kssk.k", "......kssskk", ".....koosssk", "....kooo.kk.", "...kooo.....", "..kooo......", ".kooo.......", ".koo........", "..k........."],
  // What a message can go to. No logos of other companies.
  hash: ["............", "...oo...kk..", "...oo...kk..", ".ooooookkkk.", ".ooooookkkk.", "...oo...kk..", "...kk...oo..", ".kkkkoooooo.", ".kkkkoooooo.", "...kk...oo..", "...kk...oo..", "............"],
  people: ["............", "...kk.......", "..kook..kk..", "..kook.kssk.", "...kk..kssk.", "..kkkk..kk..", ".kooook.kkk.", ".kooookksssk", ".kooookksssk", ".kooookksssk", ".kkkkkkkkkkk", "............"],
  letter: ["............", "............", "kkkkkkkkkkkk", "kowwwwwwwwok", "kwowwwwwwowk", "kwwowwwwowwk", "kwwwowwowwwk", "kwwwwoowwwwk", "kwwwwwwwwwwk", "kkkkkkkkkkkk", "............", "............"],
  // Small scenes for "do this" pictures.
  list: ["kkkkkkkkkkkk", "kwwwwwwwwwwk", "kwsswsssswwk", "kwwwwwwwwwwk", "kooooooooook", "kowwowwwwook", "kooooooooook", "kwwwwwwwwwwk", "kwsswssswwwk", "kwwwwwwwwwwk", "kkkkkkkkkkkk", "............"],
  tick: ["............", ".........gg.", "........ggg.", ".......ggg..", "......ggg...", ".gg..ggg....", ".gggggg.....", "..gggg......", "...gg.......", "............", "............", "............"],
  button: ["............", "............", ".kkkkkkkkkk.", "kooooooooook", "kowwwwwwwook", "kooooooooook", ".kkkkkkkkkk.", "......kk....", "......kwk...", "......kwwk..", "......kwwwk.", "......kkkkk."],
  shell: ["............", "kkkkkkkkkkkk", "kkkkkkkkkkkk", "kkokkkkkkkkk", "kkkokkkkkkkk", "kkkkokkkkkkk", "kkkokkkkkkkk", "kkokkwwwwkkk", "kkkkkkkkkkkk", "kkkkkkkkkkkk", "............", "............"],
  paste: ["....oooo....", ".kkkooookkk.", ".kwwwwwwwwk.", ".kwsssssswk.", ".kwwwwwwwwk.", ".kwsssssswk.", ".kwwwwwwwwk.", ".kwssssswwk.", ".kwwwwwwwwk.", ".kwwwwwwwwk.", ".kkkkkkkkkk.", "............"],
  person: ["............", "....kkkk....", "...kooook...", "...kooook...", "...kooook...", "....kkkk....", "..kkkkkkkk..", ".kooooooook.", ".kooooooook.", ".kooooooook.", ".kkkkkkkkkk.", "............"],
};

const drawn = (rows) => rows.flatMap((row, y) => [...row].map((c, x) => (COLOURS[c] ? `<path fill="${COLOURS[c]}" d="M${x} ${y}h1v1h-1z"/>` : ""))).join("");

export const picture = (name, size = 72) => svg(`<svg class="picture" width="${size}" height="${size}" viewBox="0 0 12 12" shape-rendering="crispEdges" aria-hidden="true">${drawn(PICTURES[name])}</svg>`);

// The picture of a way to reach people, by the kind of the channel.
export const KIND = { slack: "hash", teams: "people", email: "letter" };
