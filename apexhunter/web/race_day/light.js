/** The light of the scene. One value, the hour, moves the sun, the sky and the ground from the last light of the evening (0) to a clear day (1). */
import * as THREE from "three";

const RAD = Math.PI / 180;

/** The hours that are painted by hand. Every other hour lies between two of them. Colours are written as they appear on a screen, and the number after one is its power. */
const HOURS = [
  {
    at: 0, sun: -5, zenith: ["#070d20"], middle: ["#14233f"], low: ["#2c3b56"], strip: ["#ff9b42", 1.3], halo: ["#b79c8e", 0.9], away: ["#6f6474", 0.7], cloud: ["#141c2f"],
    sunLight: ["#ff9a5a", 0], skyLight: ["#93a8ca", 0.66], tree: ["#1b211d"], air: ["#141b28"],
  },
  {
    at: 0.5, sun: 11, zenith: ["#31619f"], middle: ["#8fb0cd"], low: ["#efd2ac"], strip: ["#ffc27c", 1.2], halo: ["#ffdcae", 1], away: ["#e8c0ae", 0.9], cloud: ["#ffe2c4"],
    sunLight: ["#ffb473", 2.3], skyLight: ["#a9bfe0", 0.75], tree: ["#3d4630"], air: ["#d9bfa4"],
  },
  {
    at: 1, sun: 50, zenith: ["#2467bd"], middle: ["#69a3de"], low: ["#cbdff0"], strip: ["#e4eef6"], halo: ["#e4eef6"], away: ["#dbe8f3"], cloud: ["#ffffff"],
    sunLight: ["#fff3e0", 1.55], skyLight: ["#b4c9ea", 0.66], tree: ["#3f4f33"], air: ["#b4c6d6"],
  },
];
const TONES = ["zenith", "middle", "low", "strip", "halo", "away", "cloud", "sunLight", "skyLight", "tree", "air"];
const painted = HOURS.map((h) => ({ ...h, ...Object.fromEntries(TONES.map((k) => [k, new THREE.Color(h[k][0]).multiplyScalar(h[k][1] ?? 1)])) }));

/** What all shaders of the scene share. */
export const AIR = {
  uStripped: { value: 1 }, uHour: { value: 0 }, uNight: { value: 1 }, uWest: { value: new THREE.Vector2(1, 0) }, uSun: { value: new THREE.Vector3(0, -0.1, 1) },
  ...Object.fromEntries(TONES.map((k) => ["u" + k[0].toUpperCase() + k.slice(1), { value: new THREE.Color() }])),
};

const clamp = (v) => Math.min(1, Math.max(0, v));
export const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a)); return t * t * (3 - 2 * t); };

let west = 0;
const DAY_TURN = 51 * RAD; // The sun of the day stands to the side of the place where it goes down.

/** Tell the light where the sun goes down, as an angle in the plane of the ground. */
export function setWest(angle) {
  west = angle;
  AIR.uWest.value.set(Math.cos(west), Math.sin(west));
  setLight(AIR.uHour.value);
}

/** Set the light of an hour. */
export function setLight(hour) {
  const h = clamp(hour);
  const i = h < HOURS[1].at ? 0 : 1;
  const [a, b] = [painted[i], painted[i + 1]];
  const f = (h - a.at) / (b.at - a.at);
  for (const k of TONES) AIR["u" + k[0].toUpperCase() + k.slice(1)].value.lerpColors(a[k], b[k], f);
  const up = (a.sun + (b.sun - a.sun) * f) * RAD;
  const at = west + DAY_TURN * smooth(0, 1, h);
  AIR.uSun.value.set(Math.cos(at) * Math.cos(up), Math.sin(up), Math.sin(at) * Math.cos(up));
  AIR.uHour.value = h;
  AIR.uStripped.value = 1 - smooth(0.3, 1, h);
  AIR.uNight.value = 1 - smooth(0, 0.55, h); // How much the lamps and the lines count as light.
}
setLight(0);

/** The functions of the light for the shaders. */
export const AIR_GLSL = `
uniform vec3 uZenith, uMiddle, uLow, uStrip, uHalo, uAway, uCloud, uSun, uSunLight, uSkyLight, uTree, uAir;
uniform vec2 uWest; uniform float uHour, uNight, uStripped;
/** The brightest part of the light is bent, so that it fits into a picture. */
vec3 bent(vec3 c) { return min(c, .55) + .45 * (1.0 - exp(-max(c - .55, 0.0) / .45)); }
vec3 coded(vec3 c) { return mix(1.055 * pow(c, vec3(1.0 / 2.4)) - .055, c * 12.92, step(c, vec3(.0031308))); }
/** From light to the picture. */
vec3 picture(vec3 c) { return coded(bent(max(c, 0.0))); }
float grainOf(vec2 p) { return fract(52.9829189 * fract(dot(p, vec2(.06711056, .00583715)))); }
/** A dark sky has few steps between two colours, so a grain that nobody sees hides them. */
vec3 shaken(vec3 c) { return c + (grainOf(gl_FragCoord.xy) - .5) / 255.0; }
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
/** 1 towards the place where the sun goes down and 0 away from it. */
float towardWest(vec3 d) { return .5 + .5 * dot(d.xz / max(length(d.xz), 1e-4), uWest); }
/** The sky without clouds. soft is how far a rough surface spreads it. */
vec3 skyLight(vec3 d, float soft) {
  float h = max(d.y, 0.0), west = towardWest(d);
  vec3 c = mix(uLow, uMiddle, smoothstep(-soft * .5, .17 + soft, h));
  c = mix(c, uZenith, smoothstep(.06, .78, h));
  // One warm strip lies on the horizon. A pale halo above it leads over to the blue.
  float w3 = west * west * west;
  float heart = .036 + soft * .5, wide = .095 + soft * .6;
  c = mix(c, mix(uAway, uHalo, w3), exp(-h / wide) * mix(.22, .42, w3) * sqrt(.095 / wide) * uStripped);
  return mix(c, mix(uAway, uStrip, w3), exp(-pow(h / heart, 1.4)) * mix(.10, .92, w3) * .036 / heart * uStripped);
}`;
