/**
 * What the runs leave on the road. The lines of the two chosen runs and of all other runs, the sheet of the gap, the walls of the speed, the marks of a corner, and the points for cars that are far away.
 * In the evening they are light, and in the day they are paint. A line has gaps only where nothing was recorded.
 */
import * as THREE from "three";
import { LIGHT } from "./ink.js";

/** The most runs that one day can show. */
export const MAX_RUNS = 64;

/** Light adds to the picture (its alpha is 0) and paint covers it (its alpha is 1). One way of mixing serves both, so the hour can glide. */
const layered = { transparent: true, depthWrite: false, side: THREE.DoubleSide, blending: THREE.CustomBlending, blendEquation: THREE.AddEquation, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor, blendSrcAlpha: THREE.ZeroFactor, blendDstAlpha: THREE.OneFactor };

/**
 * A ribbon on the road. It is as wide as paint of its width looks from here, but never thinner than some pixels. All widths are halves.
 * apart.x is the way to the line of the other run (to the right is positive) and apart.y tells on which side it lies. Where the two lines would cover each other, each one moves aside.
 * seen tells what is drawn across it. That is how many times wider than the core its middle is, how wide its rim is in pixels, and how strong its halo is at most.
 */
const RIBBON = `
uniform vec2 uPixels; uniform float uScale, uNight;
uniform float uCore, uCorePx, uHalo, uHaloPx, uMostPx;
varying float lateral; varying float unit; varying float corePx; varying float haloPx; varying float near; varying float reach;
vec3 edge; // This edge of the ribbon as the camera sees it.
vec4 ribbon(vec3 at, vec3 along, float side, vec2 apart, float betweenPx, vec3 seen) {
  vec4 e = viewMatrix * vec4(at, 1.0);
  vec3 t = mat3(viewMatrix) * along;
  vec3 right = normalize(cross(normalize(e.xyz), t) + vec3(1e-6, 0.0, 0.0));
  float flat_ = abs(dot(right, normalize(mat3(viewMatrix) * vec3(-along.z, 0.0, along.x) + vec3(0.0, 1e-6, 0.0)))); // How wide the road looks from here, from 0 to 1.
  unit = max(1.0, -e.z) / (projectionMatrix[1][1] * uPixels.y * .5) * uScale; // The size of a pixel of the page at this place.
  corePx = min(max(uCore * flat_ / unit, uCorePx), uMostPx * .16);
  haloPx = min(max(uHalo / unit, uHaloPx), uMostPx);
  near = smoothstep(3.0, 9.0, -e.z); // A line that passes under the camera fades out.
  float aside = apart.y * max(0.0, 2.0 * corePx + betweenPx - abs(apart.x) * flat_ / unit) * .5;
  // Nothing can be seen beyond the reach. By day it ends with the rim of the paint. In the evening it ends where the halo gives less than half of one of the 255 steps of the picture.
  float c = corePx * seen.x, least = .4 / 255.0;
  reach = max(max(c * 1.25 + .15, c + seen.y + .5 / uScale), uNight > 0.0 ? haloPx * (1.0 - pow(least / max(seen.z, least), 1.0 / 2.6)) : 0.0);
  lateral = side * (haloPx + 1.0);
  e.xyz += right * (lateral - aside) * unit;
  edge = e.xyz;
  lateral *= unit;
  return projectionMatrix * e;
}
/** A ribbon that lies on the road. It has the depth of the road in every pixel, so tyres and cones stand on it. */
vec4 lying(vec3 at, vec3 along, float side, vec2 apart, float betweenPx, vec3 seen) {
  vec4 p = ribbon(at, along, side, apart, betweenPx, seen);
  p.z = min(projectionMatrix[2][2] * edge.z - projectionMatrix[3][2] * dot(viewMatrix[1].xyz, edge) / max(cameraPosition.y, .1), p.w * .99999);
  return p;
}`;

const ACROSS = `
uniform float uNight, uScale;
varying float lateral; varying float unit; varying float corePx; varying float haloPx; varying float near; varying float reach;
/** The ribbon across its width, as (light in the middle, halo, paint, the rim around the paint). wide makes the middle wider. A pixel beyond the reach needs no more work. */
vec4 across(float wide, float rimPx) {
  float d = abs(lateral / unit), c = corePx * wide, aa = 1.0 / uScale;
  if (d > reach) discard;
  float paint = clamp((c - d) / aa + .5, 0.0, 1.0), all = clamp((c + rimPx - d) / aa + .5, 0.0, 1.0);
  return vec4(1.0 - smoothstep(c * .6, c * 1.25 + .15, d), pow(max(0.0, 1.0 - d / haloPx), 2.6), paint, all - paint) * near;
}
/** Dots for a place where nothing was recorded. */
float dotted(float s, float dash) { float f = max(fwidth(s / dash), .001); return clamp((.27 - abs(fract(s / dash) - .5)) / f + .5, 0.0, 1.0); }`;

/** The direction of a line at every point, as two numbers. */
function tangents(x, z, out = new Float32Array(x.length * 2)) {
  const n = x.length;
  for (let i = 0; i < n; i++) {
    const a = Math.max(0, i - 1), b = Math.min(n - 1, i + 1), dx = x[b] - x[a], dz = z[b] - z[a], d = Math.sqrt(dx * dx + dz * dz) || 1;
    out[i * 2] = dx / d;
    out[i * 2 + 1] = dz / d;
  }
  return out;
}

/** The triangles of some strips in the order in which they are drawn. A strip is [its first corner, its number of points], and each point has two corners. */
function stripIndex(...strips) {
  const corners = Math.max(...strips.map(([first, n]) => first + n * 2));
  const list = new (corners > 65535 ? Uint32Array : Uint16Array)(strips.reduce((sum, [, n]) => sum + (n - 1) * 6, 0));
  let at = 0;
  for (const [first, n] of strips) {
    for (let i = 0, k = first; i < n - 1; i++, k += 2, at += 6) {
      list[at] = k; list[at + 1] = k + 1; list[at + 2] = k + 2;
      list[at + 3] = k + 1; list[at + 4] = k + 3; list[at + 5] = k + 2;
    }
  }
  return new THREE.BufferAttribute(list, 1);
}

