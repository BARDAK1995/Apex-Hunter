/** The recorded day. It turns the stored data of one event into tracks that can be asked for a place at any moment. */
import { conePenalty } from "../js/measure.js";

const RAD = Math.PI / 180;
/** Points of a drawn line before the start and after the finish, and the seconds that they cover. */
export const LEAD = { points: 14, before_s: 1.6, after_s: 0.8 };

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

/** The condition under which a run is the best one. The rear camera flags a cone, and the driver has not looked at it yet. */
export const unlessCones = (run) => (run.open_cones.length ? ", if it hit no cone" : "");

/** The last index i with list[i] <= value, for a rising list. */
export function floorIndex(list, value) {
  let [low, high] = [0, list.length - 1];
  if (value <= list[0]) return 0;
  if (value >= list[high]) return high;
  while (high - low > 1) {
    const mid = (low + high) >> 1;
    if (list[mid] <= value) low = mid; else high = mid;
  }
  return low;
}

/** One run. Places are in scene metres, so x is east, z is south and the middle of the course is the origin. */
class Track {
  constructor(run, replay, course, origin) {
    this.run = run;
    this.id = run.id;
    this.label = run.label;
    this.replay = replay;
    this.stations = course.s_m;
    this.timeAtStation = replay.time_at_m;
    this.length_m = course.s_m.at(-1);
    this.duration = replay.time_at_m.at(-1);
    this.t = replay.t;
    this.x = replay.x.map((x) => x - origin.x);
    this.z = replay.y.map((y) => origin.y - y);
    // Headings must not jump at 360 degrees, so they are unrolled once.
    let turn = 0;
    this.h = replay.heading_deg.map((h, i, all) => {
      if (i) turn += Math.round((all[i - 1] - h) / 360) * 360;
      return (h + turn) * RAD;
    });
    this.first = this.t[0];
    this.last = this.t.at(-1);
    this.sections = replay.sections;
    this.line = this.#line();
  }

  /** The state of the car at a run time, written into `out`. Outside the recording the car waits at its first or last sample. */
  at(time, out = {}) {
    const { t, x, z, replay: r } = this;
    const time_s = clamp(time, this.first, this.last);
    const i = Math.min(floorIndex(t, time_s), t.length - 2);
    const j = i + 1;
    const dt = t[j] - t[i];
    const f = (time_s - t[i]) / dt;
    // A cubic through the samples keeps the path round between them.
    const slope = (list, k) => {
      const [a, b] = [Math.max(0, k - 1), Math.min(t.length - 1, k + 1)];
      return (list[b] - list[a]) / (t[b] - t[a]);
    };
    const [f2, f3] = [f * f, f * f * f];
    const cubic = (list) => (2 * f3 - 3 * f2 + 1) * list[i] + (f3 - 2 * f2 + f) * dt * slope(list, i)
      + (3 * f2 - 2 * f3) * list[j] + (f3 - f2) * dt * slope(list, j);
    const mix = (list) => list[i] + (list[j] - list[i]) * f;
    out.x = cubic(x);
    out.z = cubic(z);
    out.h = mix(this.h);
    out.roll = mix(r.roll_deg) * RAD;
    out.pitch = mix(r.pitch_deg) * RAD;
    out.mps = mix(r.mps);
    out.lat = mix(r.lat_g);
    out.lon = mix(r.lon_g);
    out.throttle = mix(r.throttle_pct);
    out.brake = r.brake[f < 0.5 ? i : j];
    out.steer = mix(r.steer_deg);
    out.over = time > this.last;
    return out;
  }

  /** The run time at a distance along the course. */
  timeAt(s) {
    const { stations, timeAtStation } = this;
    const i = Math.min(floorIndex(stations, s), stations.length - 2);
    const f = clamp((s - stations[i]) / (stations[i + 1] - stations[i]), 0, 1);
    return timeAtStation[i] + (timeAtStation[i + 1] - timeAtStation[i]) * f;
  }

  /** The distance along the course at a run time. Before the start it is 0, and after the finish it is the full length. */
  stationAt(time) {
    const { stations, timeAtStation } = this;
    if (time <= 0) return 0;
    if (time >= this.duration) return this.length_m;
    const i = Math.min(floorIndex(timeAtStation, time), stations.length - 2);
    return stations[i] + (stations[i + 1] - stations[i]) * (time - timeAtStation[i]) / (timeAtStation[i + 1] - timeAtStation[i]);
  }

  inGap(time) {
    return this.replay.gaps.some(([from, to]) => time > from && time < to);
  }

