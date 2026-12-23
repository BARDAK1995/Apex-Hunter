/**
 * Next run tab. It shows the brief of Run A, which is one run to beat, one stretch to fix,
 * one stretch to keep, the driver's plan and the result of the last plan.
 * apexhunter/next_run.py describes the brief.
 */
import {
  apiFetch,
  binarySearchIndex,
  bus,
  esc,
  fmtDist,
  fmtSpeed,
  getRunA,
  getRunB,
  getRunSummary,
  getSegments,
  hasLocalClip,
  lapDelta,
  reloadEvent,
  sameRecording,
  sampleAtDist,
  setRuns,
  setView,
  setZoomRange,
  showToast,
  speedUnit,
  state,
  videoLocationAtRunTime,
} from "./store.js";
import { ghostRace, pausePlayback, playSighting, replaySegment } from "./video_deck.js";
import { saveEntry } from "./paddock_view.js";

let panel;
let slots; // One box per card.
let cards = []; // The HTML in each box.
let shown = {}; // One object per bundle and run shown. A reply that belongs to an older object is dropped.
const drafts = new Set(); // Plans that the driver has not saved yet, at most one for each run.

// ---------- Words ----------
// The reconstruction sets suspected_off_course for a short path only. A wide line has no mark.
const SHORT_PATH = "its path through a segment is much shorter than in the other runs";

/** The name of a section without its angle or turn count, unless two sections would then share it. */
function nameOf(section) {
  const short = (s) => s.name.replace(/ \(.*\)$/, "");
  const shared = getSegments().filter((s) => short(s) === short(section)).length > 1;
  return shared ? section.name : short(section);
}

function sectionsOf(ids) {
  return getSegments().filter((s) => ids.includes(s.id));
}

function listOf(ids) {
  const names = sectionsOf(ids).map(nameOf);
  return [names.slice(0, -1).join(", "), names.at(-1)].filter(Boolean).join(" and ");
}

function sectionAt(s_m) {
  return nameOf(getSegments().filter((s) => s.start_m <= s_m).pop());
}

function stretchName({ segment_ids }) {
  const sections = sectionsOf(segment_ids);
  const names = [sections[0], ...sections.slice(1).slice(-1)].map(nameOf);
  return names.join(" to ");
}

function seconds(value, digits = 2) {
  return `${Math.abs(value).toFixed(digits)}\xa0s`;
}

function comparison(delta, digits = 2) {
  if (Number(delta.toFixed(digits)) === 0) return "as fast as";
  return `${seconds(delta, digits)} ${delta < 0 ? "faster" : "slower"} than`;
}

function count(cones) {
  return `${cones} ${cones === 1 ? "cone" : "cones"}`;
}

// ---------- Cards ----------
function headLine({ last }) {
  const run = getRunSummary(last.run_id);
  const time = last.official_time_s ?? last.time_s;
  const title = [last.label, run.dnf ? "did not finish" : time && `${time.toFixed(3)} s`].filter(Boolean).join(" · ");
  const notes = [
    !run.dnf && time && (last.official_time_s ? "Official time." : "Recorded time."),
    last.cone_penalties > 0 && `${count(last.cone_penalties)} hit, which adds ${2 * last.cone_penalties} s.`,
    run.is_partial && "The recording does not cover the whole run.",
    run.suspected_off_course && `It is not a run to beat, because ${SHORT_PATH}.`,
  ].filter(Boolean);
  return `<header class="nr-head"><h1>${esc(title)}</h1><p>${esc(notes.join(" "))}</p></header>`;
}

function card(kind, tag, headline, body) {
  return `
    <section class="nr-card nr-${kind}">
      <div class="nr-tag">${esc(tag)}</div>
      <h2>${esc(headline)}</h2>
      ${body}
    </section>`;
}

function paragraphs(lines) {
  return lines.filter(Boolean).map((line) => `<p>${esc(line)}</p>`).join("");
}

function outcomeCard({ outcome }) {
  if (!outcome) return "";
  const { change_s, to_target_s, after_label, target_label, text, segment_ids } = outcome;
  const tag = segment_ids.length ? `Last plan · ${stretchName(outcome)}` : "Last plan";
  const headline = change_s === null
    ? "The evidence does not cover the planned stretch in both runs."
    : `The planned stretch was ${comparison(change_s)} in ${after_label}.`;
  return card("outcome", tag, headline, paragraphs([
    `You planned “${text}”`,
    to_target_s !== null && `The stretch was ${comparison(to_target_s)} in ${target_label}.`,
  ]));
}

