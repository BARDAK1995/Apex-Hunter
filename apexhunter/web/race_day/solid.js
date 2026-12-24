/** The tools that build a solid from curves, and the measures of the car. Points are measured in metres as (ahead of the middle, up, to the right). The finished geometry has forward as -z and right as +x, with the origin on the road under the middle of the car. */
import * as THREE from "three";
import { smooth } from "./light.js";

export const CAR = { length: 4.72, wheel: 0.334 }; // `wheel` is the radius of a wheel with its tyre.
export const AXLES = [1.506, -1.369]; // The front and the rear axle.
export const TRACK = 0.79; // The middle of a tyre, from the middle of the car.

/** How much a smooth curve through the values v at growing places t bends at each place. Its ends have the given slopes, or they are free. With some `give` the curve can turn sharply at a place, and the larger it is the more. */
function bending(t, v, first = null, last = null, give = null) {
  const n = t.length;
  const [q, m] = [new Array(n).fill(0), new Array(n).fill(0)];
  let [before, rise] = [t[1] - t[0], (v[1] - v[0]) / (t[1] - t[0])];
  if (first !== null) { q[0] = -0.5; m[0] = 3 / before * (rise - first); }
  for (let i = 1; i < n - 1; i++) {
    const after = t[i + 1] - t[i], next = (v[i + 1] - v[i]) / after;
    const p = 2 * (before + after) + before * q[i - 1] + (give ? 6 * give[i] : 0);
    q[i] = -after / p;
    m[i] = (6 * (next - rise) - before * m[i - 1]) / p;
    [before, rise] = [after, next];
  }
  if (last !== null) m[n - 1] = (6 * (last - rise) - before * m[n - 2]) / (before * (2 + q[n - 2]));
  for (let i = n - 2; i >= 0; i--) m[i] += q[i] * m[i + 1];
  return m;
}
/** The value on a piece of such a curve. d is the length of the piece, f goes from 0 to 1 along it, and it has the values a and b and the bendings m and n at its ends. */
const along = (d, f, a, b, m, n) => a + (b - a) * f - f * (1 - f) * ((2 - f) * m + (1 + f) * n) * d * d / 6;
/** The piece of a growing list in which x lies. */
const pieceOf = (t, x) => { let [a, b] = [0, t.length - 1]; while (b - a > 1) { const k = (a + b) >> 1; if (t[k] > x) b = k; else a = k; } return a; };

/** A smooth curve through values at growing places. Its ends have the given slopes, or they are free. */
export function spline(t, v, first = null, last = null) {
  const m = bending(t, v, first, last);
  return (x) => { const i = pieceOf(t, x), d = t[i + 1] - t[i]; return along(d, (x - t[i]) / d, v[i], v[i + 1], m[i], m[i + 1]); };
}

/** A smooth sheet over the plan of the car, for the bonnet and the glass. A line of the table is [ahead, heights at the widths], and both sides of the car are the same. */
export function sheet(widths, table) {
  const lines = widths.map((_, k) => spline(table.map((line) => line[0]), table.map((line) => line[k + 1])));
  return (ahead, right) => spline(widths, lines.map((line) => line(ahead)), 0)(right);
}

