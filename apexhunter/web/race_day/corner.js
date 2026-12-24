/** One corner as a picture. It finds the place for the camera, draws the marks on the road, and gives the facts of both runs. */
import { framed, longAxis, projection } from "./camera.js";
import { distanceIn, speedIn } from "../js/measure.js";
import { LIGHT } from "./ink.js";

const RAD = Math.PI / 180;
const sum = (list) => list.reduce((a, b) => a + b, 0);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const NEAR_M = 16; // Two marks that are closer than this share one label.

/** The measured facts of a run in a section or in a row of sections. */
export function factsOf(event, track, sections) {
  const parts = sections.map((g) => track.sections[g.id]);
  if (parts.some((p) => !p)) return null;
  const slowest = parts.filter((p) => p.slowest_mps !== null).reduce((a, b) => (b.slowest_mps < a.slowest_mps ? b : a), { slowest_mps: null, slowest_m: null, ...parts.find((p) => p.slowest_mps !== null) });
  return {
    time_s: sum(parts.map((p) => p.split_s)), entry_mps: parts[0].entry_mps, exit_mps: parts.at(-1).exit_mps,
    slowest_mps: slowest.slowest_mps, slowest_m: slowest.slowest_m, path_m: sum(parts.map((p) => p.path_m)),
    braking: sections.length === 1 ? event.braking(track, sections[0]) : null,
    throttle_on_m: sections.length === 1 ? parts[0].throttle_on_m : null,
  };
}

/** The rows of the comparison, each with a name and one text for each run. Places count from the entry, and a minus stands before a place that comes earlier. */
export function factRows(stretch, facts, metric) {
  const unit = metric ? "km/h" : "mph";
  const short = metric ? "m" : "ft";
  const row = (name, unitName, read, more = "") => ({ name, unit: unitName, more, values: facts.map((f) => (f ? read(f) : "none")) });
  const speed = (key) => (f) => (f[key] === null ? "gap" : speedIn(metric, f[key])); // The recording has a gap there.
  const place = (m) => (m === null ? "none" : String(parseInt(distanceIn(metric, m - stretch.start_m), 10)).replace("-", "−"));
  const single = stretch.sections.length === 1;
  return [
    row("Time", "s", (f) => f.time_s.toFixed(3)),
    row("Entry", unit, speed("entry_mps")),
    row("Slowest", unit, speed("slowest_mps")),
    row("Exit", unit, speed("exit_mps")),
    ...(single ? [row("Brake at", short, (f) => place(f.braking?.start_m ?? null), " from entry"), row("Throttle at", short, (f) => place(f.throttle_on_m), " from entry")]
      : [row("Path", short, (f) => parseInt(distanceIn(metric, f.path_m), 10))]),
  ];
}

/** The place of a run at a distance along the course. */
function placeOf(track, s) {
  return track.at(track.timeAt(s), {});
}

/**
 * The picture of a corner. Every direction and some heights are tried. A good picture fills the free part of the screen, has the entry in front,
 * shows the far end not much smaller than the near one, and leaves the headline free. It also turns little from the picture of the whole course,
 * whose direction is `home`. `covered` tells whether a place on the screen lies under text. The generator returns the picture.
 */