/** What to change in the stretch, in the words of the four findings that the brief can hold. */
function action(fix) {
  if (fix.change === "arrive_slower") return `Arrive slower at ${sectionAt(fix.entry.s_m)}.`;
  if (fix.change === "shorter_line") return `Drive a shorter line through ${stretchName(fix)}.`;
  if (fix.change === "brake_later") return `Brake later for ${listOf([fix.braking.segment_id])}.`;
  return `Carry more speed through ${sectionAt(fix.widest.s_m)}.`;
}

function evidence(stretch, goal, lost) {
  const speed = (mps) => `${fmtSpeed(mps)}\xa0${speedUnit()}`;
  const { change, entry, widest, braking, path_m: path, time_s, kept_s } = stretch;
  const unchecked = listOf(stretch.unchecked_sections);
  const beside = [
    time_s - kept_s > 0.05 && `The segments beside it ${lost ? "gave" : "took"} back all but ${seconds(kept_s)}.`,
    unchecked && `${unchecked} beside it could not be checked.`,
  ].filter(Boolean);
  return paragraphs([
    change === "shorter_line"
      ? `You drove ${fmtDist(path.last, 1)}, ${goal} drove ${fmtDist(path.target, 1)}.`
      : change === "brake_later"
      ? `You began to brake ${fmtDist(braking.target - braking.last)} earlier than ${goal}.`
      : `You entered ${sectionAt(entry.s_m)} at ${speed(entry.last_mps)}, ${goal} at ${speed(entry.target_mps)}.`,
    `You ${lost ? "lost" : "gained"} time fastest in ${sectionAt(widest.s_m)}, at ${speed(widest.last_mps)} against ${speed(widest.target_mps)}.`,
    beside.length && [`You ${lost ? "lost" : "gained"} ${seconds(time_s)} here.`, ...beside].join(" "),
  ]);
}

function stretchCard(brief, kind) {
  const stretch = brief[kind];
  const goal = brief.target.label;
  const lost = kind === "fix";
  const tag = lost ? "Fix" : "Keep";
  const flagged = !lost && brief.flagged_sections.length
    && `${listOf(brief.flagged_sections)} ${brief.flagged_sections.length === 1 ? "is" : "are"} left out, because a cone may have been hit there.`;
  if (!stretch) {
    return card(kind, tag, `No net ${lost ? "loss" : "gain"} of 0.10 s or more.`,
      paragraphs([`This counts the segments that can be compared with ${goal}.`, flagged]));
  }
  const name = stretchName(stretch);
  const headline = lost
    ? `${action(stretch)} The net loss is ${seconds(stretch.kept_s)}.`
    : `Repeat ${name}. The net gain is ${seconds(stretch.kept_s)}.`;
  return card(kind, `${tag} · ${name}`, headline, `
    ${evidence(stretch, goal, lost)}${paragraphs([flagged])}
    <div class="nr-actions"><button type="button" class="btn ${lost ? "btn-primary" : "btn-secondary"}" data-act="watch" data-stretch="${kind}">▶ Watch it</button></div>`);
}

