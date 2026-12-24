/**
 * The day as one drawing. Every run is a line, and the longer the run took, the longer its line is. In a corner the lines show the times of this corner,
 * and while all runs race they show how far each one is behind the first. A tap puts a run into the race.
 */
import { unlessCones } from "./data.js";

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const STEP = 0.005; // A line changes its length by less than a quarter of a pixel with this step.

export class Day {
  /** `about` gives the words for what is special about a run. */
  constructor(root, { choose, wake, about }) {
    this.root = root;
    this.plot = root.querySelector(".plot");
    this.note = root.querySelector(".note");
    this.actions = { choose, wake, about };
    this.columns = [];
    this.held = null; // The run under a finger.
    this.moving = false; // Whether live() gave the last lengths.
    this.#listen();
  }

  setEvent(event) {
    this.event = event;
    this.columns = event.raw.runs.map((run) => {
      const node = document.createElement("button");
      node.type = "button";
      const [value, stem, number] = ["span", "i", "b"].map((tag) => document.createElement(tag));
      value.className = "value";
      value.dataset.name = run.label; // It stands over the time while a finger is on the run.
      number.textContent = run.label.replace(/^Run /, "");
      node.append(value, stem, number);
      node.addEventListener("click", (e) => { if (e.detail === 0) this.actions.choose(run.id); }); // The keyboard. A finger is handled below.
      return { run, track: event.track(run.id) ?? null, node, value, seconds: null, chosen: false, long: 0, drawn: 0 };
    });
    this.plot.replaceChildren(...this.columns.map((c) => c.node));
    this.plot.style.setProperty("--runs", this.columns.length);
    this.root.style.setProperty("--runs", this.columns.length);
  }

  /** Show the times of the whole run, or of one section. `armed` is 0 while the driver chooses the first car. `racing` says that all runs race now, and then live() gives the lines and their numbers. */
  show({ a, b, segment, everyone, armed, racing }) {
    this.state = { a, b, segment, everyone, armed };
    const live = racing && this.moving;
    this.plot.classList.toggle("back", everyone && this.moving && !live); // The race of all runs is over or waits.
    this.moving = live;
    const { event } = this;
    const time = ({ track }) => (track ? (segment ? event.split(track, segment) : track.lap_s) : null);
    this.best = segment ? event.bestIn(segment) : event.fastest;
    this.columns.forEach((c) => { c.seconds = time(c); });
    const index = (track) => this.columns.findIndex((c) => c.track === track);
    const close = Math.abs(index(a) - index(b)) === 1;
    for (const column of this.columns) {
      const { run, track, node, seconds } = column;
      const role = track && (track === a ? "a" : track === b ? "b" : "");
      column.chosen = Boolean(role);
      node.className = ["run", role, !track && "none", run.open_cones.length && "open", (run.suspected_off_course || run.cone_penalties || run.dnf) && "doubt", everyone && "awake"].filter(Boolean).join(" ");
      node.dataset.side = close && role ? (index(track) < index(track === a ? b : a) ? "left" : "right") : "";
      if (!live) this.#write(column, seconds === null ? "" : seconds.toFixed(2));
      node.setAttribute("aria-label", [`${run.label}, ${seconds === null ? "no time" : `${seconds.toFixed(3)} s`}${role ? ", in the race" : ""}.`, this.actions.about(run)].filter(Boolean).join(" "));
      node.setAttribute("aria-pressed", String(Boolean(role)));
    }
    this.#stretch(Math.min(...this.columns.filter((c) => c.seconds !== null).map((c) => c.seconds)), live);
    this.#say(null);
  }

