/**
 * Next run tab. It shows the brief of Run A, which is one run to beat, one stretch to fix,
 * one stretch to keep, the driver's plan and the result of the last plan.
 * apexhunter/next_run.py describes the brief, and brief.js holds its words.
 */
import {
  apiFetch,
  bus,
  esc,
  getRunA,
  getRunB,
  getRunSummary,
  hasLocalClip,
  isMetric,
  reloadEvent,
  sampleAtDist,
  setRuns,
  setView,
  setZoomRange,
  showToast,
  state,
  videoLocationAtRunTime,
} from "./store.js";
import { courseRatio, drawCourse, marked, wording } from "./brief.js";
import { sameRecording } from "./measure.js";
import { ghostRace, pausePlayback, playSighting, replaySegment } from "./video_deck.js";
import { saveEntry } from "./paddock_view.js";

let panel;
let slots; // One box per card.
let cards = []; // The HTML in each box.
let shown = {}; // One object per bundle and run shown. A reply that belongs to an older object is dropped.
const drafts = new Set(); // Plans that the driver has not saved yet, at most one for each run.

// ---------- Cards ----------
function words() {
  return wording(state.bundle, isMetric());
}

function paragraphs(lines) {
  return lines.filter(Boolean).map((line) => `<p>${esc(line)}</p>`).join("");
}

function card(kind, { tag, call, measure, lines }, body = "") {
  return `
    <section class="nr-card nr-${kind}">
      <div class="nr-tag">${esc(tag)}</div>
      <h2>${esc([call, measure].filter(Boolean).join(" "))}</h2>
      ${paragraphs(lines)}${body}
    </section>`;
}

function headLine(brief) {
  const { title, note } = words().head(brief);
  return `<header class="nr-head"><h1>${esc(title)}</h1><p>${esc(note)}</p>${state.offline ? "" : `
    <button type="button" class="btn btn-secondary" data-act="copy" title="Copy this event for the race-day page, then paste it there">Copy for race day</button>`}</header>`;
}

function stretchCard(brief, kind) {
  return card(kind, words().stretch(brief, kind), brief[kind] ? `
    <div class="nr-actions"><button type="button" class="btn ${kind === "fix" ? "btn-primary" : "btn-secondary"}" data-act="watch" data-stretch="${kind}">▶ Watch it</button></div>` : "");
}

/** The flagged cones of one run, their clips and the form that settles them. */
function coneCheck({ run, text, cones: names }) {
  const cones = run.open_cones.map((cue, i) => ({ i, name: names[i], filmed: hasLocalClip(cue.relpath) }));
  const filmed = cones.filter((c) => c.filmed);
  const unseen = cones.filter((c) => !c.filmed).map((c) => `${c.name}.`);
  return `
    <div class="nr-check">
      ${paragraphs([text, unseen.join(" "), unseen.length && !state.offline && "The rear-camera clip is not on this computer."])}
      ${filmed.length ? `
      <div class="nr-actions">${filmed.map((c) =>
        `<button type="button" class="btn btn-secondary" data-act="cone" data-run="${esc(run.run_id)}" data-cone="${c.i}">▶ ${esc(c.name)}</button>`).join("")}</div>
      <div class="nr-clip" hidden><p></p><video controls muted playsinline preload="none"></video></div>` : ""}
      ${state.offline ? "" : `
      <div class="nr-actions" data-settle="${esc(run.run_id)}" role="group" aria-label="Cones hit in ${esc(run.label)}">
        <span>Cones hit</span>
        ${["None", 1, 2, 3, 4, 5].map((name, cones) =>
          `<button type="button" class="btn btn-secondary" data-act="settle" data-cones="${cones}">${name}</button>`).join("")}
      </div>`}
    </div>`;
}

function planCard({ fix, plan }) {
  const { draft } = shown;
  if (plan && !draft) {
    const placed = plan.segment_ids.length;
    return card("plan", {
      tag: placed ? `Plan for ${words().stretchName(plan)}` : "Plan", call: plan.text,
      lines: [!placed && "The course no longer has this place."],
    }, state.offline ? "" : `
      <div class="nr-actions">
        ${placed ? `<button type="button" class="btn btn-secondary" data-act="change">Change</button>` : ""}
        <button type="button" class="btn btn-secondary" data-act="clear">Clear</button>
      </div>`);
  }
  const place = draft?.place || ((plan || fix) && words().stretchName(plan || fix));
  if (!place || state.offline) return "";
  return `
    <form class="nr-card nr-plan" data-plan>
      <label class="nr-tag" for="planText">${esc(`Plan for ${place}`)}</label>
      <textarea id="planText" class="input" rows="2" maxlength="240" required></textarea>
      <div class="nr-actions"><button class="btn btn-primary">Save plan</button></div>
    </form>`;
}