/** Geometry with room for a number of points. */
function roomFor(count, attributes, index, usage = THREE.DynamicDrawUsage) {
  const g = new THREE.BufferGeometry();
  for (const [name, size] of attributes) g.setAttribute(name, new THREE.BufferAttribute(new Float32Array(count * size), size).setUsage(usage));
  if (index) g.setIndex(index);
  return g;
}
/** The mean over some points on both sides. Used twice, it turns a sudden change into a soft one. */
function calm(list, reach) {
  const n = list.length, out = new Float32Array(n);
  let sum = 0;
  for (let i = -reach; i <= reach; i++) sum += list[Math.min(n - 1, Math.max(0, i))];
  for (let i = 0; i < n; i++) { out[i] = sum / (2 * reach + 1); sum += list[Math.min(n - 1, i + reach + 1)] - list[Math.max(0, i - reach)]; }
  return out;
}

/** The side to which a leaning sheet falls at every point, and how it turns on each metre, as four numbers. It turns more slowly than the car, so the upper edge has no knots in a tight bend. */
function sidesOf(way) {
  const n = way.length / 2, out = new Float32Array(n * 4);
  let x = new Float32Array(n), z = new Float32Array(n);
  for (let i = 0; i < n; i++) { x[i] = way[i * 2 + 1]; z[i] = -way[i * 2]; }
  x = calm(calm(x, 16), 16);
  z = calm(calm(z, 16), 16);
  for (let i = 0; i < n; i++) { const l = Math.sqrt(x[i] * x[i] + z[i] * z[i]) || 1; x[i] /= l; z[i] /= l; }
  for (let i = 0, k = 0; i < n; i++, k += 4) {
    const a = Math.max(0, i - 1), b = Math.min(n - 1, i + 1);
    out[k] = x[i]; out[k + 1] = z[i]; out[k + 2] = (x[b] - x[a]) / 2; out[k + 3] = (z[b] - z[a]) / 2;
  }
  return out;
}
const changed = (g) => { for (const attribute of Object.values(g.attributes)) attribute.needsUpdate = true; };
const between = (list, i, f) => list[i] + (list[i + 1] - list[i]) * f;
const drawing = (geometry, material, order) => Object.assign(new THREE.Mesh(geometry, material), { frustumCulled: false, renderOrder: order });

const FINER = 4; // The drawn steps from one recorded point to the next, so that a bend is round also where the eye meets the road flat.
const PIECE = 200, EARLY = 40; // The drawn steps of a piece, which is about 50 m long. The first line begins each piece earlier, so the second line never covers its end.
/** Room for one line of `n` points or for two. Two lines are drawn piece by piece in turn, so a later part of the course lies with both colours over an earlier part. In each piece the first line lies over the second one. */
function lineRoom(n, lines) {
  const last = (n - 1) * FINER, steps = last + 1, strips = [];
  for (let from = 0; from < last; from += PIECE) {
    for (let line = lines - 1; line >= 0; line--) {
      const early = line ? 0 : EARLY, first = from && from - early, end = from + PIECE < last ? from + PIECE - early : last;
      strips.push([(line * steps + first) * 2, end - first + 1]);
    }
  }
  const g = roomFor(steps * 2 * lines, [["position", 3], ["along", 2], ["side", 1], ["fact", 4], ["apart", 2], ["run", 1]], stripIndex(...strips));
  g.attributes.side.array.forEach((_, i, all) => { all[i] = i % 2 ? 1 : -1; });
  g.attributes.run.array.fill(1, steps * 2);
  return g;
}

const OWN = ["uColor", "uEdge", "uNow", "uPulseStart"]; // What each of two lines in one drawing keeps for itself.

