/** The light of the scene. One value, the hour, moves the sun, the sky and the ground from the clear day (0) over the late sun (0.25), the sunset (0.5) and the dusk (0.75) to the night (1). */
import * as THREE from "three";

const RAD = Math.PI / 180;
const LEAN = 38 * RAD; // How far the path of the sun leans from the zenith.

/**
 * The hours that are painted by hand. Every other hour lies between two of them. Colours are written as they appear on a screen, and the number after one is its power.
 * `day` says how much of the daylight is left, and `lamps` how much the lamps and the lines count as light. `sun` is where the sun stands on its path, in degrees before the place where it goes down.
 * The sky has its calm colours (`zenith`, `middle`, `low`), the glow where the sun goes down (`strip` on the horizon, `halo` above it) and the horizon on the other side (`away`).
 * A cloud is `cloud` where the light of the west meets it, `blush` where it meets a cloud on the other side of the sky, and `shade` where no light comes.
 */
const HOURS = [
  {
    at: 0, day: 1, lamps: 0, sun: 116, disc: ["#fff6e6", 12], clear: 0.5, stars: 0,
    zenith: ["#2467bd"], middle: ["#69a3de"], low: ["#cbdff0"], strip: ["#e4eef6"], halo: ["#e4eef6"], away: ["#dbe8f3"], glow: 0,
    cloud: ["#ffffff"], blush: ["#ffffff"], shade: ["#dfe8f2"],
    sunLight: ["#fff3e0", 1.55], skyLight: ["#b4c9ea", 0.66], tree: ["#3f4f33"], air: ["#b4c6d6"],
  },
  {
    at: 0.25, day: 0.6, lamps: 0.1, sun: 17, disc: ["#ffd894", 12], clear: 0.38, stars: 0,
    zenith: ["#1a4a98"], middle: ["#3f7cc6"], low: ["#93b4d6"], strip: ["#ffcf88", 1.1], halo: ["#f0cf9e", 0.9], away: ["#a4b4d4", 0.9], glow: 0.6,
    cloud: ["#ffdcae", 1.2], blush: ["#f3e2d0"], shade: ["#7f92b8"],
    sunLight: ["#ffcf98", 2.3], skyLight: ["#9db8e8", 0.68], tree: ["#3d4a2c"], air: ["#c2bdbe"],
  },
  {
    at: 0.5, day: 0.25, lamps: 0.6, sun: 6, disc: ["#ffbe68", 15], clear: 0.32, stars: 0,
    zenith: ["#16326e"], middle: ["#466ab4"], low: ["#9492b6"], strip: ["#ffa040", 1.4], halo: ["#f68f69"], away: ["#8d7fa0", 0.9], glow: 1,
    cloud: ["#ff8648", 1.3], blush: ["#d98a98"], shade: ["#4c4872"],
    sunLight: ["#ffc080", 2.7], skyLight: ["#88a8e4", 0.6], tree: ["#2c3022"], air: ["#8d7a86"],
  },
  {
    at: 0.62, day: 0.1, lamps: 0.85, sun: 2.6, disc: ["#ff9a5a", 0], clear: 0.32, stars: 0,
    zenith: ["#14265a"], middle: ["#3c5490"], low: ["#7a7596"], strip: ["#ff8a3c", 1.3], halo: ["#e07870"], away: ["#6f6a90", 0.9], glow: 1,
    cloud: ["#ff5f4e", 1.05], blush: ["#a8688a"], shade: ["#3a3560"],
    sunLight: ["#f49a80", 0.8], skyLight: ["#8f8cc4", 0.62], tree: ["#242820"], air: ["#4f4a62"],
  },
  {
    at: 0.75, day: 0, lamps: 1, sun: 0.5, disc: ["#dfe6ff", 0], clear: 0.34, stars: 0.25,
    zenith: ["#060c24"], middle: ["#13305e"], low: ["#3f5f86"], strip: ["#ff8f3e", 1.2], halo: ["#7d7484", 0.8], away: ["#33425f", 0.7], glow: 1,
    cloud: ["#63303e"], blush: ["#22294a"], shade: ["#0d1328"],
    sunLight: ["#a9c0f0", 0], skyLight: ["#859cd0", 0.52], tree: ["#1b211d"], air: ["#161d30"],
  },
  {
    at: 1, day: 0, lamps: 1, sun: 0.5, disc: ["#e8eeff", 2.6], clear: 0.5, stars: 1,
    zenith: ["#040919"], middle: ["#0b1a3a"], low: ["#1b2f54"], strip: ["#5f87a4", 0.5], halo: ["#2b4c7a", 0.75], away: ["#13203e", 0.8], glow: 1,
    cloud: ["#31466e"], blush: ["#2a3c62"], shade: ["#182442"],
    sunLight: ["#a8c0f4", 0.72], skyLight: ["#7490d4", 0.3], tree: ["#141a1c"], air: ["#0f1a30"],
  },
];
const TONES = ["zenith", "middle", "low", "strip", "halo", "away", "cloud", "blush", "shade", "disc", "sunLight", "skyLight", "tree", "air"];
const NUMBERS = { day: "uDay", lamps: "uNight", glow: "uStripped", clear: "uClear", stars: "uStars" };
const rooted = (c) => c.setRGB(Math.sqrt(c.r), Math.sqrt(c.g), Math.sqrt(c.b)); // Two lights are mixed by their roots, because then a change looks even to the eye.
const painted = HOURS.map((h) => ({ ...h, ...Object.fromEntries(TONES.map((k) => [k, rooted(new THREE.Color(h[k][0]).multiplyScalar(h[k][1] ?? 1))])) }));
const uniformOf = (tone) => "u" + tone[0].toUpperCase() + tone.slice(1);