  /** Show how many seconds each run is behind the first one now, `dt` seconds after the last picture. `behind` has one entry for each run ID. */
  live(behind, dt) {
    this.moving = true;
    const most = Math.max(0.6, ...Object.values(behind).filter((v) => v < 4));
    const f = 1 - Math.exp(-dt * 24); // The lines follow softly.
    for (const column of this.columns) {
      const v = behind[column.run.id];
      if (v === undefined) continue;
      this.#draw(column, column.long + (Math.min(1, v / most) - column.long) * f, STEP);
      if (column.chosen || column === this.held) this.#write(column, v < 0.005 ? "first" : `+${v.toFixed(2)}`); // Nobody sees the other numbers.
    }
  }

  /** Give a line its length, from 0 to 1. A change of `least` or less waits until it has grown. */
  #draw(column, long, least = 0) {
    column.long = long;
    if (Math.abs(long - column.drawn) <= least) return;
    column.drawn = long;
    column.node.style.setProperty("--long", long.toFixed(4));
  }

  #write({ value }, text) { if (value.textContent !== text) value.textContent = text; }

  /** The length of each line. One very slow run must not flatten the others, so its line may leave the drawing and fades out. */
  #stretch(least, live) {
    const over = this.columns.filter((c) => c.seconds !== null).map((c) => c.seconds - least).sort((p, q) => p - q);
    const usual = over[Math.max(0, Math.ceil(over.length * 0.8) - 1)] || 0.001;
    const most = over.at(-1) > usual * 2.2 ? usual * 1.25 : over.at(-1) || 0.001;
    for (const column of this.columns) {
      const { node, seconds } = column;
      if (!live) this.#draw(column, seconds === null ? 0 : clamp((seconds - least) / most, 0, 1));
      node.classList.toggle("far", seconds !== null && seconds - least > most * 1.001);
    }
  }

  /** One line of text over the drawing. It names the run under the finger, or the best run. */
  #say(column) {
    const { segment, armed } = this.state;
    const { best, event } = this;
    const put = (text, strong) => {
      const node = document.createElement(strong ? "b" : "span");
      node.textContent = text;
      return node;
    };
    if (column) {
      const { run, track, seconds } = column;
      const time = seconds === null ? ` has no time${segment ? " here" : ""}.` : ` took ${seconds.toFixed(3)} s${segment ? " here" : ""}.`;
      const fault = segment && track && { path: "This does not count, because the path is much shorter.", recording: "This does not count, because too little was recorded." }[event.fault(track, segment)];
      return this.note.replaceChildren(put(run.label, true), put([time, fault, this.actions.about(run)].filter(Boolean).join(" ")));
    }
    if (armed === 0) return this.note.replaceChildren(put("Choose the first car."));
    const at = best && this.columns.find((c) => c.track === best).seconds;
    this.note.replaceChildren(put(!best ? "The longer the line, the slower the run." : segment ? `${best.label} was best here with ${at.toFixed(2)} s.` : `${best.label} was the best run${unlessCones(best.run)}.`));
  }

  #listen() {
    const { plot } = this;
    const under = (e) => {
      const box = plot.getBoundingClientRect();
      return this.columns[clamp(Math.floor((e.clientX - box.left) / box.width * this.columns.length), 0, this.columns.length - 1)];
    };
    const touch = (column) => {
      if (this.held === column) return;
      this.held?.node.classList.remove("held");
      this.held = column;
      column?.node.classList.add("held");
      this.#say(column);
      this.actions.wake(column?.track ?? null);
    };
    // A finger can slide over the runs. Each one wakes in the scene, and the last one enters the race.
    plot.addEventListener("pointerdown", (e) => { plot.setPointerCapture(e.pointerId); this.pressed = true; touch(under(e)); });
    plot.addEventListener("pointermove", (e) => { if (this.pressed || e.pointerType === "mouse") touch(under(e)); });
    plot.addEventListener("pointerup", (e) => {
      const column = this.pressed ? under(e) : null;
      this.pressed = false;
      touch(null);
      if (column) this.actions.choose(column.run.id);
    });
    for (const type of ["pointercancel", "pointerleave"]) plot.addEventListener(type, () => { this.pressed = false; touch(null); });
  }
}
