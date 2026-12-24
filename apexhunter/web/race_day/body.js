/**
 * The shape of the car, a modern electric sedan in its true size. The body is one smooth surface through a net of curves,
 * and the cabin is a second one. Points are measured in metres as (ahead of the middle, up, to the right).
 * The finished geometry has forward as -z and right as +x, with the origin on the road under the middle of the car.
 */
import * as THREE from "three";

export const CAR = { length: 4.72, width: 1.85, height: 1.44, wheelbase: 2.875, wheel: 0.334 };
export const AXLES = [1.506, -1.369]; // The front and the rear axle.
export const TRACK = 0.79; // The middle of a tyre, from the middle of the car.
const ARCH = 0.376;
const RECESS = { half: 0.3, low: 0.768, high: 0.922, deep: 0.034 }; // The place of the number plate.

/** A smooth curve through values at growing places. Its ends have the given slopes, or they are free. */
function spline(t, v, first = null, last = null) {
  const n = t.length;
  const [m, u] = [new Array(n).fill(0), new Array(n).fill(0)];
  if (first !== null) { m[0] = -0.5; u[0] = 3 / (t[1] - t[0]) * ((v[1] - v[0]) / (t[1] - t[0]) - first); }
  for (let i = 1; i < n - 1; i++) {
    const share = (t[i] - t[i - 1]) / (t[i + 1] - t[i - 1]);
    const p = share * m[i - 1] + 2;
    const bend = (v[i + 1] - v[i]) / (t[i + 1] - t[i]) - (v[i] - v[i - 1]) / (t[i] - t[i - 1]);
    m[i] = (share - 1) / p;
    u[i] = (6 * bend / (t[i + 1] - t[i - 1]) - share * u[i - 1]) / p;
  }
  const h = t[n - 1] - t[n - 2];
  const [q, w] = last === null ? [0, 0] : [0.5, 3 / h * (last - (v[n - 1] - v[n - 2]) / h)];
  m[n - 1] = (w - q * u[n - 2]) / (q * m[n - 2] + 1);
  for (let i = n - 2; i >= 0; i--) m[i] = m[i] * m[i + 1] + u[i];
  return (x) => {
    let a = 0, b = n - 1;
    while (b - a > 1) { const k = (a + b) >> 1; if (t[k] > x) b = k; else a = k; }
    const d = t[b] - t[a], A = (t[b] - x) / d, B = (x - t[a]) / d;
    return A * v[a] + B * v[b] + ((A ** 3 - A) * m[a] + (B ** 3 - B) * m[b]) * d * d / 6;
  };
}

// The outline of the car seen from above, from the middle of the nose around the right side to the middle of the tail, as (ahead, right).
const OUTLINE = [[2.36, 0], [2.355, 0.25], [2.33, 0.45], [2.27, 0.62], [2.16, 0.755], [2.0, 0.845], [1.8, 0.893], [1.5, 0.917], [0.5, 0.908], [-0.5, 0.908], [-1.37, 0.924], [-1.75, 0.915], [-2, 0.885], [-2.15, 0.84], [-2.26, 0.75], [-2.325, 0.6], [-2.352, 0.4], [-2.36, 0]];

