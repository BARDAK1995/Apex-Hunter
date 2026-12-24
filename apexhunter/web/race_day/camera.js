/** The camera. It always glides from the picture that it shows to the next one, and a finger can turn, move or zoom every picture. */
import * as THREE from "three";

const RAD = Math.PI / 180;
export const ease = (t) => (t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2);
const mix = (a, b, f) => a + (b - a) * f;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const turnTo = (a, b) => a + ((((b - a) % (2 * Math.PI)) + 3 * Math.PI) % (2 * Math.PI)) - Math.PI;

/** The directions of a camera that looks at its target from azimuth `az` and elevation `el`. */
function axes(az, el) {
  const [sa, ca, se, ce] = [Math.sin(az), Math.cos(az), Math.sin(el), Math.cos(el)];
  return { back: [sa * ce, se, ca * ce], right: [ca, 0, -sa], up: [-sa * se, ce, -ca * se] };
}

/**
 * A pose that shows all `points` in the free part of the screen.
 * `free` is that part as shares of the screen, { x, y, w, h }, with x and y as its middle from -1 to 1.
 * It also returns how well the points fill the two directions and how deep each point lies.
 */
export function framed(points, az, el, fov, aspect, free, margin = 0.9) {
  const tan = Math.tan(fov * RAD / 2), wide = tan * aspect * free.w * margin, high = tan * free.h * margin;
  const { back: [bx, by, bz], right: [rx, , rz], up: [ux, uy, uz] } = axes(az, el);
  const [sin, cos, steep] = [Math.sin(az), Math.cos(az), Math.max(0.2, Math.sin(el))];
  let x = 0, y = 0, z = 0; // The target. It begins in the middle of the points.
  for (const p of points) { x += p[0]; y += p[1]; z += p[2]; }
  x /= points.length; y /= points.length; z /= points.length;
  let dist = 900, width = 0, height = 0;
  for (let step = 0; step < 26; step++) {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const p of points) {
      const dx = p[0] - x, dy = p[1] - y, dz = p[2] - z;
      const deep = Math.max(dist * 0.05, dist - (dx * bx + dy * by + dz * bz));
      const px = (dx * rx + dz * rz) / deep / wide, py = (dx * ux + dy * uy + dz * uz) / deep / high;
      if (px < x0) x0 = px; if (px > x1) x1 = px; if (py < y0) y0 = py; if (py > y1) y1 = py;
    }
    const mx = (x0 + x1) / 2 * wide * dist, my = (y0 + y1) / 2 * high * dist / steep;
    // The target stays on the ground, so an upward step goes along the ground.
    x += rx * mx - sin * my;
    z += rz * mx - cos * my;
    width = (x1 - x0) / 2; height = (y1 - y0) / 2;
    dist *= clamp(Math.max(width, height), 0.4, 2) ** (step < 12 ? 1 : 0.6); // The last steps are smaller, because a near camera would swing around the answer.
  }
  const size = Math.max(width, height);
  return { x, y, z, az, el, dist, fov, sx: free.x, sy: free.y, fill: [width / size, height / size] };
}

/** A function that tells where a point of the scene appears in a pose, from -1 to 1 in both directions. */
export function projection({ x, y, z, az, el, dist, fov, sx, sy }, aspect) {
  const { back, right, up } = axes(az, el), tan = Math.tan(fov * RAD / 2);
  const dot = (a, p) => a[0] * (p[0] - x) + a[1] * (p[1] - y) + a[2] * (p[2] - z);
  return (p) => { const deep = Math.max(0.1, dist - dot(back, p)) * tan; return [dot(right, p) / deep / aspect + sx, dot(up, p) / deep + sy]; };
}

export class Rig {
  constructor(camera, surface, { changed, flicked, tapped }) {
    this.camera = camera;
    this.changed = changed;
    this.flicked = flicked;
    this.tapped = tapped;
    this.live = null; // A function that returns the pose of the chosen view now.
    this.from = null;
    this.share = 1;
    this.own = { az: 0, el: 0, zoom: 1, x: 0, z: 0 }; // What the person did with the fingers.
    this.shown = null;
    this.held = false; // Whether a finger moves the time.
    this.loose = 0;
    this.pull = 1;
    this.#listen(surface);
  }

