/**
 * The events, the recorded runs and the plans of the page. They live in the storage of the Claude artifact,
 * so every device of the driver shows the same.
 *
 * events/<name>                    one event without its replays
 * replays/<name, analysis, run>    the motion of one run in one analysis
 * plans/<name, run>                the plan for the run after this one
 *
 * An analysis brings its own replays, and the event is written after them. So a device never mixes two analyses,
 * also when a paste stops in the middle. A replay never changes, so the page reads it once and does not listen to it.
 */
import { sameRecording } from "../js/measure.js";

const FORMAT = 2; // RACE_DAY_FORMAT in apexhunter/server.py.
const DRAFT = "raceday_draft "; // Each draft has its own entry on the device, so two tabs do not delete each other's words.
const FRESH = { events: "waiting", plans: "waiting" }; // What the storage gave last, which is "waiting", "old", "current", "ended" or "none". The replays follow with the first event.

export function remembered(key) {
  try { return localStorage.getItem(`raceday_${key}`); } catch { return null; }
}
export function remember(key, value) {
  try { localStorage.setItem(`raceday_${key}`, value); } catch { /* The next visit starts with the default. */ }
}
export function parsed(text) {
  try { return JSON.parse(text); } catch { return null; }
}

const draftKey = ({ event, recording_key }) => `${DRAFT}${event} ${recording_key}`;
function draftsOnDevice() {
  try { return Object.keys(localStorage).filter((key) => key.startsWith(DRAFT)).map((key) => parsed(localStorage.getItem(key))).filter(Boolean); } catch { return []; }
}

/** A document ID from texts of any length and script. */
async function idOf(...texts) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(texts.join("\n")));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

export class Store {
  /** `changed` is called after every news from the storage. */
  constructor(changed) {
    this.changed = changed;
    this.storage = Promise.resolve(window.claude?.use("db")).catch(() => null); // Null where the page has no storage.
    this.events = new Map();
    this.plans = new Map();
    this.replays = new Map(); // What the page knows about each replay, as {state, motion}. The key holds the three texts of its ID.
    this.asked = ""; // The name of the event whose replays were asked for last.
    this.plansKnown = false; // Whether the storage has confirmed the plans once.
    this.link = { ...FRESH };
    this.linkEnd = ""; // Why the storage stopped answering.
    this.late = false;
    this.missing = 0; // The replays of that event that are not here yet.
    this.stops = {}; // One function for each listener, which ends it.
    this.drafts = draftsOnDevice(); // Words that are not saved yet, as {event, recording_key, place, text, from, start}. `from` is the time of the saved plan that they started from, and `start` is the text that stood in the field before.
    this.writes = new Map(); // The last write of each document. The next one waits for it, because two at once can arrive in the wrong order.
  }

  async start() {
    this.#wait();
    if (await this.storage) return this.connect();
    this.link.events = "none";
    this.changed();
  }