/** The flagged cones of one run, their clips and the form that settles them. */
function coneCheck(run, text) {
  const cones = run.open_cones.map((cue, i) => {
    const where = cue.s_m === null ? "" : ` in ${sectionAt(cue.s_m)}`;
    return { i, name: `Cone ${cue.cone_id}${where}`, filmed: hasLocalClip(cue.relpath) };
  });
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

/** How far a run that does not count is ahead of another one. */
function ahead(run, other) {
  const lap = lapDelta(run, getRunSummary(other.run_id));
  return `${run.label} ${lap?.delta_s < 0 ? `was ${comparison(lap.delta_s, 3)}` : "ranks ahead of"} ${other.label}`;
}

/** What an unsettled run would change if no cone was hit in it. */
function unsettledLine(run, target) {
  const flags = `the rear camera flags ${count(run.open_cones.length)} in it`;
  if (!target) return `${run.label} is not settled, because ${flags}.`;
  return `${ahead(getRunSummary(run.run_id), target)}, but ${flags}.`;
}

/** The lap difference and why the ranking does not follow it. The rule is raceapp.analytics.ranking.rank_runs. */
function disagreement(last, target, lap) {
  const run = getRunSummary(last.run_id);
  const difference = `This run was ${comparison(lap.delta_s, 3)} ${target.label}`;
  if (last.cone_penalties) return `${difference}. That includes 2 s per cone, and a run with a cone is not a run to beat.`;
  if (run.is_partial) return `${difference}, but its recording does not cover the whole run, so it is not a run to beat.`;
  if (run.suspected_off_course) return `${difference}, but it is not a run to beat, because ${SHORT_PATH}.`;
  const official = [last, target].filter((r) => r.official_time_s !== null).length;
  if (lap.delta_s === 0 && official !== 1) return `${difference}. Equal times rank by the recorded time, then by the start of the run.`;
  return `${difference}${official === 1 ? " in recorded time" : ""}, but the ranking uses official times and estimates the missing ones.`;
}

function beatCard({ last, target, leads, unsettled }) {
  const flagged = last.open_cones.length;
  const checks = (flagged ? coneCheck(last, `The rear camera flags ${count(flagged)} in this run. Each cone hit adds 2 s.`) : "")
    + unsettled.map((run) => coneCheck(run, unsettledLine(run, target))).join("");
  if (!target) {
    return card("beat", "Beat", "There is no other settled run to compare with.", paragraphs([
      "A run is settled when it is complete, has no penalty and no open cone check, and has no segment with a much shorter path than in the other runs.",
    ]) + checks);
  }

  const best = getRunSummary(state.bundle.best_clean_run_id);
  const lap = lapDelta(getRunSummary(last.run_id), getRunSummary(target.run_id));
  const agrees = lap && (leads ? lap.delta_s < 0 : lap.delta_s > 0);
  const gap = agrees && seconds(lap.delta_s, 3);
  let headline = `Beat ${target.label}.${agrees ? ` It was ${gap} faster.` : ""}`;
  if (leads) headline = `This run ${flagged ? "leads if no cone was hit" : "is the one to beat"}${agrees ? `, by ${gap}` : ""}.`;
  const time = lap?.clock === "Official times"
    ? `took ${seconds(target.official_time_s, 3)} officially`
    : `took ${seconds(target.time_s, 3)} in recorded time`;
  return card("beat", "Beat", headline, paragraphs([
    leads ? `${target.label} is next. It ${time}.` : `${target.label} ${time}.`,
    lap && !agrees && disagreement(last, target, lap),
    agrees && last.cone_penalties > 0 && "The difference includes 2 s per cone.",
    best?.suspected_off_course && best.id !== last.run_id && `${ahead(best, leads ? last : target)}, but ${SHORT_PATH}.`,
  ]) + checks);
}

function planCard({ fix, plan }) {
  const { draft } = shown;
  if (plan && !draft) {
    const placed = plan.segment_ids.length;
    return card("plan", placed ? `Plan for ${stretchName(plan)}` : "Plan", plan.text,
      paragraphs([!placed && "The course no longer has this place."]) + (state.offline ? "" : `
      <div class="nr-actions">
        ${placed ? `<button type="button" class="btn btn-secondary" data-act="change">Change</button>` : ""}
        <button type="button" class="btn btn-secondary" data-act="clear">Clear</button>
      </div>`));
  }
  const place = draft?.place || ((plan || fix) && stretchName(plan || fix));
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
    outcomeCard(brief),
    brief.target ? stretchCard(brief, "fix") : "",
    brief.fix || brief.keep ? `<div id="nextMap" class="nr-card nr-map"></div>` : "",
    brief.target ? stretchCard(brief, "keep") : "",
    beatCard(brief),
    planCard(brief),
  ] : [`<section class="nr-card"><p>${esc(note || "Comparing this run with the others.")}</p>${button || ""}</section>`];
  // A card that did not change stays, so a clip plays on and the plan keeps its cursor.
  slots.forEach((slot, i) => { if (next[i] !== cards[i]) slot.innerHTML = next[i] || ""; });
  cards = next;
  const words = document.getElementById("planText");
  if (words) words.value = (draft || brief.plan)?.text ?? action(brief.fix);
  drawCourse();
}