/** A smooth skin over the ribs of a car. The ribs stand from the middle of the nose around the right side to the middle of the tail, and each one goes from the lower edge up to the bonnet or the glass. Smooth lines join the points of all ribs that have the same row. A point is [ahead, up, right, give]. */
export class Skin {
  constructor(ribs) {
    const rows = [...ribs[0].keys()];
    this.way = [0]; // The place of every rib on the way around the car.
    for (let i = 1; i < ribs.length; i++) this.way.push(this.way[i - 1] + rows.reduce((sum, j) => sum + Math.hypot(...[0, 1, 2].map((k) => ribs[i][j][k] - ribs[i - 1][j][k])), 0) / rows.length);
    this.length = this.way.at(-1);
    this.lines = rows.map((j) => [0, 1, 2, 3].map((k) => { const v = ribs.map((r) => r[j][k]), level = k < 2 ? 0 : null; return { v, m: k < 3 ? bending(this.way, v, level, level) : null }; }));
    this.known = new Map();
  }
  /** The curve across the car at a place of the way. */
  across(s) {
    const key = Math.round(s * 1e6);
    if (this.known.has(key)) return this.known.get(key);
    const i = pieceOf(this.way, s), d = this.way[i + 1] - this.way[i], f = (s - this.way[i]) / d;
    const v = [0, 1, 2].map((k) => this.lines.map((line) => { const { v, m } = line[k]; return along(d, f, v[i], v[i + 1], m[i], m[i + 1]); }));
    const found = curveOf(v, this.lines.map((line) => between(line[3].v[i], line[3].v[i + 1], smooth(0, 1, f)))); // How sharp a crease is changes without a fold at a rib.
    this.known.set(key, found);
    return found;
  }
}
/** A smooth curve through points in space. Its parameter is the way along it. */
function curveOf(v, give) {
  const t = [0];
  for (let j = 1; j < give.length; j++) t.push(t[j - 1] + Math.max(1e-4, Math.hypot(v[0][j] - v[0][j - 1], v[1][j] - v[1][j - 1], v[2][j] - v[2][j - 1])));
  return { t, v, m: v.map((list) => bending(t, list, null, null, give)) };
}
/** A point of a curve across the car. The row can have a part, and `more` is a way in metres that is added. */
export function on({ t, v, m }, row, more = 0) {
  let j = Math.min(t.length - 2, Math.floor(row)), x = between(t[j], t[j + 1], row - j) + more;
  if (more) j = pieceOf(t, x);
  const d = t[j + 1] - t[j], f = (x - t[j]) / d, at = (k) => along(d, f, v[k][j], v[k][j + 1], m[k][j], m[k][j + 1]);
  return [at(0), at(1), at(2)];
}
/** The row at which a curve across the car reaches a height on its side. */
export function rowAt({ t, v: [, up], m: [, bend] }, height) {
  let j = 0;
  while (j < 12 && up[j + 1] < height) j++;
  let [a, b] = [0, 1];
  for (let k = 0; k < 24; k++) { const f = (a + b) / 2; if (along(t[j + 1] - t[j], f, up[j], up[j + 1], bend[j], bend[j + 1]) < height) a = f; else b = f; }
  return j + (a + b) / 2;
}

export const between = (a, b, f) => a + (b - a) * f;
export const steps = (from, to, n) => Array.from({ length: n + 1 }, (_, i) => between(from, to, i / n));

/** Collects triangles. Each point has a tag of four numbers (what it is, two places for the drawing on it, and how much of the sky it sees). */
export class Pile {
  constructor() { this.position = []; this.normal = []; this.tag = []; this.index = []; }
  point(p, n, tag) {
    const l = Math.hypot(...n) || 1;
    this.position.push(p[2], p[1], -p[0]);
    this.normal.push(n[2] / l, n[1] / l, -n[0] / l);
    this.tag.push(...tag);
    return this.position.length / 3 - 1;
  }
  /** A triangle that looks to the side of its normals. One without an area is left out. */
  face(a, b, c) {
    const P = this.position, N = this.normal, i = a * 3, j = b * 3, k = c * 3;
    const ex = P[j] - P[i], ey = P[j + 1] - P[i + 1], ez = P[j + 2] - P[i + 2], fx = P[k] - P[i], fy = P[k + 1] - P[i + 1], fz = P[k + 2] - P[i + 2];
    const x = ey * fz - ez * fy, y = ez * fx - ex * fz, z = ex * fy - ey * fx;
    if (x * x + y * y + z * z < 1e-18) return;
    const facing = x * (N[i] + N[j] + N[k]) + y * (N[i + 1] + N[j + 1] + N[k + 1]) + z * (N[i + 2] + N[j + 2] + N[k + 2]);
    if (facing < 0) this.index.push(a, c, b); else this.index.push(a, b, c);
  }
  quad(a, b, c, d) { this.face(a, b, c); this.face(b, d, c); }
  /** A grid of points. */
  grid(rows) {
    for (let i = 0; i < rows.length - 1; i++) for (let k = 0; k < rows[i].length - 1; k++) this.quad(rows[i][k], rows[i][k + 1], rows[i + 1][k], rows[i + 1][k + 1]);
  }
  geometry() {
    const g = new THREE.BufferGeometry();
    for (const [name, size] of [["position", 3], ["normal", 3], ["tag", 4]]) g.setAttribute(name, new THREE.Float32BufferAttribute(this[name], size));
    g.setIndex(this.index);
    return g;
  }
}
/** What a point belongs to. The shader draws the lamps, the windows and the gaps on the parts up to the window, and the spokes on the rim. */
export const PART = { roof: -3, bonnet: -2, rail: -1, body: 0, window: 1, plain: 2, rim: 3, paint: 4, tyre: 5 };