/** What all shaders of the scene share. */
export const AIR = {
  uWest: { value: new THREE.Vector2(1, 0) }, uSun: { value: new THREE.Vector3(0, 1, 0) }, uFall: { value: new THREE.Vector2() }, uClouds: { value: null }, uTile: { value: null },
  ...Object.fromEntries(Object.values(NUMBERS).map((name) => [name, { value: 0 }])),
  ...Object.fromEntries(TONES.map((k) => [uniformOf(k), { value: new THREE.Color() }])),
};

const clamp = (v) => Math.min(1, Math.max(0, v));
export const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a)); return t * t * (3 - 2 * t); };

let [west, now] = [0, 0];

/** Tell the light where the sun goes down, as an angle in the plane of the ground. */
export function setWest(angle) {
  west = angle;
  AIR.uWest.value.set(Math.cos(west), Math.sin(west));
  setLight(now);
}

/** The painted hour before this one, and how far the time has gone on to the next. */
function between(hour) {
  let i = 0;
  while (i < HOURS.length - 2 && hour > HOURS[i + 1].at) i++;
  return [i, clamp((hour - HOURS[i].at) / (HOURS[i + 1].at - HOURS[i].at))];
}

/** How much of the daylight an hour has, from 1 in the clear day to 0 in the dusk. */
export function daylight(hour) {
  const [i, f] = between(hour);
  return HOURS[i].day + (HOURS[i + 1].day - HOURS[i].day) * f;
}

/** Set the light of an hour. */
export function setLight(hour) {
  now = hour;
  const [i, f] = between(hour), [a, b] = [painted[i], painted[i + 1]];
  const mixed = (key) => a[key] + (b[key] - a[key]) * f;
  for (const k of TONES) { const c = AIR[uniformOf(k)].value.lerpColors(a[k], b[k], f); c.multiply(c); }
  for (const [key, name] of Object.entries(NUMBERS)) AIR[name].value = mixed(key);
  // The sun moves on a circle that leans to one side, so it is highest at 90 degrees and turns to the west while it sinks. At night the light is the one of the moon, which stands still.
  const way = (a.at < 0.75 ? a.sun * (b.sun / a.sun) ** f : 145) * RAD, [on, over] = [Math.cos(way), Math.sin(way)], aside = over * Math.sin(LEAN);
  AIR.uSun.value.set(on * Math.cos(west) + aside * Math.sin(west), over * Math.cos(LEAN), on * Math.sin(west) - aside * Math.cos(west));
  AIR.uFall.value.set(AIR.uSun.value.x, AIR.uSun.value.z).divideScalar(-Math.max(0.08, AIR.uSun.value.y));
}