/** The line of one chosen run. It can turn into the line of another run. */
export class Trail {
  /** `color` is LIGHT.a or LIGHT.b of ink.js. */
  constructor(view, color) {
    this.color = color;
    this.holds = {}; // The line that is drawn now, as { shape, a, b, share }.
    this.uniforms = {
      ...view,
      uCore: { value: 0.11 }, uCorePx: { value: 1.7 }, uHalo: { value: 1.3 }, uHaloPx: { value: 11 }, uMostPx: { value: 30 },
      uColor: { value: color }, uEdge: { value: color === LIGHT.a ? LIGHT.edgeA : LIGHT.edgeB }, uNow: { value: 0 }, uFrom: { value: -10 }, uTo: { value: 1e4 }, uAhead: { value: 0.5 }, uOutside: { value: 0.16 },
      uPulse: { value: 0 }, uPulseStart: { value: 0 }, uDash: { value: 1 }, uPower: { value: 1 },
    };
    for (const key of OWN) this.uniforms[key + "B"] = this.uniforms[key];
    this.mesh = drawing(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: this.uniforms, ...layered,
      vertexShader: `
        attribute vec2 along; attribute float side; attribute vec4 fact; attribute vec2 apart; attribute float run;
        varying vec4 f; varying vec2 other; varying vec2 road; varying float pace; varying float second; uniform float uPulse; ${RIBBON}
        void main() {
          vec3 e = (viewMatrix * vec4(position, 1.0)).xyz, t = mat3(viewMatrix) * vec3(along.x, 0.0, along.y);
          float metre = length(t.xy * -e.z + e.xy * t.z) / max(e.z * e.z, 1.0) * projectionMatrix[1][1] * uPixels.y * .5 / uScale; // The pixels of a metre along the line.
          pace = 10.0 / (max(fact.z, 1.0) * max(metre, 1e-3)); // The tenths of a second that pass on a pixel.
          f = fact; other = apart; second = run; road = position.xz + vec2(-along.y, along.x) * side * .2;
          gl_Position = lying(position, vec3(along.x, 0.0, along.y), side, apart, 1.8, vec3(uPulse > 0.0 ? vec2(1.75, 1.7) : vec2(1.0, 1.1), .22)); // The pearls are wider than the line.
        }`,
      fragmentShader: `
        varying vec4 f; varying vec2 other; varying vec2 road; varying float pace; varying float second; ${ACROSS}
        uniform sampler2D uTile; uniform vec3 uColor, uEdge, uColorB, uEdgeB; uniform float uNow, uNowB, uFrom, uTo, uAhead, uOutside, uPulse, uPulseStart, uPulseStartB, uDash, uPower;
        void main() {
          vec4 g = across(1.0, 1.1);
          bool two = second > .5; vec3 color = two ? uColorB : uColor, rim = two ? uEdgeB : uEdge;
          float time = f.x, s = f.y, since = (two ? uNowB : uNow) - time;
          float expose = clamp(sqrt(17.0 / f.z), .72, 1.5); // A slow car leaves more light on each metre, as in a real long exposure.
          float driven = smoothstep(-.12, .12, since); // The line changes softly under the car, so its light on the road has no edge there.
          float shown = mix(sqrt(uAhead), 1.0, driven);
          float hot = driven * exp(-max(since, 0.0) * 1.5);
          float inside = smoothstep(uFrom - 1.5, uFrom, s) * (1.0 - smoothstep(uTo, uTo + 1.5, s));
          // A pearl for every tenth of a second. The line goes on between the pearls, and they leave before they touch each other.
          float beat = (time - (two ? uPulseStartB : uPulseStart)) * 10.0;
          float close = smoothstep(26.0, 6.0, abs(other.x) / unit) * abs(other.y);
          float way = length(vec2(abs(fract(beat + .5) - .5) / pace, lateral / unit)), size = corePx * mix(1.75, 1.3, close) + .6;
          vec2 pearl = clamp((vec2(size, size + 1.1) - way) * uScale + .5, 0.0, 1.0) * uPulse * inside * (1.0 - smoothstep(.065, .115, pace));
          float bead = pearl.x;
          g.w = max(g.z + g.w, pearl.y * near); g.z = max(g.z, bead * near); g.w -= g.z; g.x = max(g.x, bead * near);
          // Beside the other line the halo leaves, and the seam between the two lines is darker, so that both colours stay clean.
          float inner = close * smoothstep(-corePx, corePx, lateral / unit * sign(other.y));
          float seam = inner * (1.0 - smoothstep(corePx + 1.0, corePx + 2.2, abs(lateral / unit))) * near;
          g.y *= 1.0 - .9 * inner;
          float whole = f.w > .5 ? dotted(s, uDash) : 1.0; // Nothing was recorded in a hole.
          float there = mix(uOutside, 1.0, inside) * whole, power = shown * there;
          vec3 heart = mix(color, vec3(1.0), .06 + .42 * hot + .50 * bead);
          vec3 c = heart * g.x * (.94 + .4 * hot + .3 * bead) * power * mix(1.0, expose, .5) + color * (g.y * .12 + g.y * g.y * g.y * (.22 + .55 * hot)) * power * expose;
          c /= max(1.0, max(c.r, max(c.g, c.b))); // The brightest light keeps its colour.
          vec4 light = vec4(c, min(.96, max(g.x * .94, seam * .6) * there + g.y * power * .22)); // The line hides what lies under it, also where it is weak.
          vec4 paint = vec4(0.0);
          if (uNight < 1.0) { // The evening has no paint.
            paint = vec4(color * g.z + rim * g.w, g.z + g.w) * there * mix(min(1.0, .3 + uAhead * .75), 1.0, driven);
            paint.rgb *= mix(1.0, .66 + .62 * texture2D(uTile, road / 2.3).r, smoothstep(.05, .012, unit)); // The stones of the road show through the paint.
          }
          gl_FragColor = mix(paint, light, uNight) * uPower;
        }`,
    }), 5);
  }

  /** Room for lines of `n` points. */
  #reserve(n) {
    if (this.n === n) return;
    this.n = n;
    this.into(lineRoom(n, 1), 0);
    for (const key of ["x", "z", "t", "mps", "hole"]) this[key] = new Float32Array(n);
    this.way = new Float32Array(n * 2);
  }

  /** Keep the line in a drawing, from the corner `first` on. */
  into(shape, first) {
    this.shape?.dispose();
    this.shape = this.mesh.geometry = shape;
    this.first = first;
  }

  /** Whether it is the line of one run, and not on its way from one to another. */
  get still() { return this.holds.a === this.holds.b; }

  /** Draw the line between two runs. A `share` of 0 is the first one and 1 is the second one. */
  set(a, b, share) {
    const { n } = a, { holds } = this;
    this.#reserve(n);
    const { shape, x, z, t, mps, hole, way } = this;
    if (holds.shape === shape && holds.a === a && holds.b === b && holds.share === share) return; // The other run changes, and this one stays.
    this.holds = { shape, a, b, share };
    const { gap } = share < 0.5 ? a : b;
    for (let i = 0; i < n; i++) {
      x[i] = a.x[i] + (b.x[i] - a.x[i]) * share;
      z[i] = a.z[i] + (b.z[i] - a.z[i]) * share;
      t[i] = a.t[i] + (b.t[i] - a.t[i]) * share;
      mps[i] = a.mps[i] + (b.mps[i] - a.mps[i]) * share;
      hole[i] = gap[i];
    }
    tangents(x, z, way);
    const { position: { array: at }, along: { array: ways }, fact: { array: facts } } = shape.attributes;
    for (let i = 0, k = this.first; i < n - 1; i++) {
      const p = i * 2, q = p + 2, dx = x[i + 1] - x[i], dz = z[i + 1] - z[i], d = Math.sqrt(dx * dx + dz * dz);
      for (let step = 0, steps = i < n - 2 ? FINER : FINER + 1; step < steps; step++, k += 2) {
        // A smooth curve that passes every recorded point in the direction of the line there.
        const f = step / FINER, g = 1 - f, on = f * f * (3 - 2 * f), out = f * g * g * d, into = -f * f * g * d;
        const turn = 6 * f * g, first = g * (1 - 3 * f) * d, last = f * (3 * f - 2) * d;
        const wx = turn * dx + first * way[p] + last * way[q], wz = turn * dz + first * way[p + 1] + last * way[q + 1], l = Math.sqrt(wx * wx + wz * wz) || 1;
        at[k * 3] = at[k * 3 + 3] = x[i] + dx * on + out * way[p] + into * way[q];
        at[k * 3 + 2] = at[k * 3 + 5] = z[i] + dz * on + out * way[p + 1] + into * way[q + 1];
        ways[k * 2] = ways[k * 2 + 2] = wx / l;
        ways[k * 2 + 1] = ways[k * 2 + 3] = wz / l;
        facts[k * 4] = facts[k * 4 + 4] = between(t, i, f);
        facts[k * 4 + 1] = facts[k * 4 + 5] = between(a.s, i, f);
        facts[k * 4 + 2] = facts[k * 4 + 6] = between(mps, i, f);
        facts[k * 4 + 3] = facts[k * 4 + 7] = between(hole, i, f);
      }
    }
    for (const name of ["position", "fact", "along"]) {
      const attribute = shape.attributes[name], { itemSize } = attribute;
      attribute.addUpdateRange(this.first * itemSize, ((n - 1) * FINER + 1) * 2 * itemSize); // The other line of the drawing may have stayed.
      attribute.needsUpdate = true;
    }
  }

  /** Tell the line where the other line lies, as metres to the right and the side from -1 to 1 at every recorded point. */
  beside(away, side) {
    const { n } = this, { apart } = this.shape.attributes, { array } = apart;
    for (let i = 0, k = this.first * 2; i < n - 1; i++) {
      for (let step = 0, steps = i < n - 2 ? FINER : FINER + 1; step < steps; step++, k += 4) {
        array[k] = array[k + 2] = between(away, i, step / FINER);
        array[k + 1] = array[k + 3] = between(side, i, step / FINER);
      }
    }
    apart.needsUpdate = true;
  }
}