// The profile of the body at ten places of the outline. y is the height of each row and d is how far the row lies inside the outline.
const PROFILES = [
  { at: 0, y: [0.165, 0.2, 0.27, 0.36, 0.44, 0.51, 0.565, 0.61, 0.65, 0.685], d: [0.17, 0.08, 0.048, 0.024, 0.006, 0, 0.008, 0.026, 0.058, 0.11], middle: 2.1 },
  { at: 3, y: [0.165, 0.2, 0.275, 0.365, 0.45, 0.525, 0.585, 0.632, 0.672, 0.705], d: [0.17, 0.08, 0.048, 0.022, 0.004, 0, 0.008, 0.026, 0.058, 0.11], middle: 1.86 },
  { at: 5, y: [0.17, 0.205, 0.29, 0.385, 0.48, 0.56, 0.63, 0.69, 0.74, 0.775], d: [0.16, 0.07, 0.04, 0.018, 0.003, 0, 0.006, 0.022, 0.05, 0.1], middle: 1.62 },
  { at: 7, y: [0.185, 0.215, 0.31, 0.42, 0.53, 0.62, 0.7, 0.765, 0.815, 0.85], d: [0.13, 0.05, 0.025, 0.01, 0.001, 0, 0.006, 0.018, 0.042, 0.09], middle: 1.36 },
  { at: 8, y: [0.185, 0.215, 0.29, 0.38, 0.52, 0.66, 0.765, 0.825, 0.88, 0.915], d: [0.13, 0.042, 0.022, 0.026, 0.012, 0.002, 0.001, 0.017, 0.044, 0.08], middle: 0.5 },
  { at: 9, y: [0.185, 0.215, 0.29, 0.38, 0.52, 0.68, 0.795, 0.855, 0.912, 0.95], d: [0.13, 0.042, 0.022, 0.026, 0.012, 0.002, 0.001, 0.017, 0.044, 0.08], middle: -0.5 },
  { at: 10, y: [0.19, 0.22, 0.31, 0.43, 0.56, 0.68, 0.79, 0.88, 0.95, 1.0], d: [0.13, 0.05, 0.025, 0.01, 0, 0, 0.01, 0.032, 0.068, 0.12], middle: -1.4 },
  { at: 12, y: [0.215, 0.25, 0.33, 0.45, 0.58, 0.69, 0.79, 0.89, 0.985, 1.05], d: [0.14, 0.06, 0.03, 0.01, 0, 0.002, 0.014, 0.035, 0.07, 0.125], middle: -1.86 },
  { at: 14, y: [0.225, 0.26, 0.34, 0.46, 0.58, 0.69, 0.76, 0.88, 1.01, 1.09], d: [0.17, 0.09, 0.05, 0.018, 0, 0.004, 0.028, 0.045, 0.07, 0.115], middle: -1.98 },
  { at: 17, y: [0.225, 0.255, 0.33, 0.46, 0.58, 0.69, 0.752, 0.8, 0.98, 1.108], d: [0.24, 0.16, 0.09, 0.028, 0, 0.006, 0.042, 0.055, 0.066, 0.118], middle: -2.1 },
];
const EDGE = 9; // The last row of the side. The rows after it lead over the bonnet or the boot to the middle.
const OVER = [0.14, 0.34, 0.58, 0.8, 1];
const LAST = EDGE + OVER.length;

/** The height of the bonnet and the boot in the middle of the car. */
const SPINE = [[-2.242, 1.108], [-2.1, 1.121], [-2, 1.121], [-1.86, 1.116], [-1.4, 1.085], [-0.5, 1.03], [0.5, 1.0], [1.1, 0.942], [1.36, 0.905], [1.6, 0.862], [1.86, 0.803], [2.1, 0.737], [2.25, 0.685]];

// The cabin at eleven places from the foot of the windscreen to the foot of the rear window. C is its middle line, R is the corner that the roof rail rounds off, and B is the foot of the side windows.
const CABIN = [
  { C: [1.17, 0.94], R: [1.08, 0.945, 0.6], B: [0.9, 0.9, 0.8] },
  { C: [0.93, 1.06], R: [0.8, 1.075, 0.665], B: [0.72, 0.908, 0.822] },
  { C: [0.6, 1.215], R: [0.47, 1.225, 0.655], B: [0.45, 0.915, 0.824] },
  { C: [0.25, 1.355], R: [0.14, 1.355, 0.628], B: [0.15, 0.925, 0.824] },
  { C: [-0.05, 1.42], R: [-0.12, 1.414, 0.614], B: [-0.1, 0.934, 0.824] },
  { C: [-0.3, 1.441], R: [-0.36, 1.437, 0.612], B: [-0.35, 0.943, 0.824] },
  { C: [-0.7, 1.422], R: [-0.75, 1.416, 0.612], B: [-0.75, 0.96, 0.82] },
  { C: [-1.1, 1.365], R: [-1.13, 1.355, 0.61], B: [-1.12, 0.98, 0.806] },
  { C: [-1.45, 1.278], R: [-1.45, 1.268, 0.606], B: [-1.42, 1.005, 0.77] },
  { C: [-1.7, 1.195], R: [-1.68, 1.185, 0.59], B: [-1.66, 1.035, 0.715] },
  { C: [-1.9, 1.1], R: [-1.88, 1.09, 0.55], B: [-1.86, 1.06, 0.64] },
];
const FLAT = 3; // How closely the section of the cabin follows its corner.

