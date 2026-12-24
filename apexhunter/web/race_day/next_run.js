/** The brief for the next run. The words come from brief.js, and this module sets them on the page and takes the plan of the driver. */
import { wording } from "../js/brief.js";
import { sameRecording } from "../js/measure.js";
import { joined } from "./look.js";

function el(tag, className, ...content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...content.filter((c) => c !== null && c !== undefined && c !== "" && c !== false).map((c) => (typeof c === "string" ? joined(c) : c)));
  return node;
}

function button(text, className, action) {
  const node = el("button", className, text);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

export class NextRun {
  /** `play` and `corner` get the IDs of runs. `writing` is called when the driver begins or ends to write a plan. */
  constructor(root, store, { play, corner, writing }) {
    this.body = root.querySelector(".body");
    this.store = store;
    this.actions = { play, corner, writing };
    this.said = null; // What the last save of a plan gave, as { recording_key, text }.
    this.form = null; // The field for a plan. It stays the same while the driver writes, whatever comes from the storage.
    this.quote = null; // The saved plan, or the words that it is not here yet, as { signature, node }.
    this.shown = []; // The signature and the node of every part, so that a part changes only when its words do.
  }

  /** Show the brief after a run. `id` is the document of the event. */
  show(id, event, run, metric) {
    const other = this.id !== id || !this.run || !sameRecording(this.run, [run]);
    if (other) this.form = null;
    Object.assign(this, { id, event, run, metric, words: wording(event.raw, metric) });
    this.render();
    if (other) this.body.scrollTop = 0;
  }

  /** Leave the brief. Words that are not saved stay as a draft. */
  close() {
    const { form } = this;
    this.form = null;
    if (form?.typed) this.actions.writing();
  }

  /** Whether the driver changes a plan now. */
  get writing() { return Boolean(this.form?.typed); }

  /** Another event is open now, so the words of this one go. */
  clear() {
    this.form = null;
    this.run = null;
    this.shown = [];
    this.body.replaceChildren();
  }

  render() {
    const { event, run, words } = this;
    const brief = event.raw.briefs[run.id];
    const track = event.track(run.id);
    const target = brief.target && event.track(brief.target.run_id);
    const parts = [];
    const add = (signature, make) => parts.push({ signature: JSON.stringify([event.serial, run.id, signature]), make });
    const card = (text, kind, stretch) => add([kind, text], () => {
      const { tag, call, measure, lines } = text;
      const node = el("section", kind, el("p", "tag", tag), el("h3", "", [call, measure].filter(Boolean).join(" ")), el("div", "lines", ...lines.map((l) => el("p", "", l))));
      if (stretch && track && target) node.append(button("Play this stretch", "play", () => this.actions.play(track.id, target.id, stretch.segment_ids)));
      return node;
    });
    const head = words.head(brief);
    add(head, () => el("header", "", el("h2", "", head.title), head.note && el("p", "quiet", head.note)));
    const before = this.#before(brief);
    if (before) card(before, "outcome");
    if (brief.target) card(words.stretch(brief, "fix"), "fix", brief.fix);
    else card(words.beat(brief), "fix");
    const place = parts.length;
    if (brief.target) {
      card(words.stretch(brief, "keep"), "keep", brief.keep);
      card(words.beat(brief), "beat");
    }
    for (const check of words.checks(brief)) add(check, () => el("section", "check", el("p", "", check.text), el("p", "", `${check.cones.join(", ")}. Settle this in Apex Hunter, because the cone count changes the ranking.`)));
    if (track && event.raw.best_sections) add(["best", this.metric], () => this.#best(track));
    const nodes = parts.map(({ signature, make }) => this.shown.find((s) => s.signature === signature) ?? { signature, node: make() });
    nodes.splice(place, 0, { node: this.#plan(brief) });
    // The nodes that stay are not moved, because a field that moves loses its cursor.
    for (const node of [...this.body.children]) if (!nodes.some((n) => n.node === node)) node.remove();
    nodes.forEach(({ node }, i) => { if (this.body.children[i] !== node) this.body.insertBefore(node, this.body.children[i] ?? null); });
    this.shown = nodes;
  }

  /** The plan for this run and what the copy measured for it. The copy may have measured another stretch than the plan names. */
  #before({ outcome }) {
    const { event, run, words, store } = this;
    const previous = event.raw.runs[event.raw.runs.indexOf(run) - 1];
    const plan = previous && store.planAfter(event.raw, previous, words);
    const measured = outcome?.segment_ids.length ? words.stretchName(outcome) : "";
    const planned = plan?.place === measured;
    const found = outcome && words.outcome({ ...outcome, text: planned ? plan.text : null });
    if (!plan || (planned && found)) return found ? { measure: "", ...found } : null;
    return { tag: `Last plan${plan.place && ` for ${plan.place}`}`, call: `“${plan.text}”`, measure: "", lines: found ? [found.call, ...found.lines] : [] };
  }

  /** The plan of the driver. A saved one is a quote, and words that are not saved yet stand in the field. */
  #plan(brief) {
    const { id, event, run, words, store } = this;
    const plan = store.planAfter(event.raw, run, words);
    const draft = store.draftOf(id, run);
    const said = this.said && sameRecording(this.said, [run]) ? this.said.text : "";
    const quote = (signature, make) => {
      this.form = null;
      if (this.quote?.signature !== signature) this.quote = { signature, node: make() };
      return this.quote.node;
    };
    if (!plan && !draft && !store.plansKnown) return quote("none", () => el("section", "plan", el("p", "", "Your plans are not here yet."))); // A new plan could replace one that another device saved.
    if (plan && !draft && !this.writing) {
      const node = quote(JSON.stringify([id, run.recording_key, plan]), () => el("section", "plan", el("p", "tag", `Plan${plan.place && ` for ${plan.place}`}`), el("blockquote", "", plan.text),
        el("div", "row", button("Change", "quiet", () => this.#change(plan)), button("Clear", "quiet", () => this.#save("", plan.place, plan))), el("p", "said")));
      node.lastElementChild.textContent = said;
      return node;
    }
    const suggestion = { place: brief.fix ? words.stretchName(brief.fix) : "", start: brief.fix ? words.action(brief.fix) : "" };
    const kept = this.form && (this.writing || document.activeElement === this.form.field || (this.form.place === suggestion.place && this.form.start === suggestion.start));
    if (!kept) this.form = this.#field(draft ? { ...draft } : { ...suggestion, from: null });
    const { form } = this;
    form.said.textContent = said;
    // Another device can save a plan while these words wait here. The driver sees both and decides.
    const newer = plan && plan.saved_at !== form.from ? plan : null;
    form.newer.hidden = !newer;
    form.newer.replaceChildren(...(newer ? [el("p", "", `A plan was saved since then. “${newer.text}”`), button("Keep that plan", "quiet", () => this.#forget())] : []));
    form.plan = plan;
    return form.node;
  }

  /** A field with its words. `start` is the text for which no draft is needed, and `from` is the time of the plan that the words started from. */
  #field({ place, from, start, text = start }) {
    const { id, run } = this;
    const field = el("textarea");
    Object.assign(field, { id: "planText", rows: 2, maxLength: 240, value: text });
    const label = el("label", "", `Plan for ${place || "the next run"}`);
    label.htmlFor = field.id;
    const [newer, said] = [el("div", "newer"), el("p", "said")];
    said.setAttribute("role", "status");
    const form = { field, newer, said, place, from, start, typed: false, node: el("form", "plan", label, newer, field, el("div", "row", el("button", "save", "Save plan")), said) };
    field.addEventListener("input", () => {
      this.store.write({ id, run, place, from: form.from, start }, field.value);
      form.typed = true;
      this.actions.writing();
    });
    form.node.addEventListener("submit", (e) => { e.preventDefault(); this.#save(field.value.trim(), place, form.plan); });
    return form;
  }

  #change(plan) {
    this.form = this.#field({ place: plan.place, from: plan.saved_at, start: plan.text });
    this.form.typed = true;
    this.actions.writing();
    this.render();
    this.form.field.focus();
  }

  /** Give up the words in the field. */
  #forget() {
    const draft = this.store.draftOf(this.id, this.run);
    if (draft) this.store.drop(draft);
    this.close();
    this.render();
  }

  async #save(text, place, replaced) {
    const { id, event, run, store } = this;
    const say = (words) => { this.said = { ...run, text: words }; if (this.run) this.render(); };
    say("Saving.");
    let plan;
    try {
      plan = await store.savePlan(event.raw, run, text, place, replaced);
    } catch (error) {
      return say(`The plan after ${run.label} was not ${text ? "saved" : "cleared"}. ${error.message}`);
    }
    const draft = store.draftOf(id, run);
    const here = this.run && sameRecording(this.run, [run]) ? this.form : null;
    if ((draft?.text ?? here?.field.value ?? "").trim() !== text) { // Words that the driver typed since then stay, and they start from the plan that is saved now.
      if (draft) draft.from = plan.saved_at;
      if (here) here.from = plan.saved_at;
    } else {
      if (draft) store.drop(draft);
      if (here) this.close();
    }
    say("");
  }

  /** What the best sections of all runs add up to, and where this run is far from them. */
  #best(track) {
    const { event, words } = this;
    const { best_sections: best } = event.raw;
    const rows = event.segments.map((g) => {
      const holder = event.bestIn(g);
      const [mine, least] = [event.split(track, g), holder && event.split(holder, g)];
      return { g, holder, fault: event.fault(track, g), over: mine === null || !holder || event.fault(track, g) ? null : mine - least };
    });
    const most = Math.max(0.05, ...rows.map((r) => r.over ?? 0));
    const list = el("div", "best");
    for (const { g, holder, fault, over } of rows) {
      if (!holder) continue;
      const bar = el("i");
      bar.style.setProperty("--long", (Math.max(0, over ?? 0) / most).toFixed(3));
      const row = button("", "", () => this.actions.corner(g.id, track.id, holder.id));
      row.append(el("span", "name", words.nameOf(g)), el("span", "holder", holder === track ? "This run" : holder.label), bar,
        el("span", "over", holder === track ? "best" : fault ? "does not count" : over === null ? "" : `${over.toFixed(2)} s`));
      list.append(row);
    }
    return el("section", "sections", el("p", "tag", "Best sections"),
      el("h3", "", `The best sections of all runs add up to ${best.time_s.toFixed(3)} s.`),
      el("div", "lines", el("p", "", `Each line shows how much slower ${track.label} was than the best run in that section. Tap one to race it.`),
        rows.some((r) => r.fault) && el("p", "", "A section does not count where the path was much shorter or too little was recorded.")), list);
  }
}