const SURE = 0.25; // Metres that a line must lie on the other side before the two lines change places.
const SOFT = 7; // Metres that this change takes.

/** Put two trails into one drawing. The first one shows it, with the colours and the times of both. */
function join(a, b) {
  const shape = lineRoom(a.n, 2), half = shape.attributes.position.count / 2;
  for (const name of ["position", "along", "fact"]) {
    const { array, itemSize } = shape.attributes[name];
    [a, b].forEach((trail, i) => array.set(trail.shape.attributes[name].array, i * half * itemSize));
  }
  for (const key of OWN) a.uniforms[key + "B"] = b.uniforms[key];
  a.into(shape, 0);
  b.into(shape, half);
}

/** Give two trails their own drawings again, for one run that drives alone. The first one shows it. Call it before set(). */
export function part(a, b) {
  if (a.shape && a.shape === b.shape) for (const trail of [a, b]) trail.into(lineRoom(trail.n, 1), 0);
}

/**
 * Make one drawing of two trails, and tell each one where the other one is. They lie beside each other where both runs drove the same line. Where the course passes a place twice, the later part lies with both colours over the earlier one.
 * Call it after set() of both. The uniforms that the lines have in common are then those of the first trail.
 */
export function pair(a, b) {
  if (a.shape !== b.shape) join(a, b);
  const n = a.n;
  const way = new Float32Array(n), side = new Float32Array(n);
  let now = 0;
  for (let i = 0; i < n; i++) {
    way[i] = (b.x[i] - a.x[i]) * -a.way[i * 2 + 1] + (b.z[i] - a.z[i]) * a.way[i * 2];
    if (now === 0 || way[i] * now < -SURE) now = Math.sign(way[i]) || 1;
    side[i] = now;
  }
  const soft = calm(calm(side, SOFT), SOFT); // The side changes softly, so the lines cross as two roads do.
  a.beside(way, soft);
  b.beside(way.map((v) => -v), soft.map((v) => -v));
}

/** The lines of all runs of the day as one drawing. Each run has its own strength in `wake`, from 0 for hidden over 0.2 for quiet and 0.5 for clearly visible to 1 for the chosen one. */
export class Embers {
  constructor(view, color) {
    this.wake = Array.from({ length: MAX_RUNS }, () => 0);
    this.uniforms = {
      ...view, uCore: { value: 0.035 }, uCorePx: { value: 0.62 }, uHalo: { value: 0.3 }, uHaloPx: { value: 3 }, uMostPx: { value: 14 },
      uColor: { value: color }, uWake: { value: this.wake }, uFrom: { value: -10 }, uTo: { value: 1e4 }, uDash: { value: 1 }, uNow: { value: 0 }, uHot: { value: 0 },
    };
    this.mesh = drawing(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: this.uniforms, ...layered,
      vertexShader: `
        attribute vec2 along; attribute float side; attribute vec4 fact; varying float s; varying float h; varying float a; varying float time; varying float wide;
        uniform float uWake[${MAX_RUNS}], uHot; ${RIBBON}
        void main() {
          a = uWake[int(fact.y + .5)]; s = fact.x; h = fact.z; time = fact.w;
          wide = 1.0 + smoothstep(.3, .5, a) * .30 + smoothstep(.6, 1.0, a) * .9;
          gl_Position = lying(position, vec3(along.x, 0.0, along.y), side, vec2(0.0), 0.0, vec3(wide, a > .6 ? .8 : 0.0, .22 * (1.0 + a * 2.0) * (a * 1.25 + uHot * .7)));
          if (a < .004) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        }`,
      fragmentShader: `
        varying float s; varying float h; varying float a; varying float time; varying float wide; uniform vec3 uColor; uniform float uFrom, uTo, uDash, uNow, uHot; ${ACROSS}
        void main() {
          vec4 g = across(wide, .8);
          float inside = smoothstep(uFrom - 1.5, uFrom, s) * (1.0 - smoothstep(uTo, uTo + 1.5, s));
          float since = uNow - time, whole = h > .5 ? dotted(s, uDash) : 1.0;
          float hot = since > 0.0 ? exp(-since * 1.3) * uHot : 0.0;
          float ahead = mix(1.0, since > 0.0 ? 1.0 : .65, uHot);
          float calm = mix(.5, 1.0, smoothstep(.2, .5, a)); // Quiet lines stay quiet, also where many of them lie on one place.
          float p = (a * 1.25 / calm * ahead + hot * .7) * mix(.25, 1.0, inside) * whole;
          vec3 c = mix(uColor, vec3(1.0, .96, .9), smoothstep(.3, 1.0, a) * .7);
          vec4 light = vec4(c * calm * (g.x + g.y * .22 * (1.0 + a * 2.0)) * p, min(1.0, g.x * p) * .92); // Many lines on one place do not add up to white.
          float cover = min(1.0, a * 1.45 * ahead + hot * .4) * mix(.25, 1.0, inside) * whole;
          vec4 paint = vec4(uColor * g.z + vec3(.04, .05, .06) * g.w * smoothstep(.6, 1.0, a), g.z + g.w * smoothstep(.6, 1.0, a)) * cover;
          gl_FragColor = mix(paint, light, uNight);
        }`,
    }), 4);
  }

  setRuns(tracks) {
    let count = 0;
    const strips = tracks.map(({ line }) => { const strip = [count, line.n]; count += line.n * 2; return strip; });
    const g = roomFor(count, [["position", 3], ["along", 2], ["side", 1], ["fact", 4]], stripIndex(...strips), THREE.StaticDrawUsage);
    const { position, along, side, fact } = g.attributes;
    tracks.forEach(({ line }, run) => {
      const way = tangents(line.x, line.z);
      for (let i = 0, k = strips[run][0]; i < line.n; i++) {
        for (const edge of [-1, 1]) {
          position.setXYZ(k, line.x[i], 0, line.z[i]);
          along.setXY(k, way[i * 2], way[i * 2 + 1]);
          side.setX(k, edge);
          fact.setXYZW(k++, line.s[i], run, line.gap[i], line.t[i]);
        }
      }
    });
    this.mesh.geometry.dispose();
    this.mesh.geometry = g;
    this.wake.fill(0);
  }
}