const between = (a, b, f) => a + (b - a) * f;
const steps = (from, to, n) => Array.from({ length: n + 1 }, (_, i) => between(from, to, i / n));
const smooth = (a, b, v) => { const t = Math.min(1, Math.max(0, (v - a) / (b - a))); return t * t * (3 - 2 * t); };

/** The body as a function of the way along the outline and the row. */
const body = (() => {
  const way = [0];
  for (let i = 1; i < OUTLINE.length; i++) way.push(way[i - 1] + Math.hypot(OUTLINE[i][0] - OUTLINE[i - 1][0], OUTLINE[i][1] - OUTLINE[i - 1][1]));
  const whole = way.at(-1);
  const ahead = spline(way, OUTLINE.map((p) => p[0]), 0, 0);
  const right = spline(way, OUTLINE.map((p) => p[1]), 1, -1);
  const places = PROFILES.map((p) => way[p.at]);
  const rows = PROFILES[0].y.map((_, j) => ({ y: spline(places, PROFILES.map((p) => p.y[j]), 0, 0), d: spline(places, PROFILES.map((p) => p.d[j]), 0, 0) }));
  const middle = spline(places, PROFILES.map((p) => p.middle));
  const spine = spline(SPINE.map((p) => p[0]), SPINE.map((p) => p[1]));
  /** The rows of the side at one place of the outline. */
  const side = (s) => {
    const e = 1e-3;
    const [a, b] = [Math.max(0, s - e), Math.min(whole, s + e)];
    let [tx, tz] = [ahead(b) - ahead(a), right(b) - right(a)];
    const l = Math.hypot(tx, tz), [x, z] = [ahead(s), right(s)];
    [tx, tz] = [tx / l, tz / l];
    return ({ y, d }) => { const deep = d(s); return [x - tz * deep, y(s), z + tx * deep]; };
  };
  // The upper edge of the side as a list, to find its height and width at a place.
  const rim = steps(0, whole, 500).map((s) => side(s)(rows[EDGE]));
  const rimAt = (x) => {
    let [a, b] = [0, rim.length - 1];
    while (b - a > 1) { const k = (a + b) >> 1; if (rim[k][0] < x) b = k; else a = k; }
    const f = Math.min(1, Math.max(0, (rim[a][0] - x) / Math.max(1e-6, rim[a][0] - rim[b][0])));
    return [between(rim[a][1], rim[b][1], f), between(rim[a][2], rim[b][2], f)];
  };
  const cover = (x, z) => {
    const [y, wide] = rimAt(x);
    const top = spine(x);
    return top - (top - y) * Math.pow(Math.min(1, Math.max(0, z) / Math.max(wide, 1e-3)), 2.6);
  };
  const known = new Map();
  /** The curve across the body at one place of the outline. */
  const across = (s) => {
    const key = Math.round(s * 1e5);
    if (known.has(key)) return known.get(key);
    const points = rows.map(side(s));
    const [ex, , ez] = points[EDGE];
    const mx = middle(s);
    for (const r of OVER) { const [x, z] = [between(ex, mx, r), ez * (1 - r)]; points.push([x, cover(x, z), z]); }
    const t = [0];
    for (let j = 1; j < points.length; j++) t.push(t[j - 1] + Math.max(1e-4, Math.hypot(...points[j].map((v, k) => v - points[j - 1][k]))));
    const curves = [0, 1, 2].map((k) => spline(t, points.map((p) => p[k])));
    const at = (j) => { const k = Math.min(LAST - 1, Math.floor(j)); const u = between(t[k], t[k + 1], j - k); return curves.map((c) => c(u)); };
    known.set(key, at);
    return at;
  };
  /** The place on the outline beside a point of the car. It works between the wheels and beside them. */
  const besides = (x) => { let [a, b] = [0, whole]; for (let i = 0; i < 40; i++) { const m = (a + b) / 2; if (ahead(m) > x) a = m; else b = m; } return (a + b) / 2; };
  /** The row of the side at a height. */
  const rowAt = (s, y) => { let [a, b] = [0, EDGE]; const at = across(s); for (let i = 0; i < 30; i++) { const m = (a + b) / 2; if (at(m)[1] < y) a = m; else b = m; } return (a + b) / 2; };
  return { whole, across, besides, rowAt };
})();
export const WHOLE = body.whole; // The length of the outline from the nose to the tail.

