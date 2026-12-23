/**
 * The time line. The curve is the gap of the two runs along the course, and a finger on it moves the cars.
 * The strip below it has one field for each section of the course, in the colour of the run that was faster there. A tap on a field opens the section.
 */
import { ink, print, tone } from "./look.js";

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const FONT = (weight) => `${weight} 13px Archivo, sans-serif`;
const STRONG_S = 0.35; // From this difference on a field of the strip has its full colour.

export class Timeline {
  constructor(root, race, { seek, corner, held }) {
    this.root = root;
    this.race = race;
    this.canvas = root.querySelector("canvas");
    this.pen = this.canvas.getContext("2d");
    this.view = null; // The shown part of the course and the scale, which glide to their goals.
    this.actions = { seek, corner, held };
    this.fix = null; // The stretch of the headline.
    this.pin = null; // The place of the largest difference in speed, with the text for it.
    this.others = [];
    this.pressed = null; // The section under the finger.
    this.#listen();
  }

  resize() {
    this.width = this.root.clientWidth;
    this.height = this.root.clientHeight;
    this.ratio = Math.min(3, devicePixelRatio || 1);
    this.canvas.width = Math.round(this.width * this.ratio);
    this.canvas.height = Math.round(this.height * this.ratio);
    this.wide = this.width > 700;
    this.strip = this.wide ? 9 : 13;
    this.foot = this.strip + (this.wide ? 40 : 23); // The strip with the names under it.
  }

  /** The place on the screen of a distance along the course, for the curve. */
  x(s) { return (s - this.view.from) / (this.view.to - this.view.from) * this.width; }
  station(x) { return this.view.from + x / this.width * (this.view.to - this.view.from); }
  /** The same for the strip, which always shows the whole course. */
  field(s) { return s / this.race.event.course.length_m * this.width; }

