/** The colours of the text and of the charts. They follow the hour of the scene. */
import { inks, isDark } from "./ink.js";

/** `a` and `b` are the two runs as words and thin lines, and `paintA` and `paintB` are the same runs as surfaces. `rim` is the dark edge around a dot. */
function colorsAt(hour) {
  const { a: paintA, b: paintB, aText: a, bText: b, ...rest } = inks(hour);
  return { ...rest, a, b, paintA, paintB, halo: rest.ground, rim: isDark(hour) ? rest.ground : rest.text };
}

export let ink = colorsAt(0.5);
let scheme = "dark";

/** Take the colours of an hour from 0 (day) to 1 (night). The charts use them at once, and writeLook brings them to the page. `ink` stays the same object while no colour changes, so the drawings that are kept know it. A drawing without paint needs only `ink.text`, because all words change together. */
export function setLook(hour) { const next = colorsAt(hour); if (Object.keys(next).some((name) => next[name] !== ink[name])) ink = next; scheme = isDark(hour) ? "dark" : "light"; }

/** Give a value to the style sheet. A value that the node has already is not written, because after a write the browser finds the style of the node and of everything in it again. */
export function give(node, name, value) { if (node.style.getPropertyValue(name) !== value) node.style.setProperty(name, value); }

/** The colours that glide while the hour changes, with the only parts of the page that use them. The others change once, early in the afternoon, and stand on the whole page. */
const PARTS = { paintA: ".run.a, #newer", paintB: ".run.b", cone: "#brief" };

/** Write the colours to the page. */
export function writeLook() {
  const root = document.documentElement;
  for (const [name, color] of Object.entries(ink)) for (const node of PARTS[name] ? document.querySelectorAll(PARTS[name]) : [root]) give(node, `--${name}`, color);
  give(root, "color-scheme", scheme);
}

/** The colour of lines and grids with a strength from 0 to 1. */
export const tone = (strength) => ink.text + Math.round(strength * 255).toString(16).padStart(2, "0");

/** A number stays on the line of the word before it. */
export const joined = (text) => text.replace(/ (\d)/g, "\xa0$1");

/** Text on a chart, with a halo that keeps it readable over the lines. */
export function print(pen, text, x, y, color) {
  pen.strokeStyle = ink.halo; pen.lineWidth = 4; pen.lineJoin = "round"; pen.strokeText(text, x, y);
  pen.fillStyle = color; pen.fillText(text, x, y);
  return x + pen.measureText(text).width;
}