  get touched() {
    const { az, el, zoom, x, z } = this.own;
    return Math.abs(az) + Math.abs(el) > 0.03 || Math.abs(zoom - 1) > 0.03 || Math.abs(x) + Math.abs(z) > 0.5;
  }

  /** Glide to another view. It resolves when the camera has arrived. `keep` keeps what the fingers did to the view. */
  go(live, seconds = 1.35, keep = false) {
    this.finish?.();
    this.live = live;
    this.from = this.shown ? { ...this.shown } : null;
    if (!keep) this.own = { az: 0, el: 0, zoom: 1, x: 0, z: 0 };
    this.share = this.from && seconds > 0 ? 0 : 1;
    this.seconds = seconds;
    this.changed();
    return this.share === 1 ? Promise.resolve() : new Promise((done) => { this.finish = done; });
  }

  get moving() { return this.share < 1; }

  /** Follow the cars softly from now on, or let that end. */
  hold(on) {
    this.held = on;
    if (on) this.loose = 1;
  }

  step(dt) {
    if (!this.held) this.loose = Math.max(0, this.loose - dt / 0.5);
    this.pull = 1 - Math.exp(-dt * 7);
    if (this.share < 1) {
      this.share = Math.min(1, this.share + dt / this.seconds);
      if (this.share === 1) { this.finish?.(); this.finish = null; }
    }
  }

  /** Set the camera for this moment. */
  place() {
    if (!this.live) return;
    const goal = this.live();
    const { own } = this;
    own.el = clamp(own.el, 3 * RAD - goal.el, 88 * RAD - goal.el); // The view stays between the ground and the sky, also after a long drag.
    let pose = { ...goal, az: goal.az + own.az, el: goal.el + own.el, dist: goal.dist * own.zoom, x: goal.x + own.x, z: goal.z + own.z };
    if (this.share < 1) {
      const e = ease(this.share);
      const a = this.from;
      const far = Math.hypot(pose.x - a.x, pose.z - a.z) / Math.max(a.dist, pose.dist);
      const az = turnTo(a.az, pose.az);
      const arc = Math.sin(Math.PI * e); // On a long way the camera rises, looks more from above, and comes down again.
      const rise = 1 + Math.min(0.9, far * 0.32) * arc;
      const lift = Math.min(0.42, far * 0.3 + Math.abs(az - a.az) * 0.16) * arc * Math.cos(pose.el);
      pose = {
        x: mix(a.x, pose.x, e), y: mix(a.y, pose.y, e), z: mix(a.z, pose.z, e),
        az: mix(a.az, az, e), el: Math.min(88 * RAD, mix(a.el, pose.el, e) + lift),
        dist: Math.exp(mix(Math.log(a.dist), Math.log(pose.dist), e)) * rise,
        fov: mix(a.fov, pose.fov, e), sx: mix(a.sx, pose.sx, e), sy: mix(a.sy, pose.sy, e),
      };
    }
    if (this.loose > 0 && this.shown && this.share === 1) {
      // While a finger moves the time, the camera follows the cars softly and does not jump with them.
      const f = mix(1, this.pull, this.loose);
      const from = this.shown;
      for (const key of ["x", "y", "z", "el", "fov", "sx", "sy"]) pose[key] = mix(from[key], pose[key], f);
      pose.az = mix(from.az, turnTo(from.az, pose.az), f);
      pose.dist = Math.exp(mix(Math.log(from.dist), Math.log(pose.dist), f));
    }
    this.shown = pose;
    const { camera } = this;
    const { back } = axes(pose.az, pose.el);
    camera.position.set(pose.x + back[0] * pose.dist, Math.max(0.35, pose.y + back[1] * pose.dist), pose.z + back[2] * pose.dist);
    camera.up.set(0, 1, 0);
    camera.lookAt(pose.x, pose.y, pose.z);
    camera.fov = pose.fov;
    camera.updateProjectionMatrix();
    camera.projectionMatrix.elements[8] = -pose.sx; // The lens shift puts the target in the middle of the free part.
    camera.projectionMatrix.elements[9] = -pose.sy;
    camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
    camera.updateMatrixWorld();
  }