export function* composing(event, { start_m, end_m }, aspect, free, covered, home) {
  const points = [];
  const step = Math.max(4, (end_m - start_m) / 13);
  for (let s = start_m - 3; s <= end_m + 4 + step / 2; s += step) {
    const { x, z } = event.course.at(clamp(s, 0, event.course.length_m));
    points.push([x, 0, z]);
  }
  const [entry, exit, path] = [points[0], points.at(-1), [...points]];
  for (const s of [start_m, end_m]) {
    const { x, z, dx, dz } = event.course.at(s);
    for (const side of [4.6, -4.6]) points.push([x - dz * side, 0, z + dx * side]);
  }
  const fov = aspect < 1 ? 46 : 40;
  let best = null;
  for (let a = 0; a < 360; a += 18) {
    const back = [Math.sin(a * RAD), Math.cos(a * RAD)];
    const nearer = ((entry[0] - exit[0]) * back[0] + (entry[2] - exit[2]) * back[1]) / Math.max(12, Math.hypot(entry[0] - exit[0], entry[2] - exit[2]));
    const turned = Math.abs(((a * RAD - home) % (2 * Math.PI) + 3 * Math.PI) % (2 * Math.PI) - Math.PI) / Math.PI;
    for (const e of [17, 24, 32, 42]) {
      const pose = framed(points, a * RAD, e * RAD, fov, aspect, free, 0.8), project = projection(pose, aspect), flat = Math.cos(e * RAD);
      let hidden = 0, outside = 0, near = Infinity, far = -Infinity;
      points.forEach((p, i) => {
        const [x, y] = project(p);
        if (Math.abs(x - free.x) > free.w * 0.97 || Math.abs(y - free.y) > free.h * 0.97) outside++;
        if (i >= path.length) return;
        if (covered(x, y)) hidden++;
        const deep = pose.dist - ((p[0] - pose.x) * back[0] + (p[2] - pose.z) * back[1]) * flat;
        near = Math.min(near, deep); far = Math.max(far, deep);
      });
      const squeezed = Math.max(0, far / Math.max(1, near) - 1.8);
      const score = -hidden / path.length * 3 - outside / points.length * 3 + 84 / pose.dist + Math.min(...pose.fill) * 0.7 + nearer * 0.22 - (e - 17) * 0.008 - squeezed * 0.25 - turned * 0.45;
      if (!best || score > best.score) best = { ...pose, score };
    }
    yield; // A slow phone does the rest in the next idle moment.
  }
  return best;
}

/** The whole course. A tall screen looks along it from the start, and a wide one looks across it at an angle. */
export function overview(event, aspect, free) {
  const { points } = event.course;
  const along = longAxis(points, points[0]);
  const pick = points.filter((_, i) => i % 6 === 0).map(([x, z]) => [x, 0, z]);
  if (aspect < 1) return framed(pick, along + 9 * RAD, 36 * RAD, 46, aspect, free, 0.96);
  // Of the two sides, take the one where the start is on the left.
  const side = 58 * RAD;
  return framed(pick, along + side, 35 * RAD, 30, aspect, free, 0.95);
}

/** The marks on the road. The entry and the exit, the slowest places, the brakes, and a line between both cars for every half second. */
export function marks(event, stretch, tracks, facts) {
  const lines = [];
  const across = (s, half, color, dim) => {
    const { x, z, dx, dz } = event.course.at(s);
    lines.push({ from: [x - dz * half, 0.03, z + dx * half], to: [x + dz * half, 0.03, z - dx * half], color, dim });
  };
  across(stretch.start_m, 5, LIGHT.white, 0.55);
  across(stretch.end_m, 5, LIGHT.white, 0.55);
  tracks.forEach((track, i) => {
    const color = i ? LIGHT.b : LIGHT.a;
    const fact = facts[i];
    if (!fact) return;
    const low = fact.slowest_m === null ? null : placeOf(track, fact.slowest_m);
    for (let k = 0; low && k < 32; k++) {
      const [p, q] = [k, k + 1].map((n) => n / 32 * Math.PI * 2);
      const r = i ? 1.35 : 1.75;
      lines.push({ from: [low.x + Math.sin(p) * r, 0.04, low.z + Math.cos(p) * r], to: [low.x + Math.sin(q) * r, 0.04, low.z + Math.cos(q) * r], color, dim: 0.9 });
    }
    if (fact.throttle_on_m !== null) {
      // Two arrows on the line show where the run is back on the throttle.
      const go = placeOf(track, fact.throttle_on_m);
      const [sin, cos] = [Math.sin(go.h), Math.cos(go.h)];
      const at = (right, ahead) => [go.x + cos * right + sin * ahead, 0.04, go.z + sin * right - cos * ahead];
      for (const k of [0, 1.1]) for (const side of [-0.9, 0.9]) lines.push({ from: at(side, k), to: at(0, k + 0.9), color, dim: 1.2 });
    }
    if (fact.braking) {
      const { start_m, release_m } = fact.braking;
      const out = i ? 1.5 : -1.5; // The first run has its brake mark on the left of its line and the second one on the right.
      const at = (s, side) => {
        const p = placeOf(track, s);
        return [p.x + Math.cos(p.h) * side, 0.04, p.z + Math.sin(p.h) * side];
      };
      lines.push({ from: at(start_m, out * 1.7), to: at(start_m, 0), color, dim: 1.3 });
      // Short strokes beside the line last as long as the braking.
      const step = Math.max(1.6, (release_m - start_m) / 22);
      for (let s = start_m + step; s < release_m; s += step) lines.push({ from: at(s, out * 0.7), to: at(s, out * 1.25), color, dim: 1 - (s - start_m) / (release_m - start_m) * 0.6 });
    }
  });
  const longest = Math.min(...tracks.map((t) => t.timeAt(stretch.end_m) - t.timeAt(stretch.start_m)));
  for (let k = 0.5; tracks.length === 2 && k < longest; k += 0.5) {
    const [p, q] = tracks.map((t) => t.at(t.timeAt(stretch.start_m) + k, {}));
    const [sa, sb] = tracks.map((t) => t.stationAt(t.timeAt(stretch.start_m) + k));
    lines.push({ from: [p.x, 0.12, p.z], to: [q.x, 0.12, q.z], color: sb > sa ? LIGHT.b : LIGHT.a, at: k, dim: 0.9 });
  }
  return lines;
}