// ---------- Course drawing ----------
/** Draw the course with both stretches. A course often runs beside itself, so each label looks for free space. */
function drawCourse() {
  const box = document.getElementById("nextMap");
  if (!box?.clientWidth) return;
  const { s_m: stations, centerline_xy: line } = state.bundle.course;
  const [left, right, bottom, top] = [0, 1].flatMap((k) => {
    const values = line.map((p) => p[k]);
    return [Math.min(...values), Math.max(...values)];
  });
  box.style.setProperty("--course-ratio", (top - bottom) / (right - left));
  const { clientWidth: W, clientHeight: H } = box;
  const scale = Math.min((W - 72) / (right - left), (H - 72) / (top - bottom));
  const points = line.map(([x, y]) => [W / 2 + (x - (left + right) / 2) * scale, H / 2 - (y - (bottom + top) / 2) * scale]);
  const path = (from, to) => `M${points.slice(from, to + 1).map((p) => p.map((v) => v.toFixed(1)).join(" ")).join("L")}`;

  const stretches = ["fix", "keep"].filter((kind) => shown.brief[kind]).map((kind) => {
    const [from, to] = [shown.brief[kind].start_m, shown.brief[kind].end_m].map((s) => binarySearchIndex(stations, s));
    return { kind, from, to };
  });
  const labels = [
    ...stretches.map(({ kind, from, to }) => [kind, kind === "fix" ? "Fix" : "Keep", points[Math.round((from + to) / 2)]]),
    ["start", "Start", points[0]],
    ["finish", "Finish", points[points.length - 1]],
  ];

  const arrows = [];
  let travelled = 25;
  for (let i = 3; i < points.length - 3; i++) {
    travelled += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    if (travelled < 60) continue;
    // On a highlighted stretch only its own direction may show, also where another leg crosses it.
    if (stretches.some(({ from, to }) => (i < from || i > to)
      && points.slice(from, to + 1).some(([x, y]) => Math.hypot(x - points[i][0], y - points[i][1]) < 12))) continue;
    travelled = 0;
    const angle = Math.atan2(points[i + 3][1] - points[i - 3][1], points[i + 3][0] - points[i - 3][0]) * 180 / Math.PI;
    arrows.push(`<path class="nr-arrow" d="M-5-5L6 0L-5 5Z" transform="translate(${points[i].map((v) => v.toFixed(1)).join(" ")}) rotate(${angle.toFixed(0)})"/>`);
  }

  const gates = [points[0], points[points.length - 1]];
  const boxes = [];
  const texts = labels.map(([kind, text, [px, py]]) => {
    const [w, h] = [text.length * 9 + 6, 20];
    let best = null;
    for (const distance of [12, 24, 36]) {
      for (let k = 0; k < 12; k++) {
        const [cos, sin] = [Math.cos(k * Math.PI / 6), Math.sin(k * Math.PI / 6)];
        // Beside a point at the edge there is less room, so the label moves inwards.
        const cx = Math.min(Math.max(px + cos * (distance + w / 2), w / 2), W - w / 2);
        const cy = Math.min(Math.max(py + sin * (distance + h / 2), h / 2), H - h / 2);
        const covers = ([x, y]) => Math.abs(x - cx) < w / 2 + 4 && Math.abs(y - cy) < h / 2 + 4;
        const cost = points.filter(covers).length + distance / 12 + 200 * gates.filter(covers).length
          + 200 * boxes.filter((b) => Math.abs(b.cx - cx) < (b.w + w) / 2 && Math.abs(b.cy - cy) < h).length;
        if (!best || cost < best.cost) best = { cx, cy, w, cost };
      }
    }
    boxes.push(best);
    return `<text class="nr-label-${kind}" x="${best.cx.toFixed(1)}" y="${(best.cy + 6).toFixed(1)}">${text}</text>`;
  });

  const [start, finish] = gates;
  const summary = ["fix", "keep"].filter((kind) => shown.brief[kind])
    .map((kind) => `${kind === "fix" ? "Fix" : "Keep"} is ${stretchName(shown.brief[kind])}.`).join(" ");
  box.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Course map. ${summary}`)}">
      ${stretches.map(({ kind, from, to }) => `<path class="nr-line-${kind}" d="${path(from, to)}"/>`).join("")}
      <path class="nr-course" d="${path(0, points.length - 1)}"/>
      ${arrows.join("")}
      <circle class="nr-gate" cx="${start[0]}" cy="${start[1]}" r="5"/>
      <rect class="nr-gate" x="${finish[0] - 5}" y="${finish[1] - 5}" width="10" height="10"/>
      ${texts.join("")}
    </svg>`;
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
      eventId: shown.eventId, recording_key: last.recording_key, place: stretchName(plan || fix),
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
  new ResizeObserver(drawCourse).observe(panel);

  bus.on("runs:changed", load);
  bus.on("units:changed", render);
  bus.on("view:changed", (view) => {
    if (view === "next") pausePlayback();
    else panel.querySelectorAll("video").forEach((v) => v.pause());
  });
}