/** The functions of the light for the shaders. */
export const AIR_GLSL = `
uniform vec3 uZenith, uMiddle, uLow, uStrip, uHalo, uAway, uCloud, uBlush, uShade, uDisc, uSun, uSunLight, uSkyLight, uTree, uAir;
uniform vec2 uWest; uniform float uDay, uNight, uStripped, uClear, uStars; uniform sampler2D uClouds, uTile;
/** The brightest part of the light is bent, so that it fits into a picture. */
vec3 bent(vec3 c) { return min(c, .55) + .45 * (1.0 - exp(-max(c - .55, 0.0) / .45)); }
vec3 coded(vec3 c) { return mix(1.055 * pow(c, vec3(1.0 / 2.4)) - .055, c * 12.92, step(c, vec3(.0031308))); }
/** From light to the picture. */
vec3 picture(vec3 c) { return coded(bent(max(c, 0.0))); }
float grainOf(vec2 p) { return fract(52.9829189 * fract(dot(p, vec2(.06711056, .00583715)))); }
/** A dark sky has few steps between two colours, so a grain that nobody sees hides them. */
vec3 shaken(vec3 c) { return c + (grainOf(gl_FragCoord.xy) - .5) / 255.0; }
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
/** What a low sun gives to the sides of the stones on a flat road. From above more of them are seen, because from low they hide each other. */
float raked(float above) { float low = dot(uSun.xz, uSun.xz); return low * low * low * (.2 + 2.0 * above * above); }
/** How much of the sun a surface with the direction n sends into the eye. fine is low for a rough surface and high for a smooth one. */
float shine(vec3 v, vec3 n, float fine) {
  vec3 m = normalize(v + uSun); float t = 1.0 - max(dot(v, m), 0.0), t2 = t * t;
  return .0085 * (fine + 2.0) * exp2(1.44 * fine * (dot(n, m) - 1.0)) * (.04 + .96 * t2 * t2 * t) / (v.y + .27);
}
/** 1 towards the place where the sun goes down and 0 away from it. */
float towardWest(vec3 d) { return .5 + .5 * dot(d.xz / max(length(d.xz), 1e-4), uWest); }
/** The sky without clouds. soft is how far a rough surface spreads it. */
vec3 skyLight(vec3 d, float soft) {
  float h = max(d.y, 0.0), west = towardWest(d), w2 = west * west;
  vec3 c = mix(uLow, uMiddle, smoothstep(-soft * .5, .22 + soft, h));
  c = mix(c, uZenith, smoothstep(.10, .80, h));
  // One warm strip lies on the horizon. A pale halo above it leads over to the blue.
  c = mix(c, mix(uAway, uHalo, w2), exp(-h / (.10 + .10 * w2 + soft * .6)) * mix(.55, .85, w2) * uStripped);
  float heart = .035 + .055 * w2 + soft * .5;
  return mix(c, mix(uAway, uStrip, w2), exp(-pow(h / heart, 1.4)) * mix(.10, .95, w2) * uStripped);
}
/** The colour of the air in a direction. Against the sun it is full of light. */
vec3 hazeTo(vec3 d) { float g = max(dot(d, uSun), 0.0), g2 = g * g, g4 = g2 * g2; return uAir + uSunLight * (.05 * g2 + .22 * g4 * g4 * g4); }
/** Where a direction lies in the picture of the clouds. The zenith is its middle and the horizon its border, and the west is always on the right. */
vec2 skyPlace(vec3 d) {
  vec2 p = vec2(dot(d.xz, uWest), dot(d.xz, vec2(-uWest.y, uWest.x)));
  return .5 + p * ((.5 - .5 * sqrt(max(d.y, 0.0))) / max(max(abs(p.x), abs(p.y)), 1e-4));
}
/** The clouds in a direction. level says how soft they are. */
vec4 cloudsAt(vec3 d, float level) { return textureLod(uClouds, skyPlace(d), level); }
/** The direction of a place in the picture of the clouds. */
vec3 skyFrom(vec2 place) {
  vec2 t = place * 2.0 - 1.0; float s = 1.0 - max(abs(t.x), abs(t.y)), h = s * s;
  t = normalize(t) * sqrt(1.0 - h * h);
  return vec3(t.x * uWest.x - t.y * uWest.y, h, t.x * uWest.y + t.y * uWest.x);
}
/** How much the clouds hide. They grow from the day to the sunset, and at night most of them are gone. */
float coverOf(vec4 k) { return smoothstep(uClear, uClear + .14, k.r); }
/** Lay the clouds k over the colour c of the sky in a direction. High clouds are redder than low ones, because their light has come through more air. */
vec3 clouded(vec3 c, vec3 d, vec4 k) {
  float west = towardWest(d);
  return mix(c, mix(uShade, mix(uBlush, uCloud, west * west * (1.0 - .6 * max(d.y, 0.0))), k.g), coverOf(k));
}`;
