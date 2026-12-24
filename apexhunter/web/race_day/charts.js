/** The charts above the time line. Speed, pedals, steering and grip of both runs share its scale and its playhead. Dashes mean that nothing was recorded. */
import { ink, print, tone } from "./look.js";
import { FONT, Still } from "./timeline.js";
import { MPS_TO_KMH, MPS_TO_MPH } from "../js/measure.js";

const cache = new WeakMap();
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

/** The values of a run at every metre. */
function byMetre(track) {
  let found = cache.get(track);
  if (!found) {
    const states = track.timeAtStation.map((t) => ({ ...track.at(t, {}), hole: track.inGap(t) }));
    found = Object.fromEntries(["mps", "throttle", "brake", "steer", "lat", "lon"].map((key) => [key, states.map((s) => s[key])]));
    found.hole = states.map((s) => s.hole);
    cache.set(track, found);
  }
  return found;
}

/** The lowest and the highest value from i0 to i1 in some lists. */
function bounds(lists, i0, i1) {
  let [low, high] = [Infinity, -Infinity];
  for (const list of lists) for (let i = i0; i <= i1; i++) { if (list[i] < low) low = list[i]; if (list[i] > high) high = list[i]; }
  return [low, high];
}

export class Charts {
  constructor(root, grip, race, timeline) {
    Object.assign(this, { root, grip, race, timeline });
    this.canvas = root.querySelector("canvas");
    this.pen = this.canvas.getContext("2d");
    this.ring = grip.querySelector("canvas");
    this.ringPen = this.ring.getContext("2d");
    this.curves = new Still(root);
    this.words = new Still(root);
    this.circles = new Still(grip);
  }

  resize() {
    const ratio = Math.min(3, devicePixelRatio || 1);
    this.ratio = ratio;
    for (const [canvas, box] of [[this.canvas, this.root], [this.ring, this.grip]]) {
      canvas.width = Math.round(box.clientWidth * ratio);
      canvas.height = Math.round(box.clientHeight * ratio);
    }
    this.width = this.root.clientWidth;
    this.height = this.root.clientHeight;
    this.size = this.grip.clientWidth;
    for (const still of [this.curves, this.words]) still.resize(this.width, 0, this.height, ratio);
    this.circles.resize(this.size, 0, this.size, ratio);
    // A pen keeps these until its canvas gets another size.
    this.pen.font = FONT(600);
    this.ringPen.font = FONT(500); this.ringPen.textAlign = "center"; this.ringPen.textBaseline = "middle";
  }