  /** The drawn line, with one point per course metre. Every run has the same number of points, so one line can turn into another. */
  #line() {
    const { points, before_s, after_s } = LEAD;
    const times = [
      ...Array.from({ length: points }, (_, i) => -before_s * (1 - i / points)),
      ...this.timeAtStation,
      ...Array.from({ length: points }, (_, i) => this.duration + after_s * (i + 1) / points),
    ];
    const n = times.length;
    const line = { n, t: Float32Array.from(times), s: new Float32Array(n), x: new Float32Array(n), z: new Float32Array(n), mps: new Float32Array(n), gap: new Float32Array(n), brake: new Float32Array(n) };
    const state = {};
    times.forEach((time, i) => {
      this.at(time, state);
      line.x[i] = state.x;
      line.z[i] = state.z;
      line.mps[i] = Math.max(3, state.mps);
      line.brake[i] = state.brake;
      line.gap[i] = this.inGap(time) ? 1 : 0;
      line.s[i] = i < points ? -before_s * 12 * (1 - i / points) : i < n - points ? this.stations[i - points] : this.length_m + (i - (n - points) + 1) * after_s * 12 / points;
    });
    return line;
  }
}

/** Whether two brakings are the same one. Two that do not overlap are for different places, so nobody can say which was earlier. The rule is _braking in apexhunter/next_run.py. */
export function sameBraking(p, q) {
  return Boolean(p && q) && p.id === q.id && Math.max(p.start_m, q.start_m) <= Math.min(p.release_m, q.release_m);
}

/** The braking that counts when a run has several at one place. It is the one that the analysis measured, and else the longest one. */
function mainBraking(track, fits) {
  const list = track.replay.braking.filter(fits);
  return list.find((z) => z.id) ?? list.sort((p, q) => q.release_m - q.start_m - p.release_m + p.start_m)[0] ?? null;
}

let opened = 0;

/** One event with the tracks of all runs that have a replay. A run without one is in the day, and it cannot race. */
export function openEvent(raw, replays) {
  const line = raw.course.centerline_xy;
  const middle = (k) => (Math.min(...line.map((p) => p[k])) + Math.max(...line.map((p) => p[k]))) / 2;
  const origin = { x: middle(0), y: middle(1) };
  const tracks = raw.runs.filter((r) => replays[r.id]).map((r) => new Track(r, replays[r.id], raw.course, origin));
  const byId = new Map(tracks.map((t) => [t.id, t]));
  const course = {
    length_m: raw.course.s_m.at(-1),
    stations: raw.course.s_m,
    points: line.map(([x, y]) => [x - origin.x, origin.y - y]),
  };
  course.at = (s) => {
    const i = Math.min(floorIndex(course.stations, s), course.stations.length - 2);
    const f = clamp((s - course.stations[i]) / (course.stations[i + 1] - course.stations[i]), 0, 1);
    const [[ax, az], [bx, bz]] = [course.points[i], course.points[i + 1]];
    const d = Math.hypot(bx - ax, bz - az) || 1;
    return { x: ax + (bx - ax) * f, z: az + (bz - az) * f, dx: (bx - ax) / d, dz: (bz - az) / d };
  };
  const place = ({ x, y }) => ({ x: x - origin.x, z: origin.y - y });
  const segments = raw.segments.map((g, i) => ({ ...g, number: i + 1 }));
  // The times of the day are on one clock. It is the official one when every run that finished has such a time.
  const official = tracks.every(({ run }) => run.dnf || Number.isFinite(run.official_time_s));
  for (const t of tracks) t.lap_s = t.run.dnf ? null : (official ? t.run.official_time_s : t.run.telemetry_time_s) + conePenalty(t.run);
  return {
    raw, name: raw.name, course, segments, tracks,
    serial: ++opened, // New facts make a new event, so this number tells whether words on the page are old.
    track: (id) => byId.get(id),
    fastest: byId.get(raw.best_clean_run_id) ?? null,
    cones: raw.cones.map((c) => ({ ...c, ...place(c) })),
    gates: Object.fromEntries(Object.entries(raw.gates).map(([k, g]) => [k, { ...g, ...place(g) }])),
    split: (track, segment) => track.sections[segment.id]?.split_s ?? null,
    /** Why the time of a run in a section does not count. It is "path" or "recording", or null when it counts. */
    fault: (track, segment) => track.sections[segment.id]?.fault ?? null,
    /** The braking for a section. A section without one, such as a slalom, has the braking that begins in it for a later corner. */
    braking: (track, { id, start_m, end_m }) => mainBraking(track, (z) => z.section === id) ?? mainBraking(track, (z) => z.start_m >= start_m && z.start_m < end_m),
    bestIn: (segment) => byId.get(raw.best_sections?.run_ids[segment.id]) ?? null,
    segmentAt: (s) => segments.filter((g) => g.start_m <= s).at(-1) ?? segments[0],
  };
}

/** The gap of two runs along the course in seconds. It is positive where `a` is behind. */
export function gapLine(a, b) {
  return a.timeAtStation.map((t, i) => t - b.timeAtStation[i]);
}