  /** Say after 10 s without an answer that the connection is slow. */
  #wait() {
    clearTimeout(this.timer);
    this.late = false;
    this.timer = setTimeout(() => { this.late = true; this.changed(); }, 10000);
  }

  async connect() {
    for (const [key, { state }] of this.replays) if (state === "ended") this.replays.delete(key); // The page asks for them again.
    await this.#listen("events");
    await this.#listen("plans");
    this.changed();
  }

  async #listen(name) {
    const db = await this.storage;
    this.stops[name]?.();
    this.link[name] = "waiting";
    this.stops[name] = db.collection(name).onSnapshot((found) => {
      const saved = found.metadata.fromCache; // The storage has not confirmed it.
      if (saved && found.empty && this.link[name] === "waiting") return; // It does not know yet whether there is something.
      this.link[name] = saved ? "old" : "current";
      this.plansKnown ||= this.link.plans === "current";
      if (!(saved && found.empty)) this[name] = new Map(found.docs.map((d) => [d.id, d.data()]));
      this.changed();
    }, (error) => {
      this.link[name] = "ended";
      this.linkEnd = error.message;
      this.changed();
    });
  }

  /** What the page knows about a replay. The first question for it goes to the storage. */
  #replay(...texts) {
    const key = texts.join("\n");
    if (!this.replays.has(key)) {
      const replay = { state: "waiting", motion: null };
      this.replays.set(key, replay);
      this.#wait();
      this.#read(replay, texts);
    }
    return this.replays.get(key);
  }

  /** Read a replay once. A copy that the device kept from an earlier visit is as good as a new one. */
  async #read(replay, texts) {
    let stop;
    try {
      const [db, id] = await Promise.all([this.storage, idOf(...texts)]);
      replay.motion = await new Promise((here, failed) => {
        stop = db.collection("replays").doc(id).onSnapshot((found) => {
          if (found.exists) return here(found.data());
          if (found.metadata.fromCache || replay.state === "absent") return;
          replay.state = "absent"; // It can still come, for example from a paste on another device.
          this.changed();
        }, failed);
      });
      replay.state = "current";
    } catch (error) {
      replay.state = "ended";
      this.linkEnd = error.message;
    }
    stop?.();
    this.changed();
  }

  /** What the driver must know about the connection. It is empty while the page is up to date. */
  get linkText() {
    const states = Object.values(this.link);
    if (states.includes("none")) return "This page keeps its events in a Claude artifact. Sign in to Claude to see them.";
    if (states.includes("ended")) return `The page is no longer up to date. ${this.linkEnd}`;
    if (states.includes("waiting")) return this.late ? "The connection is slow. Not everything is here yet." : "";
    if (this.missing) return `A new copy of ${this.asked} is not complete yet. ${this.missing} of its runs ${this.missing === 1 ? "is" : "are"} missing.`;
    return !navigator.onLine || states.includes("old") ? "There is no connection now, so a newer run or plan may be missing." : "";
  }

  get ended() { return Object.values(this.link).includes("ended"); }

  // ---------- Events and runs ----------
  /** The events as [ID, event], the newest first. Two events of one day follow the time of their analysis. */
  get list() { return this.#sorted((event) => event.race_day === FORMAT); }

  /** The events that another version of the page stored. This one cannot show them. */
  get strange() { return this.#sorted((event) => event.race_day !== FORMAT); }

  #sorted(wanted) {
    const when = ({ date, generated_iso }) => `${date} ${generated_iso}`;
    return [...this.events].filter(([, event]) => wanted(event)).sort(([, a], [, b]) => (when(a) < when(b) ? 1 : -1));
  }

  /** The replays of an event as {run ID: replay}. Without an event nothing is missing. */
  motion(event) {
    const runs = event ? event.runs.filter((run) => event.replays.includes(run.id)) : [];
    const known = runs.map((run) => [run.id, this.#replay(event.name, event.generated_iso, run.recording_key)]);
    const here = known.filter(([, { motion }]) => motion);
    this.asked = event?.name ?? "";
    this.missing = known.length - here.length;
    this.link.replays = ["ended", "waiting"].find((state) => known.some(([, replay]) => replay.state === state)) ?? "current";
    return Object.fromEntries(here.map(([id, { motion }]) => [id, motion]));
  }

  /** Do something with a document after everything that was asked of it before. */
  #inTurn(document, work) {
    const next = (this.writes.get(document) ?? Promise.resolve()).then(work);
    this.writes.set(document, next.catch(() => {}));
    return next;
  }

  /** Keep a copy from the app. `say` tells the driver how it goes. The answer is the ID of the event, or null. */
  async take(copy, say) {
    if (!copy?.race_day) return say("This is not a copy from Apex Hunter. Select Copy for race day in its Next run tab first."), null;
    if (copy.race_day !== FORMAT) return say("This copy comes from another version of Apex Hunter. The page and the app must have the same version."), null;
    const db = await this.storage;
    if (!db) return say("The page has no storage here, so it cannot keep the event."), null;
    const id = await idOf(copy.name);
    try {
      await this.#inTurn(id, () => this.#keep(db, id, copy, say));
    } catch (error) {
      return say(`The event was not saved. ${error.message}`), null;
    }
    return id;
  }

  async #keep(db, id, { replays, ...rest }, say) {
    const event = { ...rest, replays: Object.keys(replays) };
    const { name, generated_iso } = event;
    for (const [i, runId] of event.replays.entries()) {
      say(`Saving run ${i + 1} of ${event.replays.length}.`);
      const texts = [name, generated_iso, event.runs.find((r) => r.id === runId).recording_key];
      const motion = { event: name, generated_iso, run: texts[2], ...replays[runId] };
      await db.collection("replays").doc(await idOf(...texts)).set(motion);
      this.replays.set(texts.join("\n"), { state: "current", motion }); // The page need not read back what it wrote.
    }
    const replaced = this.events.get(id);
    await db.collection("events").doc(id).set(event);
    this.events.set(id, event);
    say(`${name} is here with ${event.runs.length} ${event.runs.length === 1 ? "run" : "runs"}.`);
    // The replays of the replaced analysis can go, and also what a stopped paste left before it. Newer ones can belong to a paste on another device.
    // It waits for its turn, because the older analysis can come back with the next paste. What stays after a fault goes with the next copy.
    if (replaced) this.#inTurn(id, () => this.#clear(db, name, ["generated_iso", "!=", this.events.get(id)?.generated_iso ?? ""], ["generated_iso", "<=", replaced.generated_iso])).catch(() => {});
  }

  /** Delete the replays of an event that fit every filter. One answer can hold only a part of them, so it asks until an answer brings nothing new. */
  async #clear(db, name, ...filters) {
    const replays = db.collection("replays");
    const unwanted = filters.reduce((query, filter) => query.where(...filter), replays.where("event", "==", name));
    const gone = new Set();
    let left;
    do {
      left = (await unwanted.get()).docs.map((doc) => doc.id).filter((id) => !gone.has(id));
      for (const id of left) { await replays.doc(id).delete(); gone.add(id); }
    } while (left.length);
  }

  /** Remove an event with its replays and plans. A copy that is pasted meanwhile waits until everything is gone. */
  async remove(id, say) {
    const db = await this.storage;
    await this.#inTurn(id, () => this.#forget(db, id, say));
  }

  async #forget(db, id, say) {
    const { name } = this.events.get(id);
    try {
      await db.collection("events").doc(id).delete();
    } catch (error) {
      return say(`The event was not removed. ${error.message}`);
    }
    this.events.delete(id);
    for (const draft of this.drafts.filter((d) => d.event === id)) this.drop(draft);
    this.changed();
    try {
      for (const [plan, { event }] of [...this.plans]) if (event === name) await db.collection("plans").doc(plan).delete();
      await this.#clear(db, name);
      say(`${name} is removed. The app still has it.`);
    } catch (error) {
      say(`${name} is removed, but some of its data are still stored. ${error.message}`);
    }
  }

  // ---------- Plans ----------
  /** The latest words for the run after this one. They come from this page or from the app. */
  planAfter(event, run, words) {
    const own = [...this.plans.values()].filter((p) => p.event === event.name && sameRecording({ recording_key: p.after }, [run]));
    const app = event.briefs[run.id].plan;
    if (app) own.push({ text: app.text, saved_at: app.saved_at, place: app.segment_ids.length ? words.stretchName(app) : "" });
    const latest = own.sort((a, b) => Date.parse(b.saved_at) - Date.parse(a.saved_at))[0];
    return latest?.text ? latest : null;
  }

  draftOf(id, run) {
    return this.drafts.find((d) => d.event === id && sameRecording(d, [run]));
  }

  /**
   * Keep words that are not saved. A phone can load the page again at any time, so they also stay on the device. They keep the stretch that they were written for,
   * because a new copy can move the stretch to fix.
   */
  write({ id, run, place, from, start }, text) {
    let draft = this.draftOf(id, run);
    if (text === start) { if (draft) this.drop(draft); return; } // Words that say the same as before need no draft.
    if (!draft) this.drafts.push(draft = { event: id, recording_key: run.recording_key, place, from, start });
    draft.text = text;
    try { localStorage.setItem(draftKey(draft), JSON.stringify(draft)); } catch { /* The words stay on the page. */ }
  }

  drop(draft) {
    this.drafts = this.drafts.filter((d) => d !== draft);
    try { localStorage.removeItem(draftKey(draft)); } catch { /* There is no entry. */ }
  }

  /** Save the plan after a run. An empty text clears it. The answer is the saved plan, and a refused write throws. */
  async savePlan(event, run, text, place, replaced) {
    // The clocks of two devices can differ. The driver saw the plan that this one replaces, so this one is the later.
    const saved_at = new Date(Math.max(Date.now(), (Date.parse(replaced?.saved_at) || 0) + 1)).toISOString();
    const plan = { event: event.name, after: run.recording_key, text, place, saved_at };
    const db = await this.storage;
    const id = await idOf(plan.event, plan.after);
    await this.#inTurn(id, () => db.collection("plans").doc(id).set(plan));
    this.plans.set(id, plan);
    return plan;
  }
}
