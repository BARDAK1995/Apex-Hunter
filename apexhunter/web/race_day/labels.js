/** Names and numbers in the scene. They are HTML, so they stay crisp. Each one looks for a free place around its point, and a thin line joins both. */
import * as THREE from "three";

const point = new THREE.Vector3();
const STEM = 18; // Pixels between a point and its name, at least.
const WAYS = [[0, -1], [0.71, -0.71], [-0.71, -0.71], [1, 0], [-1, 0], [0.71, 0.71], [-0.71, 0.71], [0, 1]];
const FIRST = { up: 0, right: 3, left: 4, down: 7 };
const inside = (box, x, y, room) => x > box.x0 - room && x < box.x1 + room && y > box.y0 - room && y < box.y1 + room;

export class Labels {
  constructor(root) {
    this.root = root;
    this.items = new Map();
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
      node.className = "label";
      const [words, stem] = [document.createElement("span"), document.createElement("i")];
      words.className = "words";
      node.append(stem, words);
      this.root.append(node);
      item = { node, words, stem, text: "", w: 0, h: 0, at: null, spot: -1 };
      this.items.set(key, item);
    }
    const text = JSON.stringify([content, kind]);
    if (text !== item.text) {
      item.text = text;
      item.node.className = `label ${kind}`;
      item.words.replaceChildren(...content.map(({ text: t, kind: k = "" }) => {
        const span = document.createElement("span");
        span.className = k;
        span.textContent = t;
        return span;
      }));
      item.w = 0;
    }
    item.node.onclick = tap; // The keyboard. The scene takes every finger, so that a drag can begin on a name.
    Object.assign(item, { x, y, z, rank, side, far, tap, live: true });
  }

  /** The action of the name under a finger, or null. */
  under(px, py) {
    let best = null;
    for (const { box, tap, node } of this.items.values()) {
      if (!tap || !box || !node.classList.contains("on") || !inside(box, px, py, 12)) continue;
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
        item.node.classList.remove("on");
      } else if (item.live && item.leaving) {
        clearTimeout(item.leaving);
        item.leaving = null;
      }
      item.kept = item.live;
      item.live = false;
    }
  }

  /** The best place for a name, as { spot, x, y, box }, or null. `lines` are points of the drawn lines, which a name covers only when it must. */
  #find({ side, w, h, far, spot: before }, px, py, free, boxes, lines) {
    let best = null;
    for (let d = 0; d < far; d++) {
      for (let k = 0; k < WAYS.length; k++) {
        const [dx, dy] = WAYS[k];
        const long = STEM * (1 + d * 1.5);
        const x = dx * long - (dx > 0.3 ? 0 : dx < -0.3 ? w : w / 2);
        const y = dy * long - (dy > 0.3 ? 0 : dy < -0.3 ? h : h / 2);
        const box = { x0: px + x - 5, x1: px + x + w + 5, y0: py + y - 1, y1: py + y + h + 1 };
        if (box.x0 < free.left + 4 || box.x1 > free.right - 4 || box.y0 < free.top || box.y1 > free.bottom) continue;
        if (boxes.some((b) => b.x0 < box.x1 && b.x1 > box.x0 && b.y0 < box.y1 && b.y1 > box.y0)) continue;
        const spot = d * WAYS.length + k;
        let cost = d * 1.1 + (k === FIRST[side] ? 0 : 0.7) - (spot === before ? 1 : 0); // A name stays where it is, unless another place is clearly better.
        for (const f of [0.35, 0.6, 0.85]) if (boxes.some((b) => inside(b, px + dx * long * f, py + dy * long * f, 0))) cost += 0.6; // Its thin line avoids other names.
        for (const [lx, ly] of lines) if (inside(box, lx, ly, 3)) cost += 0.8;
        if (!best || cost < best.cost) best = { cost, spot, x, y, box };
      }
    }
    return best;
  }

  /** Place all labels for the camera. `free` is the part of the screen that is not covered, and `taken` holds boxes that must stay free. */
  place(camera, free, width, height, taken, lines) {
    this.restless = false;
    const boxes = [...taken];
    const list = [...this.items.values()].filter((i) => i.kept).sort((a, b) => a.rank - b.rank);
    for (const item of list) {
      if (!item.w) { item.w = item.words.offsetWidth; item.h = item.words.offsetHeight; }
      point.set(item.x, item.y, item.z).project(camera);
      const [px, py] = [(point.x + 1) / 2 * width, (1 - point.y) / 2 * height];
      const seen = point.z < 1 && px > free.left - 4 && px < free.right + 4 && py > free.top - 4 && py < free.bottom + 8;
      const found = seen ? this.#find(item, px, py, free, boxes, lines) : null;
      item.node.classList.toggle("on", !!found);
      item.box = found?.box ?? null;
      if (!found) { item.at = null; item.spot = -1; continue; }
      boxes.push(found.box);
      item.spot = found.spot;
      // A name slides to its new place beside the point.
      item.at ??= { x: found.x, y: found.y };
      for (const k of ["x", "y"]) {
        const way = found[k] - item.at[k];
        if (Math.abs(way) > 0.6) { item.at[k] += way * 0.22; this.restless = true; } else item.at[k] = found[k];
      }
      const { x, y } = item.at;
      item.node.style.transform = `translate(${px.toFixed(1)}px, ${py.toFixed(1)}px)`;
      item.words.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
      // The thin line runs from the place to the nearest point of its name.
      const [ex, ey] = [Math.min(Math.max(0, x), x + item.w), Math.min(Math.max(0, y), y + item.h)];
      item.stem.style.transform = `rotate(${Math.atan2(ey, ex).toFixed(3)}rad) translateX(4px) scaleX(${Math.max(0, Math.hypot(ex, ey) - 6).toFixed(1)})`;
    }
  }
}