function render() {
  const { brief, note, button, draft } = shown;
  const next = brief ? [
    headLine(brief),
    brief.outcome ? card("outcome", words().outcome(brief.outcome)) : "",
    brief.target ? stretchCard(brief, "fix") : "",
    brief.fix || brief.keep ? `<div id="nextMap" class="nr-card nr-map" role="img"></div>` : "",
    brief.target ? stretchCard(brief, "keep") : "",
    card("beat", words().beat(brief), words().checks(brief).map(coneCheck).join("")),
    planCard(brief),
  ] : [`<section class="nr-card"><p>${esc(note || "Comparing this run with the others.")}</p>${button || ""}</section>`];
  // A card that did not change stays, so a clip plays on and the plan keeps its cursor.
  slots.forEach((slot, i) => { if (next[i] !== cards[i]) slot.innerHTML = next[i] || ""; });
  cards = next;
  const text = document.getElementById("planText");
  if (text) text.value = (draft || brief.plan)?.text ?? words().action(brief.fix);
  drawMap();
}

function drawMap() {
  const box = document.getElementById("nextMap");
  if (!box?.clientWidth) return;
  const { course } = state.bundle;
  const stretches = marked(shown.brief);
  box.style.setProperty("--course-ratio", courseRatio(course));
  box.setAttribute("aria-label", `Course map. ${stretches.map((s) => `${s.name} is ${words().stretchName(s)}.`).join(" ")}`);
  box.innerHTML = drawCourse(course, stretches, box.clientWidth, box.clientHeight);
}

// ---------- Data and actions ----------
function briefUrl() {
  return `/api/events/${encodeURIComponent(state.eventId)}/next-run`;
}

/** Keep the words with the stretch and the run to beat of the moment when the driver began to type. */
function keepDraft(text) {
  if (!shown.draft) {
    const { last, target, fix, plan } = shown.brief;
    const { from, to } = plan || fix;
    shown.draft = {
      eventId: shown.eventId, recording_key: last.recording_key, place: words().stretchName(plan || fix),
      target: plan ? plan.target : target.recording_key, from, to,
    };
  }
  shown.draft.text = text;
  drafts.add(shown.draft);
}

async function load() {
  if (shown.bundle === state.bundle && shown.runId === state.runAId) return; // Only Run B changed.
  const run = getRunSummary(state.runAId);
  const key = run?.recording_key;
  // The same run in a newer analysis keeps its cards until the new brief is here.
  // It can have a new number, and after a gate moved it has a new key.
  const again = shown.eventId === state.eventId && (shown.runId === state.runAId || shown.key === key);
  const brief = again ? shown.brief : undefined;
  const mine = shown = { bundle: state.bundle, eventId: state.eventId, runId: state.runAId, key, brief };
  if (!run) return;
  mine.draft = [...drafts].find((d) => d.eventId === mine.eventId && sameRecording(d, [run]));
  const snapshot = window.__OFFLINE_SNAPSHOT__?.next_run;
  if (run.excluded) {
    mine.brief = null;
    mine.note = `${run.label} is excluded from the comparison. You can include it again in the Paddock.`;
    mine.button = `<button type="button" class="btn btn-secondary" data-act="paddock">Open the Paddock</button>`;
  } else if (!state.offline) {
    if (!brief) render();
    try {
      if (!getRunA()) throw new Error(`${run.label} did not load.`);
      const answer = await apiFetch(`${briefUrl()}?run=${encodeURIComponent(mine.runId)}`);
      if (shown === mine && answer.generated_iso !== mine.bundle.generated_iso) {
        await reloadEvent(mine.eventId); // The page is older than the analysis. The reload calls load() again.
        if (shown === mine) throw new Error("There is a newer analysis, and it did not load.");
      }
      mine.brief = answer;
    } catch (err) {
      mine.bundle = mine.brief = null; // The next selection of this run loads it again.
      mine.note = err.message;
      mine.button = `<button type="button" class="btn btn-secondary" data-act="retry">Try again</button>`;
    }
  } else if (snapshot.last.run_id === mine.runId) {
    mine.brief = snapshot;
  } else {
    mine.note = `This report holds this tab for ${snapshot.last.label}. For ${run.label} open the app.`;
    mine.button = `<button type="button" class="btn btn-secondary" data-act="newest">Show ${esc(snapshot.last.label)}</button>`;
  }
  if (shown === mine) render();
}

