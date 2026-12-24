/** Names and numbers in the scene. They are HTML, so they stay crisp. Each one looks for a free place around its point, and a thin line joins both. */
import * as THREE from "three";

const point = new THREE.Vector3();
const STEM = 18; // Pixels between a point and its name, at least.
const WAYS = [[0, -1], [0.71, -0.71], [-0.71, -0.71], [1, 0], [-1, 0], [0.71, 0.71], [-0.71, 0.71], [0, 1]];
const FIRST = { up: 0, right: 3, left: 4, down: 7 };
const ALONG = [0.35, 0.6, 0.85]; // The places on a thin line that must not lie on another name.
const inside = (box, x, y, room) => x > box.x0 - room && x < box.x1 + room && y > box.y0 - room && y < box.y1 + room;
const alike = (one, other) => one.length === other.length && one.every(({ text, kind }, i) => text === other[i].text && kind === other[i].kind);

export class Labels {
  constructor(root) {
    this.root = root;
    this.items = new Map();
    this.drawn = { line: null, seen: [], places: [] }; // The drawn line on the screen, with what it was made from.
  }

  /**
   * Show a label for a place in the scene. `content` is a list of { text, kind }, and each part becomes one span.
   * `rank` says who gets the room first. `side` is "up", "down", "left" or "right" and says where the name stands when there is room.
   */
  put(key, { x, y = 0, z, content, rank = 5, tap = null, kind = "", side = "up", far = 4 }) {
    let item = this.items.get(key);
    if (!item) {
      const node = document.createElement(tap ? "button" : "div");
      if (tap) node.type = "button";
      const [words, stem] = [document.createElement("span"), document.createElement("i")];
      words.className = "words";
      node.append(stem, words);
      this.root.append(node);
      item = { node, words, stem, content: null, kind, tap: null, on: false, w: 0, h: 0, at: null, spot: -1, box: { x0: 0, x1: 0, y0: 0, y1: 0 }, shown: {} };
      this.items.set(key, item);
    }
    if (!item.content || kind !== item.kind || !alike(content, item.content)) {
      item.node.className = `label ${kind}${item.on ? " on" : ""}`;
      item.words.replaceChildren(...content.map(({ text, kind: k = "" }) => {
        const span = document.createElement("span");
        span.className = k;
        span.textContent = text;
        return span;
      }));
      item.w = 0;
    }
    if (tap !== item.tap) item.node.onclick = tap; // The keyboard. The scene takes every finger, so that a drag can begin on a name.
    Object.assign(item, { x, y, z, content, kind, rank, side, far, tap, live: true });
  }

  /** The action of the name under a finger, or null. */
  under(px, py) {
    let best = null;
    for (const { box, tap, on } of this.items.values()) {
      if (!tap || !on || !inside(box, px, py, 12)) continue;
      const d = Math.abs((box.y0 + box.y1) / 2 - py);
      if (!best || d < best.d) best = { d, tap };
    }
    return best?.tap ?? null;
  }

  /** Forget the labels that were not put again since the last call. */
  sweep() {
    for (const [key, item] of this.items) {
      if (!item.live && !item.leaving) {
        item.leaving = setTimeout(() => { item.node.remove(); if (this.items.get(key) === item) this.items.delete(key); }, 260);
        this.#turn(item, false);
      } else if (item.live && item.leaving) {
        clearTimeout(item.leaving);
        item.leaving = null;
      }
      item.kept = item.live;
      item.live = false;
    }
  }