  #listen(surface) {
    const fingers = new Map();
    let start = null;
    const spread = () => {
      const [a, b] = [...fingers.values()];
      return { d: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    };
    const metre = () => 2 * this.shown.dist * Math.tan(this.shown.fov * RAD / 2) / innerHeight;
    const slide = (dx, dy) => {
      const m = metre();
      const { az, el } = this.shown;
      const deep = dy * m / Math.max(0.25, Math.sin(el));
      this.own.x += -Math.cos(az) * dx * m - Math.sin(az) * deep;
      this.own.z += Math.sin(az) * dx * m - Math.cos(az) * deep;
    };
    surface.addEventListener("pointerdown", (e) => {
      surface.setPointerCapture(e.pointerId);
      fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      start = fingers.size === 1 ? { x: e.clientX, y: e.clientY, time: performance.now(), own: { ...this.own }, slide: e.button === 2 || e.shiftKey } : null;
    });
    surface.addEventListener("pointermove", (e) => {
      const last = fingers.get(e.pointerId);
      if (!last || !this.shown) return;
      const now = { x: e.clientX, y: e.clientY };
      if (fingers.size === 2) {
        const before = spread();
        fingers.set(e.pointerId, now);
        const after = spread();
        this.own.zoom = clamp(this.own.zoom * before.d / Math.max(20, after.d), 0.12, 3);
        slide(after.x - before.x, after.y - before.y);
      } else {
        fingers.set(e.pointerId, now);
        if (start?.slide) slide(now.x - last.x, now.y - last.y);
        else {
          this.own.az -= (now.x - last.x) * 0.0052;
          this.own.el += (now.y - last.y) * 0.0042;
        }
      }
      this.changed();
    });
    const up = (e) => {
      const at = fingers.get(e.pointerId);
      fingers.delete(e.pointerId);
      if (!at || !start || e.type === "pointercancel") return;
      const [dx, dy, ms] = [at.x - start.x, at.y - start.y, performance.now() - start.time];
      if (Math.hypot(dx, dy) < 7 && ms < 450) this.tapped(at.x, at.y);
      else if (ms < 420 && Math.abs(dx) > 46 && Math.abs(dx) > 1.7 * Math.abs(dy)) this.flicked(dx < 0 ? 1 : -1);
      start = null;
    };
    surface.addEventListener("pointerup", up);
    surface.addEventListener("pointercancel", up);
    surface.addEventListener("contextmenu", (e) => e.preventDefault());
    surface.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.own.zoom = clamp(this.own.zoom * Math.exp(e.deltaY * 0.0011), 0.12, 3);
      this.changed();
    }, { passive: false });
  }
}

/** The azimuth of the long direction of a set of ground points, as the direction from the middle to the end that lies nearest to `near`. */
export function longAxis(points, near) {
  const n = points.length;
  const [mx, mz] = [0, 1].map((k) => points.reduce((s, p) => s + p[k], 0) / n);
  let [xx, xz, zz] = [0, 0, 0];
  for (const [x, z] of points) { xx += (x - mx) ** 2; xz += (x - mx) * (z - mz); zz += (z - mz) ** 2; }
  const a = Math.atan2(2 * xz, xx - zz) / 2;
  let [dx, dz] = [Math.cos(a), Math.sin(a)];
  if ((near[0] - mx) * dx + (near[1] - mz) * dz < 0) [dx, dz] = [-dx, -dz];
  return Math.atan2(dx, dz);
}

// ---------- Beside the course ----------
const APART_M = 15.5; // The camera stands this far from the course.

/** How far the course turns in a section, in degrees. */
function turnOf(course, { start_m, end_m }) {
  let sum = 0;
  for (let s = start_m; s < end_m - 3; s += 3) {
    const [p, q] = [course.at(s), course.at(s + 3)];
    sum += Math.atan2(p.dx * q.dz - p.dz * q.dx, p.dx * q.dx + p.dz * q.dz);
  }
  return Math.abs(sum) / RAD;
}

