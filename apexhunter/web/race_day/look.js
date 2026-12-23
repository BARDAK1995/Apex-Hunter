/** The colours of the text and of the charts. They follow the hour of the scene. */
import { inks } from "./ink.js";

/** `a` and `b` are the two runs as words and thin lines, and `paintA` and `paintB` are the same runs as surfaces. `rim` is the dark edge around a dot. */
function colorsAt(hour) {
  const { a: paintA, b: paintB, aText: a, bText: b, ...rest } = inks(hour);
  return { ...rest, a, b, paintA, paintB, halo: rest.ground, rim: hour < 0.5 ? rest.ground : rest.text };
}

export let ink = colorsAt(0);

/** Take the colours of an hour from 0 (evening) to 1 (day). */
export function setLook(hour) {
  ink = colorsAt(hour);
  for (const [name, color] of Object.entries(ink)) document.documentElement.style.setProperty(`--${name}`, color);
  document.documentElement.style.colorScheme = hour < 0.5 ? "dark" : "light";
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