/** The names of the marks as labels of the scene. A place where only one run has a mark names that run by its colour. `told` says what compare.js found in a single section. */
export function markLabels(event, stretch, tracks, facts, metric, { widest = null, brake = null, throttle = null }, nameOf) {
  const list = [];
  const kinds = ["a", "b"];
  const speeds = (key) => facts.map((f, i) => ({ text: f ? (f[key] === null ? "gap" : speedIn(metric, f[key])) : "", kind: kinds[i] }));
  /** The end of the line across the road that lies away from the middle of the corner. */
  const middle = event.course.at((stretch.start_m + stretch.end_m) / 2);
  const edge = (s) => {
    const { x, z, dx, dz } = event.course.at(s);
    const [p, q] = [1, -1].map((side) => ({ x: x - dz * 4.6 * side, z: z + dx * 4.6 * side }));
    return Math.hypot(p.x - middle.x, p.z - middle.z) > Math.hypot(q.x - middle.x, q.z - middle.z) ? p : q;
  };
  list.push({ key: "entry", ...edge(stretch.start_m), rank: 3, content: [{ text: "Entry" }, ...speeds("entry_mps")] });
  list.push({ key: "exit", ...edge(stretch.end_m), rank: 4, content: [{ text: "Exit" }, ...speeds("exit_mps")] });
  if (!facts.every(Boolean)) return list;
  const slow = tracks.map((t, i) => (facts[i].slowest_m === null ? null : placeOf(t, facts[i].slowest_m)));
  const together = slow.length === 2 && slow.every(Boolean) && Math.hypot(slow[0].x - slow[1].x, slow[0].z - slow[1].z) < NEAR_M;
  if (together) list.push({ key: "slow", x: slow[0].x, z: slow[0].z, rank: 1, content: [{ text: "Slowest" }, ...speeds("slowest_mps")] });
  else slow.forEach((at, i) => { if (at) list.push({ key: `slow${i}`, x: at.x, z: at.z, rank: 1, content: [{ text: "Slowest" }, speeds("slowest_mps")[i]] }); });
  /** One label is enough for two runs that compare, because the marks on the road show both places. */
  const pedal = (name, places, first, text, rank, after = []) => places.forEach((s, i) => {
    if (s === null || (first && first !== tracks[i]) || (i && places[0] === s)) return;
    const at = placeOf(tracks[i], s);
    const side = i ? 2.5 : -2.5;
    list.push({ key: `${name}${i}`, x: at.x + Math.cos(at.h) * side, z: at.z + Math.sin(at.h) * side, rank, side: "down", content: [{ text: `${name}${after[i] ?? ""}${text}`, kind: kinds[i] }] });
  });
  const zones = facts.map((f) => f.braking);
  const later = zones.map((z) => (z && z.section !== stretch.sections[0].id ? ` for ${nameOf(event.segments.find((g) => g.id === z.section))}` : ""));
  pedal("Brakes", zones.map((z) => z?.start_m ?? null), brake?.early, brake ? ` ${brake.text} earlier` : "", 2, later);
  pedal("Throttle", facts.map((f) => f.throttle_on_m), throttle?.late, throttle ? ` ${throttle.text} later` : "", 5);
  if (widest) {
    const at = placeOf(tracks[0], widest.s_m);
    list.push({ key: "widest", x: at.x, z: at.z, rank: 6, content: [{ text: "Largest advantage" }, { text: speedIn(metric, widest.a_mps), kind: "a" }, { text: speedIn(metric, widest.b_mps), kind: "b" }] });
  }
  return list;
}