  draw(metric) {
    if (!this.width || !this.height || !this.timeline.view) return;
    const { canvas, pen, race, timeline: line, width: W, height: H, ratio } = this;
    const { stretch, a, b, solo } = race;
    const { from, to } = line.view;
    const range = [Math.max(0, Math.floor(line.station(0))), Math.min(race.event.course.stations.length - 1, Math.ceil(line.station(W)))]; // The first and the last metre that is shown.
    const rows = this.curves.draw([stretch, a, b, metric, ink.text, from, to], (p) => this.#curves(p, metric, range));
    const places = this.words.draw([stretch.kind, solo, metric, ink.text, rows[0].min, rows[0].max], (p) => this.#words(p, rows));
    const xa = clamp(line.x(race.slots[0].station), 0, W);
    pen.resetTransform();
    pen.clearRect(0, 0, canvas.width, canvas.height);
    this.curves.show(pen);
    pen.scale(ratio, ratio);
    pen.strokeStyle = ink.text; pen.lineWidth = 2;
    pen.beginPath(); pen.moveTo(xa, 0); pen.lineTo(xa, H); pen.stroke();
    pen.resetTransform();
    this.words.show(pen); // No line covers a word.
    pen.scale(ratio, ratio);
    // The values of this moment.
    rows.forEach(({ key, bars, scale, digits, base }, i) => race.racing.forEach(({ state }, r) => {
      const text = bars ? (state.brake ? "on" : "off") : (state[key] * scale).toFixed(digits).replace("-", "−");
      print(pen, text, places[i] + r * (bars ? 26 : 46), base, r ? ink.b : ink.a);
    }));
    this.#ring(range);
  }

  /** The curves of both runs. It returns the rows with their scales. */
  #curves(pen, metric, [i0, i1]) {
    const { race, timeline: line, width: W, height: H } = this;
    const runs = race.racing.map(({ run }) => byMetre(run));
    const { stations } = race.event.course;
    const unit = metric ? "km/h" : "mph";
    const factor = metric ? MPS_TO_KMH : MPS_TO_MPH;
    const step = metric ? 20 : 10;
    const [slowest, fastest] = bounds(runs.map((r) => r.mps), i0, i1);
    const [low, high] = [Math.floor(slowest * factor / step) * step, Math.ceil(fastest * factor / step) * step];
    const turn = Math.max(60, ...bounds(runs.map((r) => r.steer), i0, i1).map(Math.abs));
    const rows = [
      { name: "Speed", unit, key: "mps", share: 0.38, min: low, max: high, scale: factor, digits: 0, ticks: Array.from({ length: Math.floor((high - low) / (step * 2)) + 1 }, (_, k) => low + k * step * 2).filter((v) => v > low) },
      { name: "Accelerator", unit: "%", key: "throttle", share: 0.17, min: 0, max: 100, scale: 1, digits: 0, ticks: [] },
      ...(race.stretch.kind === "course" ? [{ name: "Brake", key: "brake", share: 0.15, bars: true }] : []), // In a corner the time line shows the brakes.
      { name: "Steering to the right", unit: "°", key: "steer", share: 0.19, min: -turn, max: turn, scale: 1, digits: 0, ticks: [0] },
      { name: "Grip to the right", unit: "g", key: "lat", share: 0.19, min: -1.3, max: 1.3, scale: 1, digits: 2, ticks: [0] },
    ];
    const total = rows.reduce((a, r) => a + r.share, 0);
    const { start_m, end_m, kind } = race.stretch;
    pen.lineWidth = 1; pen.strokeStyle = tone(0.13);
    for (const g of race.event.segments) {
      const edge = Math.round(line.x(g.start_m)) + 0.5;
      if (g.start_m === 0 || edge < 0 || edge > W) continue;
      pen.beginPath(); pen.moveTo(edge, 0); pen.lineTo(edge, H); pen.stroke();
    }
    const x = (i) => line.x(stations[i]);
    let y = 0;
    for (const row of rows) {
      const h = row.share / total * H;
      row.base = y + 13;
      const { key, bars, scale, min, ticks } = row;
      const [top, bottom] = [y + 20, y + h - 5];
      const unitPx = (bottom - top) / (row.max - min);
      const at = (v) => bottom - (v * scale - min) * unitPx;
      if (!bars) {
        pen.lineWidth = 1; pen.strokeStyle = tone(0.16);
        row.lines = ticks.map((tick) => Math.round(bottom - (tick - min) * unitPx) + 0.5);
        for (const ty of row.lines) { pen.beginPath(); pen.moveTo(0, ty); pen.lineTo(W, ty); pen.stroke(); }
      }
      pen.lineWidth = 2; pen.lineJoin = "round";
      for (let r = runs.length - 1; r >= 0; r--) { // The first run lies over the second one.
        const { [key]: values, hole } = runs[r];
        pen.strokeStyle = pen.fillStyle = r ? ink.b : ink.a;
        if (bars) {
          for (let i = i0; i < i1; i++) {
            if (!values[i]) continue;
            let j = i; while (j < i1 && values[j]) j++;
            pen.beginPath(); pen.roundRect(x(i), y + 19 + r * 9, Math.max(2, x(j) - x(i)), 6, 3); pen.fill();
            i = j;
          }
          continue;
        }
        for (const dashed of [false, true]) {
          pen.beginPath();
          let open = false;
          for (let i = i0; i <= i1; i++) {
            if ((hole[i] || (dashed && hole[i - 1])) !== dashed) { open = false; continue; }
            if (open) pen.lineTo(x(i), at(values[i])); else pen.moveTo(x(i), at(values[i]));
            open = true;
          }
          pen.setLineDash(dashed ? [2, 4] : []);
          pen.stroke();
        }
        pen.setLineDash([]);
      }
      y += h;
    }
    pen.fillStyle = `${ink.ground}99`;
    if (kind !== "course") { pen.fillRect(0, 0, line.x(start_m), H); pen.fillRect(line.x(end_m), 0, W, H); }
    return rows;
  }

  /** The words of the rows. It returns where the values of each row begin. */
  #words(pen, rows) {
    const { race, width: W } = this;
    pen.font = FONT(500); pen.textAlign = "right";
    for (const { ticks, lines } of rows) lines?.forEach((y, k) => { if (ticks[k]) print(pen, String(ticks[k]), W - 1, y - 4, ink.quiet); });
    pen.font = FONT(600); pen.textAlign = "left";
    return rows.map(({ name, unit, base }) => {
      const x = print(pen, name, 0, base, ink.text) + 8;
      if (unit) print(pen, unit, x + race.racing.length * 46 - 4, base, ink.quiet);
      return x;
    });
  }