  /** Let a name appear or go. */
  #turn(item, on) {
    if (on === item.on) return;
    item.on = on;
    item.node.classList.toggle("on", on);
  }

  /** The places of `line` on the screen, as x and y in turn. They are found again only when the line, the camera or the window is another one. */
  #onScreen(line, camera, width, height) {
    const { drawn } = this;
    const seen = [width, height, ...camera.matrixWorldInverse.elements, ...camera.projectionMatrix.elements];
    if (line === drawn.line && seen.every((v, i) => v === drawn.seen[i])) return drawn.places;
    const places = [];
    for (const { x, z } of line) {
      point.set(x, 0, z).project(camera);
      if (point.z < 1) places.push((point.x + 1) / 2 * width, (1 - point.y) / 2 * height);
    }
    this.drawn = { line, seen, places };
    return places;
  }

  /** Give a name its best place, as its spot and its box. The answer is the goal { x, y } beside the point, or null when no place is free. `places` are points of the drawn line, which a name covers only when it must. */
  #find(item, px, py, free, boxes, places) {
    const { side, w, h, far, spot: before, box } = item;
    let [least, goal] = [Infinity, null];
    for (let d = 0; d < far; d++) {
      const long = STEM * (1 + d * 1.5);
      for (let k = 0; k < WAYS.length; k++) {
        const spot = d * WAYS.length + k;
        let cost = d * 1.1 + (k === FIRST[side] ? 0 : 0.7) - (spot === before ? 1 : 0); // A name stays where it is, unless another place is clearly better.
        if (cost >= least) continue; // Everything that follows only adds to the cost.
        const [dx, dy] = WAYS[k];
        const x = dx * long - (dx > 0.3 ? 0 : dx < -0.3 ? w : w / 2);
        const y = dy * long - (dy > 0.3 ? 0 : dy < -0.3 ? h : h / 2);
        const [x0, x1, y0, y1] = [px + x - 5, px + x + w + 5, py + y - 1, py + y + h + 1];
        if (x0 < free.left + 4 || x1 > free.right - 4 || y0 < free.top || y1 > free.bottom) continue;
        if (boxes.some((b) => b.x0 < x1 && b.x1 > x0 && b.y0 < y1 && b.y1 > y0)) continue;
        for (const f of ALONG) if (boxes.some((b) => inside(b, px + dx * long * f, py + dy * long * f, 0))) cost += 0.6; // Its thin line avoids other names.
        for (let i = 0; i < places.length && cost < least; i += 2) if (places[i] > x0 - 3 && places[i] < x1 + 3 && places[i + 1] > y0 - 3 && places[i + 1] < y1 + 3) cost += 0.8;
        if (cost < least) { least = cost; goal = { x, y }; item.spot = spot; Object.assign(box, { x0, x1, y0, y1 }); }
      }
    }
    return goal;
  }

  /** Place all labels for the camera. `free` is the part of the screen that is not covered, `taken` holds boxes that must stay free, and `line` holds places of the drawn line as { x, z }. */
  place(camera, free, width, height, taken, line) {
    this.restless = false;
    const places = this.#onScreen(line, camera, width, height);
    const boxes = [...taken];
    const list = [...this.items.values()].filter((i) => i.kept).sort((a, b) => a.rank - b.rank);
    for (const item of list) if (!item.w) { item.w = item.words.offsetWidth; item.h = item.words.offsetHeight; } // All new names are measured before a name is moved, so the browser lays them out once.
    for (const item of list) {
      point.set(item.x, item.y, item.z).project(camera);
      const [px, py] = [(point.x + 1) / 2 * width, (1 - point.y) / 2 * height];
      const seen = point.z < 1 && px > free.left - 4 && px < free.right + 4 && py > free.top - 4 && py < free.bottom + 8;
      const goal = seen ? this.#find(item, px, py, free, boxes, places) : null;
      this.#turn(item, Boolean(goal));
      if (!goal) { item.at = null; item.spot = -1; continue; }
      boxes.push(item.box);
      // A name slides to its new place beside the point.
      const at = item.at ??= { ...goal };
      for (const k of ["x", "y"]) {
        const way = goal[k] - at[k];
        if (Math.abs(way) > 0.6) { at[k] += way * 0.22; this.restless = true; } else at[k] = goal[k];
      }
      this.#move(item, px, py);
    }
  }

  /** Move a name and its thin line on the page. Only a part that has another place now is written. */
  #move({ node, words, stem, at: { x, y }, w, h, shown }, px, py) {
    if (px !== shown.px || py !== shown.py) node.style.transform = `translate(${px.toFixed(1)}px, ${py.toFixed(1)}px)`;
    if (x !== shown.x || y !== shown.y || w !== shown.w || h !== shown.h) {
      words.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
      // The thin line runs from the place to the nearest point of its name.
      const [ex, ey] = [Math.min(Math.max(0, x), x + w), Math.min(Math.max(0, y), y + h)];
      stem.style.transform = `rotate(${Math.atan2(ey, ex).toFixed(3)}rad) translateX(4px) scaleX(${Math.max(0, Math.hypot(ex, ey) - 6).toFixed(1)})`;
    }
    Object.assign(shown, { px, py, x, y, w, h });
  }
}