/** What the standing sheets have in common. It is the part of the course that is shown, and what was driven already. */
const STANDING = `
uniform float uNow, uFrom, uTo, uAhead, uPower, uFocusFrom, uFocusTo, uFocus; varying float deep;
float metres; // How many metres of the course lie on a pixel. strength() sets it for post().
float strength(float time, float s) {
  metres = max(fwidth(s), 1e-4);
  float inside = clamp((s - uFrom) / metres + 1.0, 0.0, 1.0) * clamp((uTo - s) / metres + 1.0, 0.0, 1.0);
  float focus = smoothstep(uFocusFrom - 3.0, uFocusFrom, s) * (1.0 - smoothstep(uFocusTo, uFocusTo + 3.0, s));
  // Between the camera and a car that it follows, a sheet would be seen from its edge and hide the car.
  float power = (uNow > time ? 1.0 : uAhead) * inside * uPower * mix(1.0, mix(.45, 1.25, focus), uFocus) * smoothstep(15.0, 24.0, deep);
  if (power == 0.0) discard; // The sheets follow the whole course, and most of it is not shown.
  return power;
}
/** The upright line where the shown part begins and where it ends. It ties the upper edge to the road. */
float post(float s) { return clamp(1.6 - min(abs(s - uFrom), abs(s - uTo)) / metres, 0.0, 1.0); }`;

/** How steeply the values of a list rise at a point, for each metre along the course. */
function slope(list, stations, i) {
  const a = Math.max(0, i - 1), b = Math.min(list.length - 1, i + 1);
  return (list[b] - list[a]) / Math.max(0.1, stations[b] - stations[a]);
}
/** Put the corner k of a standing sheet over the point i of a line. */
function stand({ attributes: { position: { array: at }, lean: { array: lean }, fact: { array: fact } } }, k, { x, z }, sides, i, time, s, value, edge) {
  const p = k * 3, q = k * 4, r = i * 4;
  at[p] = x[i]; at[p + 2] = z[i];
  lean[q] = sides[r]; lean[q + 1] = sides[r + 1]; lean[q + 2] = sides[r + 2]; lean[q + 3] = sides[r + 3];
  fact[q] = time; fact[q + 1] = s; fact[q + 2] = value; fact[q + 3] = edge;
}

/**
 * The standing sheet along the course. It has two forms.
 * "gap" stands on the line of the first run. Its height is the gap, and its colour belongs to the run that is ahead.
 * "speed" stands on the lines of both runs. The height of each wall is the speed there, and the band between the two upper edges has the colour of the faster run.
 */