/** The cabin as a function of the way from the windscreen to the rear window (0 to 10) and across (0 in the middle and 1 at the foot of the side windows). */
const cabin = (() => {
  const t = CABIN.map((_, i) => i);
  const lines = ["C", "R", "B"].map((name) => [0, 1, 2].map((k) => spline(t, CABIN.map((c) => c[name][k] ?? 0))));
  const known = new Map(); // The three lines at a place of the way.
  return (u, v) => {
    if (!known.has(u)) known.set(u, lines.map((l) => l.map((f) => f(u))));
    const [C, R, B] = known.get(u);
    const [a, b, c] = [(1 - v) ** 2, 2 * FLAT * v * (1 - v), v * v];
    return [0, 1, 2].map((k) => (a * C[k] + b * R[k] + c * B[k]) / (a + b + c));
  };
})();

/** Collects triangles. Each point has a tag of four numbers (what it is, two places for the drawing on it, and how much of the sky it sees) and a tone. */
class Pile {
  constructor() { this.position = []; this.normal = []; this.tag = []; this.tone = []; this.index = []; }
  point(p, n, tag, tone = [0, 0, 0]) {
    const l = Math.hypot(...n) || 1;
    this.position.push(p[2], p[1], -p[0]);
    this.normal.push(n[2] / l, n[1] / l, -n[0] / l);
    this.tag.push(...tag);
    this.tone.push(...tone);
    return this.position.length / 3 - 1;
  }
  /** A triangle that looks to the side of its normals. */
  face(a, b, c) {
    const { position: P, normal: N } = this, [p, q, r] = [a * 3, b * 3, c * 3];
    const ex = P[q] - P[p], ey = P[q + 1] - P[p + 1], ez = P[q + 2] - P[p + 2], fx = P[r] - P[p], fy = P[r + 1] - P[p + 1], fz = P[r + 2] - P[p + 2];
    const x = ey * fz - ez * fy, y = ez * fx - ex * fz, z = ex * fy - ey * fx;
    if (Math.sqrt(x * x + y * y + z * z) < 1e-9) return;
    const looks = x * (N[p] + N[q] + N[r]) + y * (N[p + 1] + N[q + 1] + N[r + 1]) + z * (N[p + 2] + N[q + 2] + N[r + 2]);
    if (looks < 0) this.index.push(a, c, b); else this.index.push(a, b, c);
  }
  quad(a, b, c, d) { this.face(a, b, c); this.face(b, d, c); }
  /** A grid of points. keep tells which cells are drawn. */
  grid(rows, keep = () => true) {
    for (let i = 0; i < rows.length - 1; i++) for (let k = 0; k < rows[i].length - 1; k++) if (keep(i, k)) this.quad(rows[i][k], rows[i][k + 1], rows[i + 1][k], rows[i + 1][k + 1]);
  }
  /** A flat piece. Its corners come in two pairs, and the second pair lies beside the first one. */
  flat(corners, n, tag, tone) { this.quad(...corners.map((p) => this.point(p, n, tag, tone))); }
  geometry() {
    const g = new THREE.BufferGeometry();
    for (const [name, size] of [["position", 3], ["normal", 3], ["tag", 4], ["tone", 3]]) g.setAttribute(name, new THREE.Float32BufferAttribute(this[name], size));
    g.setIndex(this.index);
    return g;
  }
}
/** What a point belongs to. The shader draws lamps, windows and gaps on the first two. */
export const PART = { body: 0, cabin: 1, plain: 2, rim: 3, paint: 4, tyre: 5 };
const BLACK = [0.008, 0.008, 0.009];

/** The normal of a surface from its neighbours. */
function normalOf(at, u, v, du, dv, u0, u1, v0, v1) {
  const [a, b] = [at(Math.max(u0, u - du), v), at(Math.min(u1, u + du), v)];
  const [c, d] = [at(u, Math.max(v0, v - dv)), at(u, Math.min(v1, v + dv))];
  const [e, f] = [b.map((x, k) => x - a[k]), d.map((x, k) => x - c[k])];
  return [e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0]];
}