/** Save the plan of Run A. An empty text clears it. */
async function savePlan({ text, target, from, to }) {
  const { eventId, brief, draft } = shown;
  try {
    await apiFetch(briefUrl(), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ after: brief.last.recording_key, target, from, to, text }),
    });
  } catch (err) {
    showToast(`The plan was not saved. ${err.message}`, "err");
    return;
  }
  if (draft?.text === text) drafts.delete(draft); // Words that the driver typed since then are a new draft.
  await reloadEvent(eventId);
}

/** Copy the event for the race-day page, which runs in Claude and cannot reach this computer. */
async function copyForRaceDay() {
  try {
    if (!navigator.clipboard) throw new Error("Open the app as localhost, because the browser copies only there.");
    const event = apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/race-day`)
      .then((copy) => new Blob([JSON.stringify(copy)], { type: "text/plain" }));
    // The browser lets the page copy at the moment of the click, so the clipboard waits for the answer.
    await Promise.all([event, navigator.clipboard.write([new ClipboardItem({ "text/plain": event })])]);
    showToast("The event is copied. Paste it on the race-day page.", "ok");
  } catch (err) {
    showToast(`The event was not copied. ${err.message}`, "err");
  }
}

/** Save how many cones a flagged run hit. */
async function settle(button) {
  const group = button.parentElement;
  const run = flaggedRun(group.dataset.settle);
  const lock = (on) => group.querySelectorAll("button").forEach((b) => { b.disabled = on; });
  lock(true);
  await saveEntry(shown.eventId, run, { cone_penalties: Number(button.dataset.cones) });
  lock(false); // The buttons are still here when the save failed.
}

function flaggedRun(runId) {
  const { last, unsettled } = shown.brief;
  return [last, ...unsettled].find((r) => r.run_id === runId);
}

function showCone(button) {
  const { run, cone } = button.dataset;
  const { label, open_cones } = flaggedRun(run);
  const clip = button.closest(".nr-check").querySelector(".nr-clip");
  const caption = clip.querySelector("p");
  clip.hidden = false;
  caption.textContent = `${label}, cone ${open_cones[cone].cone_id}, rear camera at half speed.`;
  playSighting(clip.querySelector("video"), open_cones[cone], () => { caption.textContent = "The browser cannot play this clip."; });
}

async function watch(stretch) {
  const { brief, bundle } = shown;
  if (brief.generated_iso !== bundle.generated_iso) return; // The cards of the new analysis are on their way.
  if (!await ghostRace(brief.target.run_id, stretch.segment_ids[0])) return;
  const filmed = [getRunA(), getRunB()].every((run) =>
    videoLocationAtRunTime(run, sampleAtDist(run, stretch.start_m)?.t, state.videoAngle)?.available);
  setView(filmed ? "video" : "map");
  document.getElementById(filmed ? "panelVideo" : "panelMap").scrollIntoView();
  replaySegment(state.segmentId, stretch.end_m);
  setZoomRange([stretch.start_m, stretch.end_m]);
}

async function onClick(event) {
  const button = event.target.closest("button[data-act]");
  if (!button) return;
  const { act, stretch } = button.dataset;
  if (act === "watch") watch(shown.brief[stretch]);
  else if (act === "cone") showCone(button);
  else if (act === "settle") settle(button);
  else if (act === "copy") copyForRaceDay();
  else if (act === "clear") savePlan({ text: "" });
  else if (act === "retry") reloadEvent(state.eventId);
  else if (act === "paddock") setView("paddock");
  else if (act === "newest") setRuns(window.__OFFLINE_SNAPSHOT__.next_run.last.run_id, state.runBId);
  else if (act === "change") {
    keepDraft(shown.brief.plan.text);
    render();
    document.getElementById("planText").focus();
  }
}

export function initNextRunView() {
  panel = document.getElementById("panelNext");
  slots = Array.from({ length: 7 }, () => panel.appendChild(document.createElement("div")));
  panel.addEventListener("click", onClick);
  panel.addEventListener("input", (e) => { if (e.target.id === "planText") keepDraft(e.target.value); });
  panel.addEventListener("submit", (e) => {
    e.preventDefault();
    keepDraft(e.target.elements.planText.value);
    savePlan(shown.draft);
  });
  new ResizeObserver(drawMap).observe(panel);

  bus.on("runs:changed", load);
  bus.on("units:changed", render);
  bus.on("view:changed", (view) => {
    if (view === "next") pausePlayback();
    else panel.querySelectorAll("video").forEach((v) => v.pause());
  });
}