/**
 * The way of the camera beside the course, with one place for every metre. It waits at a corner and moves on when the cars leave it.
 * It stays on the side of the course from which the whole course is shown, and only in a turnaround it stands outside of the turn.
 */
export function waysideOf({ course, segments }) {
  const along = longAxis(course.points, course.points[0]);
  const side = [Math.cos(along), -Math.sin(along)];
  // A long section has two places to wait.
  const waits = segments.flatMap((g) => {
    const [long, turn] = [g.end_m - g.start_m, turnOf(course, g)];
    if (long > 85 && turn < 150) return [0.22, 0.72].map((f) => ({ s: g.start_m + long * f, out: side }));
    const s = g.apex_m ?? (g.start_m + g.end_m) / 2;
    if (turn < 150) return [{ s, out: side }];
    const [p, before, after] = [s, Math.max(0, s - 26), Math.min(course.length_m, s + 26)].map(course.at);
    const [x, z] = [p.x - (before.x + after.x) / 2, p.z - (before.z + after.z) / 2];
    return [{ s, out: [x / Math.hypot(x, z), z / Math.hypot(x, z)] }];
  }).filter((w, i, all) => !i || w.s - all[i - 1].s > 24);
  const count = Math.floor(course.length_m) + 1;
  const raw = Array.from({ length: count }, (_, s) => {
    const at = Math.max(0, waits.findLastIndex((w) => w.s <= s)), a = waits[at], b = waits[at + 1] ?? a;
    const u = b === a || s < a.s ? 0 : clamp(((s - a.s) / (b.s - a.s) - 0.1) / 0.62, 0, 1);
    const go = u * u * (3 - 2 * u);
    const place = course.at(mix(a.s, b.s, go));
    const x = mix(a.out[0], b.out[0], go), z = mix(a.out[1], b.out[1], go), size = Math.hypot(x, z) || 1;
    return [place.x + x / size * APART_M, 2.5 + 13.6 * go * (1 - go), place.z + z / size * APART_M];
  });
  // The mean over some metres takes away every corner of the way.
  const weights = Array.from({ length: 29 }, (_, k) => Math.exp(-((k - 14) ** 2) / 70)), all = weights.reduce((sum, w) => sum + w, 0);
  return raw.map((_, i) => {
    let x = 0, y = 0, z = 0;
    for (let k = 0; k < weights.length; k++) {
      const p = raw[clamp(i + k - 14, 0, count - 1)], w = weights[k];
      x += p[0] * w; y += p[1] * w; z += p[2] * w;
    }
    return [x / all, y / all, z / all];
  });
}

/** The view beside the course. It keeps both cars in the picture until they are too far apart, and then it stays with the first one. */
export function wayside(way, a, b, station, aspect, free, more = 0) {
  const s = clamp(station, 0, way.length - 1.001);
  const [i, f] = [Math.floor(s), s % 1];
  const eye = [0, 1, 2].map((k) => mix(way[i][k], way[i + 1][k], f));
  const apart = Math.hypot(a.x - b.x, a.z - b.z);
  const both = clamp(1 - (apart - 26) / 20, 0, 1);
  const look = [mix(a.x, (a.x + b.x) / 2, both), 0.75, mix(a.z, (a.z + b.z) / 2, both)];
  const [dx, dz] = [eye[0] - look[0], eye[2] - look[2]];
  const flat = Math.hypot(dx, dz) || 1;
  const stand = Math.max(flat, 6.5 + 0.5 * Math.hypot(flat, 6.5)); // The cars never come closer than this.
  const high = Math.min(eye[1], 1.2 + stand * 0.2) - look[1];
  const shape = aspect * free.w / free.h;
  const across = (Math.min(apart, 30) * both + (shape > 1 ? 11.5 : 8) + more) / Math.min(shape, 1.7);
  const dist = Math.hypot(stand, high);
  const fov = clamp(2 * Math.atan(across / 2 / dist) / RAD, 13, 62);
  return {
    x: look[0], y: look[1], z: look[2], az: Math.atan2(dx, dz), el: Math.asin(high / dist), dist,
    fov: 2 * Math.atan(Math.tan(fov * RAD / 2) / free.h) / RAD, sx: free.x, sy: free.y,
  };
}