  /** The rings of the grip, and a dot for every second metre of both runs. */
  #circles(pen, [i0, i1], m, g, at) {
    pen.fillStyle = `${ink.ground}b8`; pen.beginPath(); pen.arc(m, m, m - 1, 0, 7); pen.fill();
    pen.lineWidth = 1;
    for (const r of [0.5, 1]) { pen.strokeStyle = r === 1 ? tone(0.5) : tone(0.22); pen.beginPath(); pen.arc(m, m, r * g, 0, 7); pen.stroke(); }
    pen.strokeStyle = tone(0.22);
    pen.beginPath(); pen.moveTo(m - g, m); pen.lineTo(m + g, m); pen.moveTo(m, m - g); pen.lineTo(m, m + g); pen.stroke();
    pen.globalAlpha = 0.28;
    this.race.racing.forEach(({ run }, r) => {
      const { lat, lon } = byMetre(run);
      pen.fillStyle = r ? ink.b : ink.a;
      for (let i = i0; i <= i1; i += 2) { const [x, y] = at(lat[i], lon[i]); pen.beginPath(); pen.arc(x, y, 1.3, 0, 7); pen.fill(); }
    });
  }

  /** Grip as the direction of the force. Braking is up, and each ring is half a g. */
  #ring(range) {
    const { ring, ringPen: pen, race, size, ratio } = this;
    if (!size) return;
    const [m, g] = [size / 2, size / 2 / 1.42];
    const at = (lat, lon) => [m + lat * g, m + lon * g];
    this.circles.draw([race.a, race.b, ink.text, ...range], (p) => this.#circles(p, range, m, g, at));
    pen.resetTransform();
    pen.clearRect(0, 0, ring.width, ring.height);
    this.circles.show(pen);
    pen.scale(ratio, ratio);
    race.racing.forEach(({ run, time, state }, r) => {
      const past = {};
      const place = (k) => { run.at(time - k * 0.07, past); return at(past.lat, past.lon); };
      pen.strokeStyle = r ? ink.b : ink.a; pen.lineWidth = 3;
      for (let k = 14, p = place(k); k > 0; k--) {
        const q = place(k - 1);
        pen.globalAlpha = (1 - k / 15) * 0.9;
        pen.beginPath(); pen.moveTo(...p); pen.lineTo(...q); pen.stroke();
        p = q;
      }
      pen.globalAlpha = 1;
      pen.fillStyle = r ? ink.paintB : ink.paintA; pen.beginPath(); pen.arc(...at(state.lat, state.lon), r ? 5 : 6, 0, 7); pen.fill();
      pen.strokeStyle = ink.rim; pen.lineWidth = 1.5; pen.stroke();
    });
    print(pen, "Brakes", m, m - g - 8, ink.quiet);
    print(pen, "1 g", m + g * 0.71 + 13, m + g * 0.71 + 8, ink.quiet);
  }
}