// How finely the car is cut. The last one is for the PC, the middle one for the phone, and the first one for cars that are far away or in the mirror of the road.
const LEVELS = [
  { rows: [0, 2, 4.5, 6, 7.5, EDGE, 10.5, LAST], nose: 5, arch: 4, doors: 3, tail: 6, along: 9, over: [0, 0.3, 0.42, 0.5, 0.6, 0.78, 1], ring: 12, tyre: 1 },
  { rows: [0, 1, 2, 3.5, 5, 6, 6.5, 7, 7.5, 8, 8.5, EDGE, 9.7, 10.5, 12, LAST], nose: 9, arch: 9, doors: 6, tail: 13, along: 20, over: [0, 0.18, 0.32, 0.4, 0.45, 0.5, 0.55, 0.62, 0.74, 1], ring: 22, tyre: 2 },
  { rows: [0, 0.5, 1, 1.5, 2, 3, 4, 5, 5.5, 6, 6.25, 6.5, 7, 7.5, 8, 8.35, 8.7, EDGE, 9.4, 10, 10.6, 11.3, 12, 13, LAST], nose: 16, arch: 18, doors: 12, tail: 24, along: 36, over: [0, 0.12, 0.22, 0.3, 0.36, 0.41, 0.45, 0.48, 0.52, 0.55, 0.59, 0.64, 0.72, 0.84, 1], ring: 40, tyre: 3 },
];

/** The columns of the body from the nose to the tail. In a wheel arch the lowest row follows the arch. */
function columnsOf(level) {
  const list = [];
  const [f0, f1, r0, r1] = [AXLES[0] + ARCH, AXLES[0] - ARCH, AXLES[1] + ARCH, AXLES[1] - ARCH];
  const plain = (from, to, n, skip = 0) => steps(from, to, n).slice(skip).forEach((s) => list.push({ s }));
  const arch = (axle) => steps(0, Math.PI, level.arch).forEach((a) => list.push({ s: body.besides(axle + ARCH * Math.cos(a)), low: CAR.wheel + ARCH * Math.sin(a) }));
  plain(0, body.besides(f0), level.nose);
  arch(AXLES[0]);
  plain(body.besides(f1), body.besides(r0), level.doors);
  arch(AXLES[1]);
  const tail = WHOLE - RECESS.half;
  plain(body.besides(r1), tail, level.tail);
  plain(tail, WHOLE, Math.max(2, Math.round(level.tail / 4)), 1);
  return list;
}

function rowsOf(level, column) {
  const { s, low } = column;
  if (low !== undefined) { const from = body.rowAt(s, low); return level.rows.map((j) => (j <= EDGE ? between(from, EDGE, j / EDGE) : j)); }
  if (WHOLE - s <= RECESS.half + 1e-6) return level.rows.map((j) => (j === 6.5 ? body.rowAt(s, RECESS.low) : j === 7 ? body.rowAt(s, (RECESS.low + RECESS.high) / 2) : j === 7.5 ? body.rowAt(s, RECESS.high) : j));
  return level.rows;
}