export class Sheet {
  constructor(view, colorA, colorB) {
    this.uniforms = {
      ...view, uColorA: { value: colorA }, uColorB: { value: colorB }, uRise: { value: 0 }, uZero: { value: 0 }, uNow: { value: 0 },
      uFrom: { value: -10 }, uTo: { value: 1e4 }, uAhead: { value: 0.5 }, uPower: { value: 1 }, uFocusFrom: { value: 0 }, uFocusTo: { value: 0 }, uFocus: { value: 0 }, uLean: { value: 0 },
      uTall: { value: 0.3 }, // Metres of height for each metre per second.
      uGrade: { value: 8.9408 }, // The speed between two fine lines on a wall. It is 20 mph or 30 km/h.
      uGap: { value: 1 }, uSpeed: { value: 0 },
    };
    this.kind = "gap";
    this.goal = { gap: 1, speed: 0 };
    this.rate = 0;
    this.old = { gap: false, speed: false }; // Whether a form still has to follow the lines. It does that before it can be seen.
    const thin = { uCore: { value: 0.03 }, uCorePx: { value: 1.05 }, uHalo: { value: 0.16 }, uHaloPx: { value: 4 }, uMostPx: { value: 18 } };
    const make = (order, vertexShader, fragmentShader, extra = {}) => drawing(new THREE.BufferGeometry(), new THREE.ShaderMaterial({ uniforms: { ...this.uniforms, ...extra }, ...layered, vertexShader, fragmentShader }), order);
    // On a tall screen the sheet leans to the outer side of the course, because a standing one would be seen from its edge.
    const GROW = `attribute vec4 lean; uniform float uLean;
      vec3 grow() { return vec3(lean.x * uLean, 1.0 - abs(uLean), lean.y * uLean); }
      /** The direction of an edge that stands tall metres high and rises by climb on each metre. */
      vec3 edgeWay(vec2 along, float tall, float climb) { return normalize(vec3(along.x, 0.0, along.y) + grow() * climb + vec3(lean.z, 0.0, lean.w) * uLean * tall); }`;

    const gapVertex = (edge) => `
      attribute vec4 fact; attribute vec2 along; attribute float climb; varying vec4 f; varying float up; varying float lead; varying float tall;
      uniform float uRise, uZero, uGap; varying float deep; varying float pixels; ${GROW} ${RIBBON}
      void main() {
        deep = -(viewMatrix * vec4(position, 1.0)).z;
        pixels = projectionMatrix[1][1] * uPixels.y * .5 / (max(1.0, deep) * uScale);
        f = fact; up = fact.w;
        float gap = fact.z - uZero; lead = gap; tall = abs(gap) * uRise * uGap;
        gl_Position = ${edge ? "ribbon(position + grow() * tall, edgeWay(along, tall, sign(gap) * climb * uRise * uGap), fact.w * 2.0 - 1.0, vec2(0.0), 0.0, vec3(1.0, .7, .5))"
    : "projectionMatrix * viewMatrix * vec4(position + grow() * up * tall, 1.0)"};
      }`;
    const leader = "vec3 c = mix(uColorA, uColorB, smoothstep(-.002, .002, lead)); float p = strength(f.x, f.y) * smoothstep(4.0, 11.0, tall * pixels) * uGap;"; // Where the sheet is lower than the line is wide, only the line shows.
    this.sheet = make(7, gapVertex(false), `
      varying vec4 f; varying float up; varying float lead; varying float tall; varying float pixels; uniform vec3 uColorA, uColorB; uniform float uGap, uNight; ${STANDING}
      void main() {
        ${leader}
        float rays = .82 + .18 * sin(f.y * 1.7) * sin(f.y * .53 + 1.0), body = .10 + .34 * up * up + .10 * pow(1.0 - up, 3.0);
        vec4 light = vec4(c * rays * body, body * .35), paint = vec4(c, 1.0) * (.26 + .30 * up * up);
        gl_FragColor = mix(mix(paint, light, uNight), vec4(c, .9), post(f.y)) * p;
      }`);
    this.edge = make(7.5, gapVertex(true), `
      varying vec4 f; varying float up; varying float lead; varying float tall; varying float pixels; uniform vec3 uColorA, uColorB; uniform float uGap; ${ACROSS} ${STANDING}
      void main() {
        ${leader}
        vec4 g = across(1.0, .7);
        vec4 light = vec4(mix(c, vec3(1.0), .25) * (g.x * .95 + g.y * .4), g.x * .8) * p, paint = vec4(c * g.z + c * .45 * g.w, g.z + g.w) * p;
        gl_FragColor = mix(paint, light, uNight);
      }`, thin);

    // The walls of both runs are one drawing, their upper edges a second one, and the band between them a third one.
    const speedVertex = (edge) => `
      attribute vec4 fact; attribute vec2 along; attribute vec3 climb; varying vec4 f; varying float up; varying float run; varying float h;
      uniform float uTall, uSpeed; varying float deep; ${GROW} ${RIBBON}
      void main() {
        deep = -(viewMatrix * vec4(position, 1.0)).z;
        f = fact; up = fact.w; run = climb.y; h = climb.z;
        float tall = fact.z * uTall * uSpeed;
        gl_Position = ${edge ? "ribbon(position + grow() * tall, edgeWay(along, tall, climb.x * uTall * uSpeed), fact.w * 2.0 - 1.0, vec2(0.0), 0.0, vec3(1.0, .8, .45))"
    : "projectionMatrix * viewMatrix * vec4(position + grow() * up * tall, 1.0)"};
      }`;
    this.walls = make(7.1, speedVertex(false), `
      varying vec4 f; varying float up; varying float run; varying float h; uniform vec3 uColorA, uColorB; uniform float uSpeed, uGrade, uNight; ${STANDING}
      void main() {
        float v = up * f.z / uGrade, w = max(fwidth(v), 1e-4);
        vec3 c = run < .5 ? uColorA : uColorB; float p = strength(f.x, f.y) * uSpeed;
        float grade = clamp(.9 - abs(v - floor(v + .5)) / w, 0.0, 1.0) * step(.5, v) * (1.0 - smoothstep(.10, .30, w));
        float body = (.05 + .17 * up * up) * mix(1.0, .55, run) * (h > .5 ? .3 : 1.0);
        vec4 light = vec4(c * body * 1.5 + vec3(.55) * grade * .5, body * .4), paint = vec4(c * body * 1.6, body * 1.6) * (1.0 - grade * .8) + vec4(1.0) * grade * .8;
        gl_FragColor = mix(mix(paint, light, uNight), vec4(c, .9), post(f.y)) * p;
      }`);
    this.tops = make(7.4, speedVertex(true), `
      varying vec4 f; varying float up; varying float run; varying float h; uniform vec3 uColorA, uColorB, uEdgeA, uEdgeB; uniform float uSpeed, uDash; ${ACROSS} ${STANDING}
      void main() {
        vec3 c = run < .5 ? uColorA : uColorB; float p = strength(f.x, f.y) * uSpeed * (h > .5 ? dotted(f.y, uDash) : 1.0);
        vec4 g = across(1.0, .8);
        vec4 light = vec4(mix(c, vec3(1.0), .2) * g.x + c * g.y * .35, g.x * .85) * p, paint = vec4(c * g.z + (run < .5 ? uEdgeA : uEdgeB) * g.w, g.z + g.w) * p;
        gl_FragColor = mix(paint, light, uNight);
      }`, { ...thin, uDash: (this.uniforms.uDash = { value: 1 }), uEdgeA: { value: LIGHT.edgeA }, uEdgeB: { value: LIGHT.edgeB } });
    this.band = make(7.2, `
      attribute vec4 fact; attribute vec2 more; varying vec4 f; varying vec2 d; varying float deep; uniform float uTall, uSpeed; ${GROW}
      void main() { deep = -(viewMatrix * vec4(position, 1.0)).z; f = fact; d = more; gl_Position = projectionMatrix * viewMatrix * vec4(position + grow() * fact.z * uTall * uSpeed, 1.0); }`, `
      varying vec4 f; varying vec2 d; uniform vec3 uColorA, uColorB; uniform float uSpeed, uNight; ${STANDING}
      void main() {
        vec3 c = d.x > 0.0 ? uColorA : uColorB;
        float more = abs(d.x), p = strength(f.x, f.y) * uSpeed * smoothstep(.10, .60, more) * mix(.28, 1.0, min(1.0, more / 4.0)) * (d.y > .5 ? .3 : 1.0); // The stronger the colour, the faster this run was.
        gl_FragColor = mix(vec4(c, 1.0) * .66, vec4(c * .56, .46), uNight) * p;
      }`);
    this.group = new THREE.Group();
    this.group.add(this.sheet, this.edge, this.walls, this.band, this.tops);
    this.#shown();
  }

