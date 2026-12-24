/**
 * The time of day. The button in the header shows where the sun stands, and a tap on it opens the path of the sun.
 * The path is a cosine from high in the day over the horizon at the sunset to the night under it. The style sheet puts everything at its place,
 * so it gets one number, the hour.
 */
import { give } from "./look.js";

const NAMES = [[0, "Day"], [0.25, "Late sun"], [0.5, "Sunset"], [0.75, "Dusk"], [1, "Night"]];
const NEAR = 0.035; // A finger that comes this near to a name gets its exact hour.
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

/** The name of an hour, or the two names around it. */
function nameOf(hour) {
  const name = NAMES.find(([at]) => Math.abs(at - hour) < 0.015);
  const i = NAMES.findLastIndex(([at]) => at <= hour);
  return name ? name[1] : `Between ${NAMES[i][1]} and ${NAMES[i + 1][1]}`;
}

export class Hours {
  /** `move` takes a new hour, and `turned` hears that the path opens or closes. */
  constructor(button, root, { move, turned }) {
    this.button = button;
    this.root = root;
    this.path = root.querySelector("[role=slider]");
    this.sun = root.querySelector("i"); // Only the sun gets the hour, because the names on the path do not move with it.
    this.actions = { move, turned };
    this.hour = 0.5; // Where the sun is or goes to.
    this.held = false; // Whether a finger moves the sun.
    this.path.append(...NAMES.map(([at, name]) => {
      const node = document.createElement("span");
      node.textContent = name;
      node.dataset.at = at;
      node.style.setProperty("--at", at);
      node.style.setProperty("--aside", at < 0.5 ? 1 : -1);
      return node;
    }));
    this.#listen();
  }

  get open() { return !this.root.hidden; }

  /** Open or close the path. */
  turn(on) {
    if (on === this.open) return;
    this.root.hidden = !on;
    this.button.setAttribute("aria-expanded", String(on));
    if (on) this.path.focus({ preventScroll: true });
    this.actions.turned();
  }

  /** Show the light of `shown` on its way to `hour`. A screen reader gets the goal at once. */
  draw(shown, hour) {
    for (const node of [this.button, this.sun]) give(node, "--hour", shown.toFixed(4));
    this.hour = hour;
    this.path.setAttribute("aria-valuenow", Math.round(hour * 100));
    this.path.setAttribute("aria-valuetext", nameOf(hour));
  }

  #listen() {
    const { path } = this;
    const go = (hour) => this.actions.move(this.hour = Math.round(clamp(hour, 0, 1) * 1000) / 1000); // Two fast keys can come before the next picture, and each one counts.
    let start = null;
    path.addEventListener("pointerdown", (e) => {
      if (start) return; // The sun belongs to the first finger until it leaves.
      path.setPointerCapture(e.pointerId);
      const { left, width } = path.getBoundingClientRect();
      const at = (x) => { const hour = (x - left) / width; return NAMES.find(([name]) => Math.abs(name - hour) < NEAR)?.[0] ?? hour; };
      start = { finger: e.pointerId, x: e.clientX, at };
      go(Number(e.target.dataset.at ?? at(e.clientX))); // A tap on a name goes to its hour.
    });
    path.addEventListener("pointermove", (e) => {
      if (e.pointerId !== start?.finger) return;
      this.held ||= Math.abs(e.clientX - start.x) > 4;
      if (this.held) go(start.at(e.clientX));
    });
    for (const type of ["pointerup", "pointercancel"]) path.addEventListener(type, (e) => { if (e.pointerId === start?.finger) { start = null; this.held = false; } });
    path.addEventListener("keydown", (e) => {
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      const { hour } = this;
      const to = {
        ArrowRight: hour + 0.02, ArrowUp: hour + 0.02, ArrowLeft: hour - 0.02, ArrowDown: hour - 0.02, Home: 0, End: 1,
        PageUp: NAMES.find(([at]) => at > hour)?.[0] ?? 1, PageDown: NAMES.findLast(([at]) => at < hour)?.[0] ?? 0,
      }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      e.stopPropagation(); // The arrow keys of the page move the race.
      go(to);
    });
  }
}
