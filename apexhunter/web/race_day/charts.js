/** The charts above the time line. Speed, pedals, steering and grip of both runs share its scale and its playhead. Dashes mean that nothing was recorded. */
import { ink, print, tone } from "./look.js";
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

export class Charts {
  constructor(root, grip, race, timeline) {
    Object.assign(this, { root, grip, race, timeline });
    this.canvas = root.querySelector("canvas");
    this.pen = this.canvas.getContext("2d");
    this.ring = grip.querySelector("canvas");
    this.ringPen = this.ring.getContext("2d");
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
  }

  draw(metric) {
    if (!this.width || !this.timeline.view) return;
    const { pen, race, timeline: line, width: W, height: H, ratio } = this;
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, W, H);
    const runs = race.racing.map(({ run }) => byMetre(run));
    const { stations } = race.event.course;
    const [i0, i1] = [Math.max(0, Math.floor(line.station(0))), Math.min(stations.length - 1, Math.ceil(line.station(W)))];
    const unit = metric ? "km/h" : "mph";
    const factor = metric ? MPS_TO_KMH : MPS_TO_MPH;
    const speeds = runs.flatMap((r) => r.mps.slice(i0, i1 + 1)).map((v) => v * factor);
    const step = metric ? 20 : 10;
    const [low, high] = [Math.floor(Math.min(...speeds) / step) * step, Math.ceil(Math.max(...speeds) / step) * step];
    const turn = Math.max(60, ...runs.flatMap((r) => r.steer.slice(i0, i1 + 1).map(Math.abs)));
    const rows = [
      { name: "Speed", unit, key: "mps", share: 0.38, min: low, max: high, scale: factor, digits: 0, ticks: Array.from({ length: Math.floor((high - low) / (step * 2)) + 1 }, (_, k) => low + k * step * 2).filter((v) => v > low) },
      { name: "Accelerator", unit: "%", key: "throttle", share: 0.17, min: 0, max: 100, scale: 1, digits: 0, ticks: [] },
      ...(race.stretch.kind === "course" ? [{ name: "Brake", key: "brake", share: 0.15, bars: true }] : []), // In a corner the time line shows the brakes.
      { name: "Steering to the right", unit: "°", key: "steer", share: 0.19, min: -turn, max: turn, scale: 1, digits: 0, ticks: [0] },
      { name: "Grip to the right", unit: "g", key: "lat", share: 0.19, min: -1.3, max: 1.3, scale: 1, digits: 2, ticks: [0] },
    ];
    const total = rows.reduce((a, r) => a + r.share, 0);
    const now = race.racing.map((s) => s.state);
    const xa = clamp(line.x(race.slots[0].station), 0, W);
    const { start_m, end_m, kind } = race.stretch;
    for (const g of race.event.segments) {
      const x = Math.round(line.x(g.start_m)) + 0.5;
      if (g.start_m === 0 || x < 0 || x > W) continue;
      pen.strokeStyle = tone(0.13); pen.lineWidth = 1;
      pen.beginPath(); pen.moveTo(x, 0); pen.lineTo(x, H); pen.stroke();
    }
    let y = 0;
    const [names, ticks] = [[], []]; // Text is written last, so that no line covers it.
    pen.textBaseline = "alphabetic";
    for (const row of rows) {
      const h = row.share / total * H;
      const [top, bottom] = [y + 20, y + h - 5];
      const at = (v) => bottom - (v * row.scale - row.min) / (row.max - row.min) * (bottom - top);
      if (!row.bars) {
        for (const tick of row.ticks) {
          const ty = Math.round(bottom - (tick - row.min) / (row.max - row.min) * (bottom - top)) + 0.5;
          pen.strokeStyle = tone(0.16); pen.lineWidth = 1;
          pen.beginPath(); pen.moveTo(0, ty); pen.lineTo(W, ty); pen.stroke();
          if (tick) ticks.push([String(tick), ty - 4]);
        }
      }
      runs.map((_, r) => r).reverse().forEach((r) => { // The first run lies over the second one.
        const values = runs[r][row.key];
        pen.strokeStyle = pen.fillStyle = r ? ink.b : ink.a;
        if (row.bars) {
          const by = y + 19 + r * 9;
          for (let i = i0; i < i1; i++) {
            if (!values[i]) continue;
            let j = i; while (j < i1 && values[j]) j++;
            pen.beginPath(); pen.roundRect(line.x(stations[i]), by, Math.max(2, line.x(stations[j]) - line.x(stations[i])), 6, 3); pen.fill();
            i = j;
          }
          return;
        }
        for (const hole of [false, true]) {
          pen.beginPath();
          let open = false;
          for (let i = i0; i <= i1; i++) {
            const mine = (runs[r].hole[i] || (hole && runs[r].hole[i - 1])) === hole;
            if (!mine) { open = false; continue; }
            const [px, py] = [line.x(stations[i]), at(values[i])];
            if (open) pen.lineTo(px, py); else pen.moveTo(px, py);
            open = true;
          }
          pen.setLineDash(hole ? [2, 4] : []);
          pen.lineWidth = 2; pen.lineJoin = "round"; pen.stroke(); pen.setLineDash([]);
        }
      });
      names.push({ row, base: y + 13 });
      y += h;
    }
    pen.fillStyle = `${ink.ground}99`;
    if (kind !== "course") { pen.fillRect(0, 0, line.x(start_m), H); pen.fillRect(line.x(end_m), 0, W, H); }
    pen.strokeStyle = ink.text; pen.lineWidth = 2;
    pen.beginPath(); pen.moveTo(xa, 0); pen.lineTo(xa, H); pen.stroke();
    // The names of the rows with the values of this moment.
    pen.font = "500 13px Archivo, sans-serif"; pen.textAlign = "right";
    for (const [text, base] of ticks) print(pen, text, W - 1, base, ink.quiet);
    pen.font = "600 13px Archivo, sans-serif"; pen.textAlign = "left";
    for (const { row, base } of names) {
      const write = (text, x, color) => print(pen, text, x, base, color);
      let x = write(row.name, 0, ink.text) + 8;
      const read = (s) => (row.bars ? (s.brake ? "on" : "off") : (s[row.key] * row.scale).toFixed(row.digits).replace("-", "−"));
      for (const [r, s] of now.entries()) { write(read(s), x, r ? ink.b : ink.a); x += row.bars ? 26 : 46; }
      if (row.unit) write(row.unit, x - 4, ink.quiet);
    }
    this.#ring(runs, now, i0, i1);
  }

  /** Grip as the direction of the force. Braking is up, and each ring is half a g. */
  #ring(runs, now, i0, i1) {
    const { ringPen: pen, ratio } = this;
    const size = this.grip.clientWidth;
    if (!size) return;
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, size, size);
    const [m, g] = [size / 2, size / 2 / 1.42];
    pen.fillStyle = `${ink.ground}b8`; pen.beginPath(); pen.arc(m, m, m - 1, 0, 7); pen.fill();
    pen.lineWidth = 1;
    for (const r of [0.5, 1]) { pen.strokeStyle = r === 1 ? tone(0.5) : tone(0.22); pen.beginPath(); pen.arc(m, m, r * g, 0, 7); pen.stroke(); }
    pen.strokeStyle = tone(0.22);
    pen.beginPath(); pen.moveTo(m - g, m); pen.lineTo(m + g, m); pen.moveTo(m, m - g); pen.lineTo(m, m + g); pen.stroke();
    const at = (lat, lon) => [m + lat * g, m + lon * g];
    for (const r of runs.keys()) {
      pen.fillStyle = r ? ink.b : ink.a; pen.globalAlpha = 0.28;
      for (let i = i0; i <= i1; i += 2) { const [x, y] = at(runs[r].lat[i], runs[r].lon[i]); pen.beginPath(); pen.arc(x, y, 1.3, 0, 7); pen.fill(); }
      pen.globalAlpha = 1;
    }
    this.race.racing.forEach(({ run, time }, r) => {
      const past = {};
      pen.strokeStyle = r ? ink.b : ink.a;
      for (let k = 14; k > 0; k--) {
        const [p, q] = [k, k - 1].map((n) => { run.at(time - n * 0.07, past); return at(past.lat, past.lon); });
        pen.globalAlpha = (1 - k / 15) * 0.9; pen.lineWidth = 3;
        pen.beginPath(); pen.moveTo(...p); pen.lineTo(...q); pen.stroke();
      }
      pen.globalAlpha = 1;
      const [x, y] = at(now[r].lat, now[r].lon);
      pen.fillStyle = r ? ink.paintB : ink.paintA; pen.beginPath(); pen.arc(x, y, r ? 5 : 6, 0, 7); pen.fill();
      pen.strokeStyle = ink.rim; pen.lineWidth = 1.5; pen.stroke();
    });
    pen.font = "500 13px Archivo, sans-serif"; pen.fillStyle = ink.quiet; pen.textAlign = "center"; pen.textBaseline = "middle";
    pen.fillText("Brakes", m, m - g - 8);
    pen.fillText("1 g", m + g * 0.71 + 13, m + g * 0.71 + 8);
  }
}