/** The painted shell with its cabin, and the dark parts under and behind it. */
export function carBody(quality) {
  const level = LEVELS[quality];
  const pile = new Pile();
  const columns = columnsOf(level);
  const deep = quality > 0; // Only a near car has a true recess for its plate.
  const holeFrom = level.rows.indexOf(6.5), holeTo = level.rows.indexOf(7.5);
  const surface = (s, j) => body.across(s)(j);
  // Both halves of the car are the same, so the shell and the cabin are computed once. Outwards is away from a line inside the car.
  const outwards = (n, p, x, y) => { const turn = n[0] * (p[0] - x) + n[1] * (p[1] - y) + n[2] * p[2] < 0 ? -1 : 1; return n.map((v) => v * turn); };
  const shell = columns.map((c) => rowsOf(level, c).map((j) => {
    const p = surface(c.s, j);
    const n = normalOf(surface, c.s, j, 0.004, 0.03, 0, WHOLE, 0, LAST);
    if (p[2] < 1e-3) n[2] = 0;
    return [p, outwards(n, p, Math.min(1.7, Math.max(-1.7, p[0])), 0.5), [PART.body, c.s, j, between(0.42, 1, smooth(0.12, 0.72, p[1]))]];
  }));
  const us = [...steps(0, 1, Math.max(1, Math.round(level.along / 7))), ...steps(1, 10, level.along).slice(1)];
  const house = us.map((u) => level.over.map((v) => {
    const p = cabin(u, v);
    const n = normalOf(cabin, u, v, 0.02, 0.01, 0, 10, 0, 1);
    if (p[2] < 1e-3) n[2] = 0;
    return [p, outwards(n, p, Math.min(0.5, Math.max(-0.7, p[0] + 0.3)) - 0.3, 0.8), [PART.cabin, u, v, 1]];
  }));
  for (const side of [1, -1]) {
    const flip = ([x, y, z]) => [x, y, z * side];
    const put = ([p, n, tag]) => pile.point(flip(p), flip(n), tag);
    pile.grid(shell.map((row) => row.map(put)), (i, k) => {
      const [a, b] = [columns[i].s, columns[i + 1].s];
      if (deep && a >= WHOLE - RECESS.half - 1e-6 && k >= holeFrom && k < holeTo) return false;
      const [x] = surface((a + b) / 2, LAST);
      return level.rows[k] < 10 || x > 0.98 || x < -1.7; // Under the cabin nobody sees it.
    });

    // The lips of the wheel arches and the dark walls behind them.
    for (const axle of AXLES) {
      const around = [...(quality ? [[axle + ARCH, 0.27]] : []), ...steps(0, Math.PI, level.arch).map((a) => [axle + ARCH * Math.cos(a), CAR.wheel + ARCH * Math.sin(a)]), ...(quality ? [[axle - ARCH, 0.27]] : [])];
      const strips = [[], [], [], []];
      around.forEach(([x, y]) => {
        const s = body.besides(x);
        const p = surface(s, body.rowAt(s, y));
        const [ix, iy] = [axle - x, Math.min(0, CAR.wheel - y)];
        const l = Math.hypot(ix, iy) || 1;
        const n = [ix / l, iy / l, 0];
        const inner = [p[0] + n[0] * 0.01, p[1] + n[1] * 0.01, p[2] - 0.012];
        strips[0].push(pile.point(flip(p), flip([n[0] * 0.5, n[1] * 0.5, 0.86]), [PART.paint, 0, 0, 0.7]));
        strips[1].push(pile.point(flip(inner), flip([n[0], n[1], 0.1]), [PART.paint, 0, 0, 0.25]));
        strips[2].push(pile.point(flip(inner), flip(n), [PART.plain, 0, 0, 0.3], BLACK));
        strips[3].push(pile.point(flip([inner[0], inner[1], 0.5]), flip(n), [PART.plain, 0, 0, 0.1], BLACK));
      });
      pile.grid([strips[0], strips[1]]);
      pile.grid([strips[2], strips[3]]);
    }

    // The cabin.
    pile.grid(house.map((row) => row.map(put)));

    // The mirrors.
    if (quality) {
      const [across, down] = quality > 1 ? [16, 10] : [10, 6];
      const pow = (v) => Math.sign(v) * Math.abs(v) ** 0.72;
      const rowsM = steps(0, Math.PI, down).map((a) => steps(0, Math.PI * 2, across).map((b) => {
        const d = [pow(Math.sin(a)) * pow(Math.cos(b)), pow(Math.cos(a)), pow(Math.sin(a)) * pow(Math.sin(b))];
        const p = [0.62 + d[0] * 0.058 * (1 + 0.25 * d[2]) - 0.03 * d[2], 1.0 + d[1] * 0.062, 0.955 + d[2] * 0.088];
        return pile.point(flip(p), flip([Math.sin(a) * Math.cos(b), Math.cos(a), Math.sin(a) * Math.sin(b)]), d[1] < -0.62 ? [PART.plain, 0, 0, 0.6] : [PART.paint, 0, 0, 0.9], BLACK);
      }));
      pile.grid(rowsM);
      for (const [n, y] of [[[0, 1, 0], 0.972], [[0, -1, 0], 0.945]]) pile.flat([[0.66, y, 0.8], [0.58, y, 0.8], [0.66, y, 0.92], [0.58, y, 0.92]].map(flip), n, [PART.plain, 0, 0, 0.6], BLACK);
      pile.flat([[0.57, 0.945, 0.8], [0.57, 0.972, 0.8], [0.57, 0.945, 0.92], [0.57, 0.972, 0.92]].map(flip), [-1, 0, 0], [PART.plain, 0, 0, 0.6], BLACK);
    }

    // The recess of the plate.
    if (deep) {
      const spots = steps(WHOLE - RECESS.half, WHOLE, Math.max(2, Math.round(level.tail / 4)));
      const edgeAt = (y) => spots.map((s) => surface(s, body.rowAt(s, y)));
      const [low, high] = [edgeAt(RECESS.low), edgeAt(RECESS.high)];
      const inn = (p) => [p[0] + RECESS.deep, p[1], p[2]];
      const strip = (line, n) => pile.grid([line.map((p) => pile.point(flip(p), flip(n), [PART.paint, 0, 0, 0.5])), line.map((p) => pile.point(flip(inn(p)), flip(n), [PART.paint, 0, 0, 0.22]))]);
      strip(low, [0, 1, 0]);
      strip(high, [0, -1, 0]);
      strip([low[0], high[0]], [0, 0, -1]);
      pile.grid([low, high].map((line) => line.map((p) => pile.point(flip(inn(p)), [-1, 0, 0], [PART.paint, 0, 0, 0.34]))));
    }
  }

  // Dark walls under the shell, so that nobody looks through the car.
  const [w, h0] = [0.52, 0.2];
  const wall = (corners, n) => pile.flat(corners, n, [PART.plain, 0, 0, 0.1], BLACK);
  for (const side of [1, -1]) for (const [x0, y0, x1, y1] of [[-2.1, 0.86, 0.95, 0.86], [0.95, 0.86, 2.0, 0.6]]) wall([[x0, h0, w * side], [x1, h0, w * side], [x0, y0, w * side], [x1, y1, w * side]], [0, 0, side]);
  wall([[-1.96, 0.205, -0.7], [1.96, 0.205, -0.7], [-1.96, 0.205, 0.7], [1.96, 0.205, 0.7]], [0, -1, 0]);
  if (!quality) for (const axle of AXLES) for (const side of [1, -1]) disc(pile, axle, side, level.ring);
  return pile.geometry();
}

