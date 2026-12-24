/** The one place of the page that speaks. New words come in while the old ones leave, and an amount counts up to its value. */
import { joined } from "./look.js";

const [OUT_MS, IN_MS, COUNT_MS] = [120, 250, 480];

export class Headline {
  /** `spoken` holds the same words for a screen reader, which gets each sentence once and not every step of an amount that counts up. */
  constructor(root, spoken, calm) {
    this.root = root;
    this.spoken = spoken;
    this.calm = calm;
    this.key = null;
  }

  /**
   * Say something. Nothing happens when `key` is the one of the present words, so `words` is a function that gives them only when they are needed.
   * It returns { title, more, action }. A part of the title is a text, or { value, digits, kind } for an amount in seconds. `action` is a button { text, run } or null.
   * The answer is true when the words changed.
   */
  say({ key, words = () => ({}) }) {
    if (key === this.key) return false;
    const { title = [], more = [], action = null } = words();
    const { root } = this;
    const old = this.key === null || this.calm.matches ? null : root.cloneNode(true);
    this.key = key;
    const [head, lines, button] = ["h1", ".more", ".play"].map((s) => root.querySelector(s));
    const amounts = [];
    head.replaceChildren(...title.map((part) => {
      if (typeof part === "string") return joined(part);
      const node = document.createElement("span");
      node.className = part.kind;
      node.textContent = `${part.value.toFixed(part.digits)}\xa0s`;
      amounts.push({ node, ...part });
      return node;
    }));
    lines.replaceChildren(...more.map((text) => { const p = document.createElement("p"); p.textContent = joined(text); return p; }));
    button.hidden = !action;
    if (action) { button.lastElementChild.textContent = joined(action.text); button.onclick = action.run; }
    this.spoken.textContent = [head.textContent, ...more].filter(Boolean).join(". ");
    if (!old) return true;
    old.inert = true;
    old.classList.add("old");
    root.after(old);
    old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: OUT_MS, fill: "forwards" }).finished.then(() => old.remove());
    root.animate([{ opacity: 0 }, { opacity: 1 }], { duration: IN_MS, delay: OUT_MS * 0.7, fill: "backwards", easing: "ease-out" });
    amounts.forEach((a) => this.#count(a, key));
    return true;
  }

  #count({ node, value, digits }, key) {
    const start = performance.now();
    let shown = "";
    const step = (now) => {
      if (this.key !== key) return;
      const f = Math.min(1, (now - start) / COUNT_MS);
      const text = `${(value * (1 - (1 - f) ** 3)).toFixed(digits)}\xa0s`;
      if (text !== shown) node.textContent = shown = text;
      if (f < 1) requestAnimationFrame(step);
    };
    step(start);
  }
}
