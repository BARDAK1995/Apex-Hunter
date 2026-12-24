/** The race of two runs on one clock. It knows which runs are in it, which part of the course is shown, and where both cars are now. */
import { gapLine, LEAD } from "./data.js";
import { ease } from "./camera.js";

const CHANGE_S = 0.95; // A new run takes the place of the old one.
const JUMP_S = 1.05; // The cars travel along their light to another moment.
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const mix = (a, b, f) => a + (b - a) * f;
const KEYS = ["x", "z", "h", "roll", "pitch", "mps", "lat", "lon", "throttle", "steer"];

export class Race {
  constructor() {
    this.slots = [0, 1].map(() => ({ run: null, before: null, share: 1, state: {}, other: {}, time: 0 }));
    this.jump = { share: 1, from: [0, 0] };
    this.rate = 1;
    this.playing = false;
    this.clock = 0;
    this.shutter = 1; // 0 hides the cars for the moment between two repeats.
  }

  get a() { return this.slots[0].run; }
  get b() { return this.slots[1].run; }
  /** One run can drive alone. Then it is in both places, and `racing` holds it once. */
  get solo() { return this.a === this.b; }
  get racing() { return this.solo ? this.slots.slice(0, 1) : this.slots; }
  get settled() { return this.jump.share === 1 && this.slots.every((s) => s.share === 1); }

  setEvent(event, a, b) {
    this.event = event;
    this.whole = { kind: "course", id: null, start_m: 0, end_m: event.course.length_m };
    this.stretch = this.whole;
    this.slots.forEach((slot, i) => Object.assign(slot, { run: [a, b][i], before: null, share: 1 }));
    this.jump.share = 1;
    this.gap = gapLine(a, b);
    this.gapBefore = null;
    this.clock = 0;
    this.shutter = 1;
    this.#lines();
  }

  /** The seconds of a run from the entry of the shown part to its end. */
  span(track, part = this.stretch) {
    return track.timeAt(part.end_m) - track.timeAt(part.start_m);
  }

  /** The first and the last moment of the clock. */
  get window() {
    const longest = Math.max(this.span(this.a), this.span(this.b));
    return this.stretch.kind === "course" ? [-1, longest + 0.9] : [-0.8, longest + 0.35];
  }

  /** The run time of a car now. All cars enter the shown part at the same moment. */
  timeOf(track) {
    return track.timeAt(this.stretch.start_m) + this.clock;
  }

  /** Put a run into one of the two places. The clock goes on, so the other car does not move. */
  setRun(index, track) {
    const slot = this.slots[index];
    if (slot.run === track) return;
    const gapNow = this.gapShown();
    slot.before = slot.run;
    slot.run = track;
    slot.share = 0;
    this.gapBefore = gapNow;
    this.gap = gapLine(this.a, this.b);
    this.clock = clamp(this.clock, ...this.window);
  }

  /** Show another part of the course. Both cars start it at the same moment. */
  setStretch(stretch, clock) {
    this.jump = { share: 0, from: this.slots.map((s) => s.time) };
    this.stretch = stretch;
    this.clock = clock ?? 0;
    this.shutter = 1;
  }

  /** Move to another moment at once, as a finger on the time line does. */
  seek(clock) {
    this.clock = clamp(clock, ...this.window);
    this.shutter = 1;
  }

  /** The moment at which the first car is at a distance along the course. */
  clockAt(s) {
    return this.a.timeAt(s) - this.a.timeAt(this.stretch.start_m);
  }

  /** The gap along the course as it is drawn now. During a change of runs it lies between the old and the new one. It is the same list for as long as nothing changes. */
  gapShown() {
    const share = Math.min(this.slots[0].share, this.slots[1].share), { gap, gapBefore, mixed } = this;
    if (share === 1 || !gapBefore) return gap;
    if (mixed?.share !== share || mixed.gap !== gap || mixed.gapBefore !== gapBefore) {
      const f = ease(share);
      this.mixed = { share, gap, gapBefore, list: gap.map((v, i) => mix(gapBefore[i], v, f)) };
    }
    return this.mixed.list;
  }

  gapAt(s, gap = this.gap) {
    const { stations } = this.event.course;
    const i = clamp(Math.floor(s), 0, stations.length - 2);
    return mix(gap[i], gap[i + 1], clamp((s - stations[i]) / (stations[i + 1] - stations[i]), 0, 1));
  }

  /** How far the first car is behind now, counted from the start of the shown part. */
  get liveGap() {
    const s = clamp(this.a.stationAt(this.timeOf(this.a)), this.stretch.start_m, this.stretch.end_m);
    const gap = this.gapShown();
    return this.gapAt(s, gap) - this.gapAt(this.stretch.start_m, gap);
  }

  /** The points of the drawn lines, which have a few more places than the course has metres. */
  #lines() {
    const line = this.a.line;
    this.lineStations = line.s;
    this.lineGap = new Float32Array(line.n);
  }

  lineGapShown() {
    const gap = this.gapShown();
    const n = this.lineGap.length;
    for (let i = 0; i < n; i++) this.lineGap[i] = gap[clamp(i - LEAD.points, 0, gap.length - 1)];
    return this.lineGap;
  }

  /** Let `dt` seconds pass. It returns true when the lines have changed. */
  step(dt) {
    let lines = false;
    for (const slot of this.slots) {
      if (slot.share < 1) {
        slot.share = Math.min(1, slot.share + dt / CHANGE_S);
        if (slot.share === 1) slot.before = null;
        lines = true;
      }
    }
    if (this.jump.share < 1) this.jump.share = Math.min(1, this.jump.share + dt / JUMP_S);
    const [first, last] = this.window;
    if (this.playing) {
      this.clock += dt * this.rate;
      if (this.stretch.kind === "course") {
        if (this.clock >= last) { this.clock = last; this.playing = false; }
      } else if (this.clock >= last) this.clock = first;
    }
    // A corner repeats. The cars fade out at its end and come back at its entry.
    const repeats = this.playing && this.stretch.kind !== "course" && this.jump.share === 1;
    const edge = Math.min((this.clock - first) / 0.22, (last - this.clock) / 0.22);
    const goal = repeats ? clamp(edge, 0, 1) : 1;
    this.shutter = repeats ? goal : Math.min(1, this.shutter + dt * 5);
    this.#place();
    return lines;
  }

  #place() {
    this.slots.forEach((slot, i) => {
      const { run, before, state, other } = slot;
      const time = (track) => mix(this.jump.from[i], this.timeOf(track), ease(this.jump.share));
      slot.time = time(run);
      run.at(slot.time, state);
      if (before) {
        before.at(time(before), other);
        const f = ease(slot.share);
        for (const key of KEYS) {
          if (key === "h") {
            const turn = (((state.h - other.h) % (2 * Math.PI)) + 3 * Math.PI) % (2 * Math.PI) - Math.PI;
            state.h = other.h + turn * f;
          } else state[key] = mix(other[key], state[key], f);
        }
      }
      slot.station = run.stationAt(slot.time);
    });
  }
}