/** A wheel that does not turn, for a car that is far away. */
function disc(pile, axle, side, n) {
  const ring = (r, z, normal, tag, tone) => steps(0, Math.PI * 2, n).map((a) => pile.point([axle + Math.cos(a) * r, CAR.wheel + Math.sin(a) * r, z * side], normal(a), tag, tone));
  const [r, z] = [CAR.wheel, TRACK + 0.112];
  const flat = () => [0, 0, side], round = (a) => [Math.cos(a), Math.sin(a), 0];
  pile.grid([ring(r, z - 0.22, round, [PART.tyre, 0, 1, 0.5]), ring(r, z, round, [PART.tyre, 0, 1, 0.5])]);
  pile.grid([ring(r, z, flat, [PART.tyre, 0, 0.8, 0.7]), ring(0.235, z, flat, [PART.tyre, 0, 0.7, 0.7])]);
  pile.grid([ring(0.235, z - 0.01, flat, [PART.plain, 0, 0, 0.8], [0.13, 0.133, 0.137]), ring(0, z - 0.02, flat, [PART.plain, 0, 0, 0.8], [0.06, 0.062, 0.065])]);
}

/** A wheel that turns about x. Its outer face looks to +x. The tag has the angle and the radius for the spokes. */
export function carWheel(quality) {
  const level = LEVELS[quality];
  const pile = new Pile();
  const half = 0.1175;
  // The profile of the tyre and the rim, as (out, radius, slope out, slope of the radius, part).
  const tyre = [[-0.6, 0.33, -0.5, 1], [0.55, 0.334, 0, 1], [0.82, 0.329, 0.55, 0.85], [0.96, 0.312, 0.92, 0.4], [1, 0.29, 1, 0], [0.95, 0.262, 0.95, -0.3], [0.86, 0.243, 0.7, -0.7]];
  const rim = [[0.86, 0.243, 0.7, 0.7], [0.88, 0.236, 1, 0.1], [0.84, 0.229, 0.6, -0.8], [0.7, 0.224, 0.4, -0.9], [0.66, 0.215, 1, -0.1], [0.58, 0.12, 1, -0.12], [0.55, 0.05, 1, -0.05], [0.56, 0, 1, 0]];
  const turn = steps(0, Math.PI * 2, level.ring);
  const lathe = (profile, part) => pile.grid(profile.map(([out, r, no, nr]) => turn.map((a) => {
    const [c, s] = [Math.cos(a), Math.sin(a)];
    return pile.point([c * r, s * r, out * half], [c * nr, s * nr, no], [part, a, r, 1]);
  })));
  lathe(tyre, PART.tyre);
  lathe(rim, PART.rim);
  return pile.geometry();
}

/** The number plate in its recess. */
export function carPlate() {
  const g = new THREE.PlaneGeometry(0.3, 0.136);
  g.translate(0, (RECESS.low + RECESS.high) / 2, 2.286);
  return g;
}
