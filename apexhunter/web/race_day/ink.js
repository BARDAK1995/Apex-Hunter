/** The colours. Gold is the first run and blue is the second one, everywhere on the page and at every hour. */
import * as THREE from "three";
import { daylight, smooth } from "./light.js";

/** The colours of the page in the last light of the evening and in the full sun of the day. */
const EVENING = {
  text: "#f6f5f1", quiet: "#c3c6cb", ground: "#08090b", a: "#ffdb4d", b: "#66a3ff", onA: "#171202", aText: "#ffdb4d", bText: "#7db0ff", cone: "#ff5a24", ember: "#d6b29e",
};
const DAY = {
  text: "#090b0f", quiet: "#363c46", ground: "#fcfcfa", a: "#ffcc00", b: "#1034e0", onA: "#171202", aText: "#604800", bText: "#0d2dc9", cone: "#ee3f08", ember: "#4a515c",
};
const FLIPPED = new Set(["text", "quiet", "ground", "aText", "bText", "ember"]); // Words and their ground change places in one moment, so that they can be read at every hour.

const parts = (hex) => [1, 3, 5].map((k) => parseInt(hex.slice(k, k + 2), 16));
const mixed = (p, q, f) => { const [a, b] = [parts(p), parts(q)]; return "#" + a.map((v, i) => Math.round(Math.sqrt(v * v + (b[i] * b[i] - v * v) * f)).toString(16).padStart(2, "0")).join(""); };

/** True while the words are light and stand on a dark ground. They change early in the afternoon, because the deep blue and the gold of a low sun look best beside dark. */
export const isDark = (hour) => daylight(hour) < 0.7;

/** The colours of the page at an hour, as CSS. text and quiet stand on ground. onA stands on a. aText and bText are the runs as words and thin lines on ground. */
export function inks(hour) {
  const day = daylight(hour);
  return Object.fromEntries(Object.keys(EVENING).map((k) => [k, mixed(EVENING[k], DAY[k], FLIPPED.has(k) ? +!isDark(hour) : smooth(0, 1, day))]));
}

/** The colours for the shaders, as they appear on the screen. */
const light = (hex) => new THREE.Color().setRGB(...parts(hex).map((v) => v / 255));
const PAINT = {
  a: [EVENING.a, DAY.a], b: ["#4f90ff", DAY.b], ember: ["#d9b39f", "#f4f4ef"], white: ["#f4f5f7", "#ffffff"], cone: [EVENING.cone, DAY.cone],
  crowd: ["#a9bcd2", "#eceef1"], lampA: ["#fff0d2", "#fff0d2"], lampB: ["#cfe0ff", "#cfe0ff"], red: ["#ff2a16", "#ff2a16"], edgeA: ["#000000", "#1c1500"], edgeB: ["#000000", "#ffffff"],
};
const pairs = Object.fromEntries(Object.entries(PAINT).map(([k, pair]) => [k, pair.map(light)]));
export const LIGHT = Object.fromEntries(Object.keys(PAINT).map((k) => [k, pairs[k][0].clone()]));

/** Move all colours to an hour. The scene calls it. */
export function setInk(hour) {
  const f = smooth(0, 1, daylight(hour));
  for (const k of Object.keys(LIGHT)) LIGHT[k].lerpColors(pairs[k][0], pairs[k][1], f);
}