  #shown() {
    const [g, s] = [this.uniforms.uGap.value, this.uniforms.uSpeed.value];
    this.sheet.visible = this.edge.visible = g > 0.002;
    this.walls.visible = this.band.visible = this.tops.visible = s > 0.002;
    this.#fill();
  }

  /** Change the form of the sheet to "gap" or "speed" within a time. The old form sinks into the road while the new one rises. */
  setSheet(kind, ms = 600) {
    this.kind = kind;
    this.goal = { gap: kind === "gap" ? 1 : 0, speed: kind === "speed" ? 1 : 0 };
    this.rate = ms > 0 ? 1000 / ms : Infinity;
    this.grown ??= { gap: this.uniforms.uGap.value, speed: this.uniforms.uSpeed.value };
    if (this.rate === Infinity) this.step(0);
  }

  /** Let `dt` seconds pass. It returns true while the form still changes. */
  step(dt) {
    if (!this.grown) return false;
    let moves = false;
    for (const [key, uniform] of [["gap", "uGap"], ["speed", "uSpeed"]]) {
      const [now, goal] = [this.grown[key], this.goal[key]];
      const by = this.rate === Infinity ? 1 : dt * this.rate;
      this.grown[key] = Math.abs(goal - now) <= by ? goal : now + Math.sign(goal - now) * by;
      if (this.grown[key] !== goal) moves = true;
      const f = this.grown[key];
      this.uniforms[uniform].value = f * f * (3 - 2 * f);
    }
    if (!moves) this.grown = null;
    this.#shown();
    return moves;
  }

  /** Follow the drawn lines of both runs. `gap` holds the seconds at the same points. The gap stands on the first line, and the walls of the speed stand on both. */
  set(trail, stations, gap, other) {
    const { n } = trail;
    if (this.n !== n) {
      this.n = n;
      for (const mesh of [this.sheet, this.walls, this.band]) mesh.geometry.dispose();
      this.sheet.geometry = this.edge.geometry = roomFor(n * 2, [["position", 3], ["fact", 4], ["along", 2], ["lean", 4], ["climb", 1]], stripIndex([0, n]));
      this.walls.geometry = this.tops.geometry = roomFor(n * 4, [["position", 3], ["fact", 4], ["along", 2], ["lean", 4], ["climb", 3]], stripIndex([0, n], [n * 2, n]));
      this.band.geometry = roomFor(n * 2, [["position", 3], ["fact", 4], ["lean", 4], ["more", 2]], stripIndex([0, n]));
    }
    this.lines = { trail, stations, gap, other };
    this.old = { gap: true, speed: true };
    this.#fill(trail.still && other.still); // While a line changes, only what can be seen follows it. Lines that stand still fill both forms, so the first step to a corner does not wait for its walls.
  }

  /** Let the forms that can be seen follow the lines, or all of them. */
  #fill(all = false) {
    const { old, n } = this;
    if (old.gap && (all || this.sheet.visible)) {
      const { trail, stations, gap } = this.lines, { climb, along } = this.sheet.geometry.attributes, sides = sidesOf(trail.way);
      for (let i = 0; i < n; i++) {
        const steep = slope(gap, stations, i);
        for (let edge = 0; edge < 2; edge++) {
          stand(this.sheet.geometry, i * 2 + edge, trail, sides, i, trail.t[i], stations[i], gap[i], edge);
          climb.setX(i * 2 + edge, steep);
          along.setXY(i * 2 + edge, trail.way[i * 2], trail.way[i * 2 + 1]);
        }
      }
      changed(this.sheet.geometry);
      old.gap = false;
    }
    if (old.speed && (all || this.walls.visible)) {
      const { trail, stations, other } = this.lines, { climb, along } = this.walls.geometry.attributes, { more } = this.band.geometry.attributes;
      [trail, other].forEach((run, r) => {
        const sides = sidesOf(run.way);
        for (let i = 0; i < n; i++) {
          const steep = slope(run.mps, stations, i);
          for (let edge = 0; edge < 2; edge++) {
            const k = (r * n + i) * 2 + edge;
            stand(this.walls.geometry, k, run, sides, i, trail.t[i], stations[i], run.mps[i], edge);
            climb.setXYZ(k, steep, r, run.hole[i]);
            along.setXY(k, run.way[i * 2], run.way[i * 2 + 1]);
          }
          stand(this.band.geometry, i * 2 + r, run, sides, i, trail.t[i], stations[i], run.mps[i], r);
          more.setXY(i * 2 + r, trail.mps[i] - other.mps[i], Math.max(trail.hole[i], other.hole[i]));
        }
      });
      changed(this.walls.geometry);
      changed(this.band.geometry);
      old.speed = false;
    }
  }
}

const PALETTE = ["a", "b", "white", "ember", "cone"]; // Marks in one of these colours follow the hour.
const inkOf = (color) => PALETTE.findIndex((key) => LIGHT[key] === color);
const RIMS = ["edgeA", "edgeB", "edgeA", "edgeA", "edgeB"];

/** Separate short lines with their own colours. The corner view uses them for the pairs of places and the marks on the road. */
export class Lines {
  constructor(view, room, { core = 0.03, corePx = 0.8, halo = 0.12, haloPx = 2.8 } = {}) {
    this.room = room;
    this.uniforms = {
      ...view, uCore: { value: core }, uCorePx: { value: corePx }, uHalo: { value: halo }, uHaloPx: { value: haloPx }, uMostPx: { value: 14 }, uPower: { value: 1 }, uNow: { value: 1e4 },
      uInk: { value: PALETTE.map((key) => LIGHT[key]) }, uRim: { value: RIMS.map((key) => LIGHT[key]) },
    };
    const strips = Array.from({ length: room }, (_, i) => [i * 4, 2]);
    const g = roomFor(room * 4, [["position", 3], ["along", 3], ["side", 1], ["tint", 3], ["form", 3]], stripIndex(...strips));
    this.mesh = drawing(g, new THREE.ShaderMaterial({
      uniforms: this.uniforms, ...layered,
      vertexShader: `
        attribute vec3 along; attribute float side; attribute vec3 tint; attribute vec3 form; varying vec3 c; varying vec3 rim; varying vec2 f;
        uniform vec3 uInk[${PALETTE.length}]; uniform vec3 uRim[${PALETTE.length}]; ${RIBBON}
        void main() {
          int k = int(form.x + .5); c = form.x < -.5 ? tint : uInk[k]; rim = form.x < -.5 ? tint * .3 : uRim[k]; f = form.yz;
          gl_Position = ribbon(position, along, side, vec2(0.0), 0.0, vec3(1.0, .8, .35 * form.y));
        }`,
      fragmentShader: `
        varying vec3 c; varying vec3 rim; varying vec2 f; uniform float uPower, uNow; ${ACROSS}
        void main() {
          vec4 g = across(1.0, .8);
          float p = uPower * smoothstep(f.y, f.y + .12, uNow);
          vec4 light = vec4((mix(c, vec3(1.0), .25) * g.x + c * g.y * .35) * f.x, g.x * min(.8, f.x * .7)), paint = vec4(c * g.z + rim * g.w, g.z + g.w) * min(1.0, .25 + f.x * .75);
          gl_FragColor = mix(paint, light, uNight) * p;
        }`,
    }), 8);
    this.set([]);
  }