  #goal() {
    const { race } = this;
    const { start_m, end_m, kind } = race.stretch;
    const pad = kind === "course" ? 0 : (end_m - start_m) * 0.07;
    const zero = race.gapAt(start_m);
    let [ahead, behind] = [0, 0];
    for (const gap of [race.gap, ...this.others.filter((o) => Math.abs(o.gap.at(-1)) < 3).map((o) => o.gap)]) {
      const base = race.gapAt(start_m, gap);
      for (let s = Math.ceil(start_m); s <= end_m; s += 2) {
        const g = race.gapAt(s, gap) - base;
        if (-g > ahead) ahead = -g;
        if (g > behind) behind = g;
      }
    }
    const room = Math.max(ahead + behind, kind === "course" ? 0.2 : 0.08);
    return { from: start_m - pad, to: end_m + pad, zero, ahead: Math.max(ahead, room * 0.16), behind: Math.max(behind, room * 0.16) };
  }

  /** Let the view glide. It returns true while it moves. */
  step(dt, still) {
    const goal = this.#goal();
    if (!this.view || still) { this.view = goal; return false; }
    let moving = false;
    const f = 1 - Math.exp(-dt * 7.5);
    for (const key of Object.keys(goal)) {
      const way = goal[key] - this.view[key];
      if (Math.abs(way) > (key === "from" || key === "to" ? 0.3 : 0.0008)) { this.view[key] += way * f; moving = true; } else this.view[key] = goal[key];
    }
    return moving;
  }

  draw() {
    const { pen, race, view, width: W, height: H, foot, ratio } = this;
    if (!W || !view) return;
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, W, H);
    const { start_m, end_m, kind } = race.stretch;
    const inCorner = kind !== "course";
    const [top, bottom] = [5, H - foot - (inCorner ? 26 : 10)]; // In a corner the brakes stand under the curve.
    const k = (bottom - top) / (view.ahead + view.behind);
    const y0 = top + view.ahead * k;
    const gap = race.gapShown();
    const [sa, sb] = race.slots.map((s) => s.station);
    const xa = clamp(this.x(sa), 0, W);
    const line = (x1, y1, x2, y2) => { pen.beginPath(); pen.moveTo(x1, y1); pen.lineTo(x2, y2); pen.stroke(); };

    // The sections and the scale.
    pen.lineWidth = 1;
    pen.strokeStyle = tone(0.17);
    for (const { start_m: s } of race.event.segments) {
      const x = Math.round(this.x(s)) + 0.5;
      if (s > 0 && x > 1 && x < W - 1) line(x, top, x, bottom + 4);
    }
    const step = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10].find((v) => v * k >= 19) ?? 20;
    const ticks = [];
    for (let g = -Math.floor(view.ahead / step) * step; g <= view.behind + 1e-9; g += step) {
      if (Math.abs(g) < 1e-9) continue;
      pen.strokeStyle = tone(0.12);
      line(0, Math.round(y0 + g * k) + 0.5, W, Math.round(y0 + g * k) + 0.5);
      if (Math.abs(Math.abs(g) - step) < 1e-9) ticks.push(y0 + g * k);
    }

    // The gap. Below the middle line the first run is behind, and the colour is the one of the run that is ahead. What is still to come is pale.
    const trace = (values, zero = view.zero) => {
      pen.beginPath();
      for (let px = 0; px <= W; px += 1.5) {
        const at = y0 + (race.gapAt(clamp(this.station(px), 0, race.event.course.length_m), values) - zero) * k;
        if (px) pen.lineTo(px, at); else pen.moveTo(px, at);
      }
    };
    for (const other of this.others) {
      pen.save();
      pen.beginPath(); pen.rect(0, 0, W, bottom + 5); pen.clip();
      pen.strokeStyle = ink.ember; pen.globalAlpha = other.awake ? 1 : 0.45; pen.lineWidth = other.awake ? 2.4 : 1.2;
      trace(other.gap, race.gapAt(start_m, other.gap));
      pen.stroke();
      pen.restore();
    }
    const [from, to] = [this.x(start_m), this.x(end_m)];
    for (const [y1, y2, color, paint] of [[0, y0, ink.a, ink.paintA], [y0, bottom + 5, ink.b, ink.paintB]]) {
      for (const [x1, x2, strength] of [[from, xa, 1], [xa, to, 0.5], [0, from, 0.18], [to, W, 0.18]]) {
        if (x2 - x1 < 0.5) continue;
        pen.save();
        pen.beginPath(); pen.rect(x1, y1, x2 - x1, y2 - y1); pen.clip();
        trace(gap); pen.lineTo(W + 2, y0); pen.lineTo(-2, y0); pen.closePath();
        pen.globalAlpha = 0.42 * strength; pen.fillStyle = paint; pen.fill();
        pen.globalAlpha = Math.min(1, strength * 1.3);
        trace(gap); pen.lineWidth = 2.6; pen.strokeStyle = color; pen.lineJoin = "round"; pen.stroke();
        pen.restore();
      }
    }
    pen.strokeStyle = tone(0.55); pen.lineWidth = 1;
    line(0, Math.round(y0) + 0.5, W, Math.round(y0) + 0.5);

    // The words of the scale stand at the end that is away from the playhead.
    pen.textBaseline = "middle";
    pen.font = FONT(600);
    for (const [at, align, strength] of [[2, "left", clamp((xa - 122) / 14, 0, 1)], [W - 2, "right", clamp((120 - xa) / 14, 0, 1)]]) {
      if (!strength) continue;
      pen.globalAlpha = strength;
      pen.textAlign = align;
      if (!race.solo && view.ahead * k > 17) print(pen, `${race.a.label} ahead`, at, top + 8, ink.a);
      if (!race.solo && view.behind * k > 17) print(pen, `${race.b.label} ahead`, at, bottom - 5, ink.b);
    }
    pen.globalAlpha = clamp((W - 60 - xa) / 14, 0, 1) * (xa > 122 ? 1 : 0);
    pen.font = FONT(500);
    pen.textAlign = "right";
    for (const y of ticks) print(pen, `${step} s`, W - 2, clamp(y - 8, top + 8, bottom - 5), ink.quiet);
    pen.globalAlpha = 1;

    if (this.fix && !inCorner) this.#bracket(bottom);
    if (inCorner) this.#brakes(bottom + 10);
    if (this.pin && inCorner) this.#largest(y0, k, gap, bottom);
    this.#fields(H - foot, sa);

    // Both cars. The second run is the middle line, so its light stays on it.
    pen.strokeStyle = ink.text; pen.lineWidth = 2;
    line(xa, top - 3, xa, bottom + 5);
    if (!race.solo) this.#spark(clamp(this.x(sb), 0, W), y0, ink.paintB, 4.5);
    this.#spark(xa, clamp(y0 + (race.gapAt(sa, gap) - view.zero) * k, top, bottom), ink.paintA, 6);
  }

  #spark(x, y, color, r) {
    const { pen } = this;
    pen.fillStyle = color; pen.globalAlpha = 0.28;
    pen.beginPath(); pen.arc(x, y, r * 2, 0, 7); pen.fill();
    pen.globalAlpha = 1;
    pen.beginPath(); pen.arc(x, y, r, 0, 7); pen.fill();
    pen.strokeStyle = ink.rim; pen.lineWidth = 1.5; pen.stroke();
  }

  /** The stretch of the headline. */
  #bracket(bottom) {
    const { pen } = this;
    const [x0, x1] = [this.x(this.fix.start_m) + 1.5, this.x(this.fix.end_m) - 1.5];
    pen.strokeStyle = ink.text; pen.lineWidth = 2;
    pen.beginPath(); pen.moveTo(x0, bottom); pen.lineTo(x0, bottom + 5); pen.lineTo(x1, bottom + 5); pen.lineTo(x1, bottom); pen.stroke();
  }

  /** The place where the speeds differ most. */
  #largest(y0, k, gap, bottom) {
    const { pen, race, view, pin } = this;
    const [x, y] = [this.x(pin.s_m), y0 + (race.gapAt(pin.s_m, gap) - view.zero) * k];
    pen.strokeStyle = ink.text; pen.lineWidth = 1.5;
    pen.beginPath(); pen.arc(x, clamp(y, 6, bottom), 4, 0, 7); pen.stroke();
  }

  /** Where each run was on the brake, and for which corner when it is a later one. */
  #brakes(y) {
    const { pen, race, width: W } = this;
    const { start_m, end_m, sections } = race.stretch;
    const bars = [];
    let later = null;
    race.racing.forEach(({ run }, i) => {
      for (const { start_m: s0, release_m: s1, section } of run.replay.braking) {
        if (s1 < start_m || s0 > end_m) continue;
        const [x0, x1] = [clamp(this.x(s0), 0, W), clamp(this.x(s1), 0, W)];
        bars.push([x0, x1]);
        pen.fillStyle = i ? ink.paintB : ink.paintA;
        pen.beginPath(); pen.roundRect(x0, y - 5 + i * 7, Math.max(3, x1 - x0), 5, 2.5); pen.fill();
        const last = race.event.segments.indexOf(sections.at(-1));
        const target = race.event.segments.findIndex((g) => g.id === section);
        if (target > last && s0 > (start_m + end_m) / 2) later = { x0, name: this.nameOf(race.event.segments[target]) };
      }
    });
    if (!bars.length) return;
    // The words stand in the widest place that has no bar.
    bars.sort((p, q) => p[0] - q[0]);
    let [end, best] = [0, [0, 0]];
    for (const [x0, x1] of [...bars, [W, W]]) { if (x0 - end > best[1] - best[0]) best = [end, x0]; end = Math.max(end, x1); }
    pen.font = FONT(500); pen.textBaseline = "middle";
    const beforeLater = later && best[1] === Math.min(...bars.filter(([x0]) => x0 >= later.x0 - 40).map(([x0]) => x0));
    const text = beforeLater ? `On the brake for ${later.name}` : "On the brake";
    if (best[1] - best[0] < pen.measureText(text).width + 16) return;
    const right = best[0] === 0 || beforeLater;
    pen.textAlign = right ? "right" : "left";
    print(pen, text, right ? best[1] - 8 : best[0] + 8, y + 1, ink.quiet);
  }

  /** The strip of the sections. The name of the one under the cars comes first, then those where the most time went. */
  #fields(y, sa) {
    const { pen, race, width: W, wide, strip } = this;
    const { segments } = race.event;
    const here = race.stretch.kind === "course" ? [race.event.segmentAt(Math.min(sa, race.event.course.length_m - 0.1))] : race.stretch.sections;
    const list = segments.map((g) => {
      const [x0, x1] = [this.field(g.start_m), this.field(g.end_m)];
      const delta = race.event.split(race.a, g) - race.event.split(race.b, g);
      const current = this.pressed ? g === this.pressed : here.includes(g);
      const counts = !race.event.fault(race.a, g) && !race.event.fault(race.b, g);
      const [size, fair] = [Math.abs(delta), counts && Number.isFinite(delta) && Math.abs(delta) >= 0.005];
      pen.fillStyle = !fair ? tone(0.2) : delta > 0 ? ink.paintB : ink.paintA;
      pen.globalAlpha = fair ? 0.3 + 0.7 * Math.min(1, size / STRONG_S) : 1;
      pen.beginPath(); pen.roundRect(x0 + 1, y, Math.max(2, x1 - x0 - 2), strip, 2.5); pen.fill();
      pen.globalAlpha = 1;
      if (current) { pen.strokeStyle = ink.text; pen.lineWidth = 2; pen.beginPath(); pen.roundRect(x0, y - 2, Math.max(4, x1 - x0), strip + 4, 4); pen.stroke(); }
      return { delta, fair, current, name: this.nameOf(g), x: (x0 + x1) / 2, rank: current ? 1e9 - g.start_m : fair ? size : 0 };
    }).sort((p, q) => q.rank - p.rank);
    const taken = [];
    pen.textBaseline = "middle"; pen.textAlign = "center";
    for (const { delta, fair, name, x, current } of list) {
      const value = fair ? Math.abs(delta).toFixed(2) : "";
      const text = wide || !value || !current ? name : `${name} ${value}`; // On a phone the time stands beside the name of the current section.
      pen.font = FONT(current ? 650 : 500);
      const w = pen.measureText(text).width;
      const at = clamp(x, w / 2 + 1, W - w / 2 - 1);
      const box = [at - w / 2 - 7, at + w / 2 + 7];
      if (taken.some(([p, q]) => p < box[1] && q > box[0])) continue;
      taken.push(box);
      pen.fillStyle = current ? ink.text : ink.quiet;
      pen.fillText(text, at, y + strip + 12);
      if (!wide || !value) continue;
      pen.font = FONT(600);
      pen.fillStyle = delta > 0 ? ink.b : ink.a;
      pen.fillText(value, at, y + strip + 29);
    }
  }

  #listen() {
    const { root } = this;
    let start = null;
    const at = (e) => { const box = root.getBoundingClientRect(); return [e.clientX - box.left, e.clientY - box.top]; };
    const under = (x) => this.race.event.segments.findLast((g) => this.field(g.start_m) <= clamp(x, 0, this.width)) ?? this.race.event.segments[0];
    const move = (x) => this.actions.seek(clamp(this.station(x), this.race.stretch.start_m, this.race.stretch.end_m));
    // The time line belongs to the first finger until it leaves.
    root.addEventListener("pointerdown", (e) => {
      if (start) return;
      root.setPointerCapture(e.pointerId);
      const [x, y] = at(e);
      start = { finger: e.pointerId, strip: y > this.height - this.foot - 6 };
      if (start.strip) { this.pressed = under(x); this.actions.held(null); } else { this.actions.held(true); move(x); }
    });
    root.addEventListener("pointermove", (e) => {
      if (e.pointerId !== start?.finger) return;
      const [x] = at(e);
      if (start.strip) { this.pressed = under(x); this.actions.held(null); } else move(x);
    });
    const end = (e) => {
      if (e.pointerId !== start?.finger) return;
      const { strip } = start;
      const { pressed } = this;
      start = this.pressed = null;
      if (!strip) this.actions.held(false);
      else if (e.type === "pointerup") this.actions.corner(pressed.id);
      else this.actions.held(null);
    };
    root.addEventListener("pointerup", end);
    root.addEventListener("pointercancel", end);
  }
}
