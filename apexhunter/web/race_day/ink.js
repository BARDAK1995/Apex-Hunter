/** The colours. Gold is the first run and blue is the second one, everywhere on the page and at every hour. */
import * as THREE from "three";

/** The colours of the page in the last light of the evening and in the full sun of the day. */
const EVENING = {
  text: "#f6f5f1", quiet: "#c3c6cb", ground: "#08090b", line: "#4a4f59", a: "#ffdb4d", b: "#66a3ff", onA: "#171202", onB: "#04112b", aText: "#ffdb4d", bText: "#7db0ff", cone: "#ff5a24", ember: "#d6b29e", emberAwake: "#fff1e2",
};
const DAY = {
  text: "#090b0f", quiet: "#363c46", ground: "#fcfcfa", line: "#a9aeb6", a: "#ffcc00", b: "#1034e0", onA: "#171202", onB: "#ffffff", aText: "#6e5200", bText: "#0d2dc9", cone: "#ee3f08", ember: "#4a515c", emberAwake: "#090b0f",
};
const FLIPPED = new Set(["text", "quiet", "ground", "line", "onB", "aText", "bText", "ember", "emberAwake"]); // Words and their ground change places in one moment, so that they can be read at every hour.

const parts = (hex) => [1, 3, 5].map((k) => parseInt(hex.slice(k, k + 2), 16));
const ease = (a, b, v) => { const t = Math.min(1, Math.max(0, (v - a) / (b - a))); return t * t * (3 - 2 * t); };
const mixed = (p, q, f) => { const [a, b] = [parts(p), parts(q)]; return "#" + a.map((v, i) => Math.round(Math.sqrt(v * v + (b[i] * b[i] - v * v) * f)).toString(16).padStart(2, "0")).join(""); };

/** The colours of the page at an hour, as CSS. text and quiet stand on ground. onA and onB stand on a and b. aText and bText are the runs as words and thin lines on ground. */
export function inks(hour) {
  return Object.fromEntries(Object.keys(EVENING).map((k) => [k, mixed(EVENING[k], DAY[k], FLIPPED.has(k) ? +(hour >= 0.5) : ease(0, 1, hour))]));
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
  const f = ease(0, 1, hour);
  for (const k of Object.keys(LIGHT)) LIGHT[k].lerpColors(pairs[k][0], pairs[k][1], f);
}