  /** Each line is { from: [x, y, z], to, color, at, dim }. It appears at the moment `at`. */
  set(lines) {
    const g = this.mesh.geometry;
    const { position, along, side, tint, form } = g.attributes;
    lines.slice(0, this.room).forEach(({ from, to, color, at = -1e3, dim = 1 }, i) => {
      const d = [to[0] - from[0], to[1] - from[1], to[2] - from[2]];
      const length = Math.hypot(...d) || 1;
      [from, from, to, to].forEach((p, k) => {
        position.setXYZ(i * 4 + k, ...p);
        along.setXYZ(i * 4 + k, ...d.map((v) => v / length));
        side.setX(i * 4 + k, k % 2 ? 1 : -1);
        tint.setXYZ(i * 4 + k, color.r, color.g, color.b);
        form.setXYZ(i * 4 + k, inkOf(color), dim, at);
      });
    });
    g.setDrawRange(0, Math.min(lines.length, this.room) * 6);
    changed(g);
  }
}

/**
 * Points on the screen for the lamps and for cars that are far away. In the evening they glow and have the thin rays of a closed aperture.
 * In the day a far car is a clear disc with a rim, and the lamps do not glow. Where the two chosen cars share a place, the second one is a ring around the first one.
 */
export class Flares {
  constructor(view, room) {
    this.room = room;
    this.places = [new THREE.Vector4(), new THREE.Vector4()]; // The places of the two chosen cars, and 1 while a car is shown.
    this.marks = [[], []];
    const g = roomFor(room, [["position", 3], ["tint", 4], ["form", 4]]);
    this.points = Object.assign(new THREE.Points(g, new THREE.ShaderMaterial({
      uniforms: { ...view, uPlace: { value: this.places }, uEdgeA: { value: LIGHT.edgeA }, uEdgeB: { value: LIGHT.edgeB } }, ...layered,
      vertexShader: `attribute vec4 tint; attribute vec4 form; varying vec4 c; varying vec2 k; varying float px; varying float near; uniform vec4 uPlace[2]; uniform vec2 uPixels; uniform float uScale;
        void main() {
          c = tint; k = form.zw;
          vec4 e = viewMatrix * vec4(position, 1.0), other = form.w > 2.5 ? vec4(0.0) : form.w > 1.5 ? uPlace[0] : uPlace[1], o = projectionMatrix * viewMatrix * vec4(other.xyz, 1.0);
          gl_Position = projectionMatrix * e;
          // The light of a lamp lies in front of its own car, so the body does not cut it. The mark of a far car also lies in front of the cones around the car.
          vec4 front = projectionMatrix * vec4(e.xyz * max(.2, 1.0 - mix(.4, 12.0, step(.5, form.w)) / length(e.xyz)), 1.0);
          gl_Position.z = front.z / front.w * gl_Position.w;
          float metre = projectionMatrix[1][1] * uPixels.y * .5 / max(.5, -e.z);
          gl_PointSize = clamp(form.x * metre, form.y * uScale, 260.0 * uScale);
          px = 2.0 / gl_PointSize;
          c.a *= mix(1.0, 1.0 - smoothstep(18.0, 40.0, 4.72 * metre / uScale), step(.5, form.w)); // A car that is large enough to be seen needs no mark.
          near = step(.5, form.w) * other.w * (1.0 - smoothstep(8.0, 17.0, length((gl_Position.xy / gl_Position.w - o.xy / o.w) * uPixels) * .5 / uScale));
        }`,
      fragmentShader: `varying vec4 c; varying vec2 k; varying float px; varying float near; uniform float uNight, uScale; uniform vec3 uEdgeA, uEdgeB;
        void main() {
          vec2 q = (gl_PointCoord - .5) * 2.0; float d = length(q), rays = k.x, second = step(abs(k.y - 2.0), .5), first = step(abs(k.y - 1.0), .5), around = near * second;
          float heart = mix(smoothstep(.16, .05, d), smoothstep(.11, .03, abs(d - .40)), around), halo = pow(max(0.0, 1.0 - d), 3.0 + 7.0 * near * first) * (1.0 - .8 * around);
          float a = atan(q.y, q.x) + .26 + .39 * second; // The rays of the two cars stand between each other.
          float ray = pow(abs(cos(a * 4.0)), 60.0) * pow(max(0.0, 1.0 - d), 1.7) * smoothstep(.02, .16, d);
          vec3 light = (mix(c.rgb, vec3(1.0), (.12 + .45 * min(1.0, rays)) * (1.0 - .7 * around)) * heart + c.rgb * halo * .7 + mix(c.rgb, vec3(1.0), .35) * ray * rays * .75) * c.a;
          light /= max(1.0, max(light.r, max(light.g, light.b))); // The brightest light keeps its colour.
          float r = mix(.19, .45, around), rim = 2.4 * uScale * px, disc = clamp((r - d) / px + .5, 0.0, 1.0), all = clamp((r + rim - d) / px + .5, 0.0, 1.0);
          vec4 mark = vec4(c.rgb * disc + mix(uEdgeA, uEdgeB, second) * (all - disc), all) * min(1.0, c.a) * step(.5, k.y);
          float cover = heart * mix(.5, .95, max(first, around)) * min(1.0, c.a);
          gl_FragColor = mix(mark, vec4(light, cover), uNight);
        }`,
    })), { frustumCulled: false, renderOrder: 30 });
    this.points.layers.enable(1);
    this.count = 0;
  }

  begin() {
    this.count = 0;
    for (const p of this.places) p.w = 0;
    for (const list of this.marks) list.length = 0;
  }

  /** `size_m` is the size in the world and `least_px` the smallest size on the screen. The colours of the two runs mark their cars, and those are drawn last. */
  add(x, y, z, color, strength, size_m, least_px, rays) {
    if (strength < 0.01) return;
    const place = [x, y, z, color, strength, size_m, least_px, rays];
    const car = [LIGHT.a, LIGHT.b].indexOf(color);
    if (car >= 0) { this.places[car].set(x, y, z, 1); this.marks[car].push(place); } else this.#write(place, color === LIGHT.ember || color === LIGHT.crowd ? 3 : 0);
  }

  /** `mark` is 1 for the first car, 2 for the second one, 3 for the car of another run, and 0 for a lamp. */
  #write([x, y, z, color, strength, size_m, least_px, rays], mark) {
    if (this.count >= this.room) return;
    const { position, tint, form } = this.points.geometry.attributes;
    position.setXYZ(this.count, x, y, z);
    tint.setXYZW(this.count, color.r, color.g, color.b, strength);
    form.setXYZW(this.count, size_m, least_px, rays, mark);
    this.count++;
  }

  end() {
    this.marks[1].forEach((p) => this.#write(p, 2));
    this.marks[0].forEach((p) => this.#write(p, 1));
    const g = this.points.geometry;
    g.setDrawRange(0, this.count);
    changed(g);
  }
}
