/** The page. It joins the storage, the race, the picture and the controls, and it draws only while something moves. */
import * as THREE from "three";
import { Store, parsed, remember, remembered } from "./store.js";
import { openEvent, unlessCones } from "./data.js";
import { Race } from "./race.js";
import { comparison } from "./compare.js";
import { Stage } from "./stage.js";
import { Rig, longAxis, wayside, waysideOf } from "./camera.js";
import { composing, factRows, factsOf, markLabels, marks, overview } from "./corner.js";
import { Labels } from "./labels.js";
import { Timeline } from "./timeline.js";
import { Charts } from "./charts.js";
import { Day } from "./day.js";
import { Headline } from "./headline.js";
import { NextRun } from "./next_run.js";
import { Hours } from "./hours.js";
import { AIR } from "./light.js";
import { CAR } from "./solid.js";
import { give, setLook, writeLook } from "./look.js";
import { wording } from "../js/brief.js";
import { sameRecording, speedIn } from "../js/measure.js";

const $ = (selector) => document.querySelector(selector);
const RAD = Math.PI / 180;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const VIEWS = { above: "Above", trackside: "Trackside", chase: "Chase" };
const RATES = [[1, "1x"], [0.5, "½x"], [0.25, "¼x"]];
const [REVEAL_S, LOOK_S, DIVE_S] = [1.7, 2, 2.4]; // The opening draws the course, shows it, and goes down to the cars.
const SPOKEN_S = 3.4; // How long the sentence about a section stays.

/** The race needs a browser that draws in three dimensions. Without it nothing can start, so the page says why. */
function openStage() {
  try {
    return new Stage($("#gl"));
  } catch (error) {
    wait("This browser does not draw in three dimensions (WebGL 2), so it cannot show the race. Try another browser or device.");
    throw error;
  }
}

const store = new Store(sync);
const race = new Race();
const stage = openStage();
const labels = new Labels($("#labels"));
const headline = new Headline($(".say"), $("#spoken"), calm);
const models = new Map(); // The opened events, as document ID -> { doc, event }.
const hour = parseFloat(remembered("hour"));
const page = {
  id: null, subject: null, // The document of the event, and the run of the brief.
  shown: null, // What the driver chose, as the recording keys { event, subject, a, b }, or null while the page follows the newest run.
  view: "above", wholeView: "trackside", everyone: false, charts: false, brief: false,
  metric: remembered("units") === "metric", hour: hour >= 0 && hour <= 1 ? hour : 0.5,
  armed: 1, wake: null, outside: 1, coming: null, opening: null, hour_now: null,
  known: "", // The newest run when the driver last chose what to see.
};
let event = null;
let words = null; // The wording of brief.js for this event and these units.
let compare = null; // The comparison of the two runs.
let reveal = 1;
let way = []; // The way of the camera beside the course.

// ---------- The free part of the screen and the poses of the camera ----------
const win = { w: innerWidth, h: innerHeight }; // The size of the window, which resize() takes. The browser lays out the whole page before it gives these two numbers.
const wide = () => win.w >= 800 && win.h >= 560;
const low = () => win.h < 560;
const charted = () => page.charts && !low(); // A phone that is held sideways has no room for the charts.
let free = { left: 0, top: 0, right: win.w, bottom: win.h };
let texts = null; // Boxes of text over the scene. The names stay away from them. Null means that the next picture reads them.
const frames = new Map(); // The composed pictures of the corners. The key of a picture holds everything that it depends on. On a phone the free part of the screen is smaller in a corner than over the whole course, and the pictures for both are kept.
let framesFor = ""; // The event, the window and the free part of the screen as they are now.

/** Where the headline of a corner stands on a wide screen. Beside charts and on a phone that is held sideways, the corner is on its right. */
const column = () => Math.min(620, win.w * (low() ? 0.4 : 0.44));

/** Whether the brief stands on the right. On an upright phone it covers the lower part of the screen. */
const besideBrief = () => $("#brief").offsetTop < 10;

/** Measure the parts of the page around the scene. It reads before it writes, so that the browser lays out the page once. Only the picture of the grip stands on the new height of the controls, so it is read after that. */
function measure() {
  const [deck, brief, grip] = [$("#deck"), $("#brief"), $("#grip")];
  const whole = race.stretch.kind === "course";
  if (event) speak(); // The words for this view, because the picture begins under them on a phone.
  const height = deck.offsetHeight;
  free = { left: 0, top: wide() ? (whole && page.view === "above" ? 96 : 66) : low() ? 50 : whole && page.view === "above" ? Math.max(176, $(".say:not(.old)")?.getBoundingClientRect().bottom + 8 || 0) : 150, right: win.w, bottom: win.h - height - 4 };
  if ((low() && !whole) || (charted() && wide())) free.left = column();
  if (charted() && wide()) free.right -= grip.offsetWidth + 50;
  const beside = page.brief && besideBrief() ? brief.offsetWidth : 0;
  if (beside) {
    free.right = win.w - beside;
    if (low()) Object.assign(free, { left: 0, bottom: win.h - 6 }); // There is no room for the controls.
  } else if (page.brief) Object.assign(free, { top: 56, bottom: brief.offsetTop - 6 });
  for (const node of document.querySelectorAll(".shade.bottom, #hours, #back, #grip, #facts")) give(node, "--deck", `${height}px`);
  // The arrows stand at the edges, under the words on a wide screen and in a corner, and beside the picture of the grip while the charts are open.
  const middle = charted() ? (wide() ? grip.getBoundingClientRect().bottom + 34 : grip.getBoundingClientRect().top - 34) : free.top + (free.bottom - free.top) * (wide() || (!low() && !whole) ? 0.62 : 0.5);
  for (const node of document.querySelectorAll(".step")) give(node, "--middle", `${Math.round(middle)}px`);
  give($("#before"), "--left", `${low() ? Math.round(free.left) : 0}px`);
  give($("#after"), "--right", `${beside}px`);
  texts = null;
  const now = JSON.stringify([event?.serial, win.w, win.h, cornerRoom()]);
  if (now !== framesFor) { framesFor = now; composeAhead(); }
}

/** Read where the words over the scene are. */
function readTexts() {
  const range = document.createRange();
  texts = [];
  for (const node of document.querySelectorAll(".say:not(.old) :is(h1, p, .play), #place :is(button, span), .step:not(:disabled) svg, #grip, #link span, #hours span, #hours div")) {
    if (!node.getClientRects().length || getComputedStyle(node).visibility === "hidden") continue;
    range.selectNodeContents(node);
    const { left, top, right, bottom } = (node.matches("h1, p, span") ? range : node).getBoundingClientRect();
    if (right > left) texts.push({ x0: left - 4, x1: right + 4, y0: top - 2, y1: bottom + 2 });
  }
}

/** The free part as shares of the screen, with its middle from -1 to 1. */
function room() {
  const { w, h } = win;
  return { x: (free.left + free.right) / w - 1, y: 1 - (free.top + free.bottom) / h, w: (free.right - free.left) / w, h: (free.bottom - free.top) / h };
}

const home = () => { const along = longAxis(event.course.points, event.course.points[0]); return along + (win.w < win.h ? 9 : 58) * RAD; };

/** The picture of a part of the course. It is composed once for each free part of the screen. */
function pictureOf({ start_m, end_m }) {
  const key = `${framesFor} ${start_m} ${end_m}`;
  let found = frames.get(key);
  if (!found) {
    // The pictures of all corners are composed before their words are on the page, so each one leaves the usual place of the words free.
    const covered = (x, y) => wide() && (x + 1) / 2 * win.w < column() && (1 - y) / 2 * win.h < 250;
    found = { work: composing(event, { start_m, end_m }, win.w / win.h, cornerRoom(), covered, home()) };
    frames.set(key, found);
  }
  return found;
}

/** The free part for the picture of a corner. The headline is lower there than over the whole course, and on a phone that is held sideways it stands on the left. */
function cornerRoom() {
  const { w, h } = win;
  const top = page.brief ? 56 : wide() ? 66 : low() ? 50 : 174;
  const left = low() && !page.brief ? column() : free.left;
  return { x: (left + free.right) / w - 1, y: 1 - (top + free.bottom) / h, w: (free.right - left) / w, h: (free.bottom - top) / h };
}

function poseOf(stretch) {
  const found = pictureOf(stretch);
  while (!found.pose) { const { value, done } = found.work.next(); if (done) found.pose = value; }
  return found.pose;
}

/** Compose the corners in idle moments, a few milliseconds at a time, so that no step to a corner has to wait for it. */
let ahead = 0;
function composeAhead() {
  // Safari has no idle moments that a page can ask for. A short time between two pictures takes their place.
  const later = window.requestIdleCallback ?? ((f) => setTimeout(() => { const end = performance.now() + 6; f({ timeRemaining: () => Math.max(0, end - performance.now()) }); }, 60));
  if (ahead || !event) return;
  const work = (idle) => {
    ahead = 0;
    const next = event?.segments.map(pictureOf).find((f) => !f.pose);
    if (!next) return;
    while (idle.timeRemaining() > 4 && !next.pose) { const { value, done } = next.work.next(); if (done) next.pose = value; }
    ahead = later(work);
  };
  ahead = later(work);
}

const follow = { x: 0, z: 0, set: false };
/** The view of a corner. In a long one the camera goes closer and moves with the cars, so that they stay large enough to be cars. */
function cornerPose() {
  const base = poseOf(race.stretch);
  const carPx = CAR.length / (2 * base.dist * Math.tan(base.fov * RAD / 2)) * win.h;
  const near = clamp(carPx / (wide() ? 84 : 72), 0.34, 1);
  const pull = Math.min(1, (1 - near) * 1.5);
  return { ...base, x: base.x + (follow.x - base.x) * pull, z: base.z + (follow.z - base.z) * pull, dist: base.dist * near };
}

let coursePose = null;
const abovePose = () => (race.stretch.kind === "course" ? (coursePose ??= overview(event, win.w / win.h, room())) : cornerPose());

function tracksidePose() {
  const [a, b] = race.slots.map((s) => s.state);
  const mean = race.solo ? race.slots[0].station : (race.slots[0].station + race.slots[1].station) / 2;
  return wayside(way, a, race.solo ? a : b, mean, win.w / win.h, room(), page.everyone ? 6 : 0);
}

function chasePose() {
  const { run, time, state } = race.slots[0];
  // The camera looks where the car went in the last moments, so it turns softly and the same way at every pass.
  let [x, z] = [0, 0];
  const past = {};
  for (let k = 0; k < 8; k++) {
    run.at(time - 0.62 + k * 0.1, past);
    x += Math.sin(past.h); z += Math.cos(past.h);
  }
  const h = Math.atan2(x, z);
  const tall = win.w < win.h;
  const { x: sx, y: sy } = room();
  const front = tall ? 2.5 : 4;
  return { x: state.x + Math.sin(h) * front, y: 0.9, z: state.z - Math.cos(h) * front, az: -h, el: (tall ? 17 : 14) * RAD, dist: tall ? 16.5 : 16, fov: tall ? 58 : 42, sx, sy: sy + (tall ? 0.07 : -0.02) };
}

const LIVE = { above: abovePose, trackside: tracksidePose, chase: chasePose };
const rig = new Rig(stage.picture.camera, $("#gl"), { changed: wakeUp, flicked: (by) => { if (race.stretch.kind !== "course") stepCorner(by); }, tapped: tapScene });

/** Let the camera glide to the chosen view. */
function fly(seconds = 1.3, keep = false) {
  coursePose = null;
  resizeCharts(); // Most of the time it only reads, so it comes before measure() writes.
  measure();
  return rig.go(LIVE[page.view], calm.matches ? 0 : seconds, keep);
}

// ---------- Words ----------
/** What is special about a run, in one or two sentences. */
function about(run) {
  return [
    run.dnf && "It did not finish.",
    !event.track(run.id) && !run.dnf && "The recording is not complete, so it cannot race.",
    run.cone_penalties > 0 && `It hit ${run.cone_penalties} ${run.cone_penalties === 1 ? "cone" : "cones"}, which adds ${2 * run.cone_penalties} s.`,
    run.open_cones.length > 0 && "Its cone check is open.",
    run.suspected_off_course && "It does not count, because one segment has a much shorter path.",
    store.draftOf(page.id, run) && "It has words that are not saved.",
  ].filter(Boolean).join(" ");
}

/** What the driver must know about the two runs before they trust the comparison. */
const doubts = () => race.racing.map(({ run: { run } }) => {
  const text = about(run).replace(/ ?It has words that are not saved\./, "");
  return text && text.replace(/^Its cone check/, `The cone check of ${run.label}`).replace(/^It /, `${run.label} `);
}).filter(Boolean);

const amount = (value, kind, digits = 2) => ({ value: Math.abs(value), digits, kind });
const kindOf = (diff) => (diff > 0 ? "lost" : "won");

/** The section that both cars have just left, or null. */
function justLeft() {
  const times = race.slots.map((s) => s.time);
  const g = event.segments.findLast(({ end_m }) => race.slots.every(({ run }, i) => times[i] >= run.timeAt(end_m)));
  if (!g) return null;
  const since = Math.min(...race.slots.map(({ run }, i) => times[i] - run.timeAt(g.end_m)));
  return since < SPOKEN_S * race.rate ? g : null;
}

/** What the page says now. The key names the words, and the function gives them. They change only at a few moments, so most pictures need no more than the key. */
function phrase() {
  const { a, b, stretch, clock } = race;
  const pair = [event.serial, a.id, b.id, page.metric].join(" ");
  if (stretch.kind !== "course") return { key: `${shownIds()} ${pair}`, words: cornerWords };
  if (race.solo) return { key: pair, words: () => ({ title: a.lap_s === null ? [`${a.label} drives alone`] : [`${a.label} took `, amount(a.lap_s, "", 3)], more: doubts() }) };
  const silent = race.playing && page.view !== "above" && clock > 4;
  if (page.everyone) {
    if (silent && clock < Math.max(...event.tracks.map((t) => t.duration))) return { key: "" };
    const { fastest } = event;
    return { key: `all ${pair}`, words: () => ({ title: [`All ${event.tracks.length} runs from one start`], more: fastest ? [`${fastest.label} was the best run with ${fastest.lap_s.toFixed(3)} s${unlessCones(fastest.run)}.`] : [] }) };
  }
  if (clock >= Math.max(a.duration, b.duration) && compare.lap) return { key: `end ${pair}`, words: endWords };
  if (race.playing && !page.opening && clock > 0) {
    const g = justLeft();
    const told = g && compare.verdict([g]);
    if (told?.fair && Math.abs(told.diff_s) >= 0.05) return { key: `${g.id} ${pair}`, words: () => ({ title: [`${a.label} ${told.lost ? "lost" : "gained"} `, amount(told.diff_s, kindOf(told.diff_s)), ` in ${words.nameOf(g)}`] }) };
    if (silent) return { key: "" };
  }
  return { key: pair, words: courseWords };
}

/** Say what fits now. Other words cover other parts of the scene. */
function speak() { if (headline.say(phrase())) texts = null; }

/** The stretch where the first run lost or gained the most, and the way to play it. */
const playFound = (found) => found && { text: "Play this stretch", run: () => act(() => actions.open(found.segment_ids)) };

function courseWords() {
  const { a, b } = race;
  const found = compare.finding();
  const title = found ? [`${a.label} ${found.lost ? "lost" : "gained"} `, amount(found.diff_s, kindOf(found.diff_s)), ` ${found.joint} ${found.name}`] : [`${a.label} against ${b.label}`];
  return { title, more: [compare.result(), ...doubts()], action: playFound(found) };
}

function endWords() {
  const { a, b } = race;
  const found = compare.finding();
  const { delta_s } = compare.lap;
  const [fast] = delta_s > 0 ? [b] : [a];
  return { title: Number(delta_s.toFixed(3)) === 0 ? ["Both runs took the same time"] : [`${fast.label} was `, amount(delta_s, kindOf(delta_s), 3), " faster"],
    more: [found && `${a.label} ${found.lost ? "lost" : "gained"} ${found.amount} ${found.joint} ${found.name}.`, ...doubts()].filter(Boolean), action: playFound(found) };
}

/** The IDs and the name of the sections that are shown. */
const shownIds = () => race.stretch.sections.map((g) => g.id);
const shownName = () => words.stretchName({ segment_ids: shownIds() });

function cornerWords() {
  const { a, stretch: { sections } } = race;
  const title = [shownName()];
  if (race.solo) return { title };
  const told = compare.verdict(sections);
  const { lines, before } = sections.length === 1 ? compare.reasons(sections[0]) : { lines: compare.faults(sections), before: null };
  const more = [!told ? "The two runs cannot be compared here." : told.even ? "Both runs were equally fast here." : `${a.label} ${told.lost ? "lost" : "gained"} ${told.amount} here.`, ...lines, compare.advice(shownIds())?.text];
  return { title, more: more.filter(Boolean), action: before && { text: `See ${words.nameOf(before)}`, run: () => act(() => actions.corner(before.id)) } };
}

function put(node, text) { if (node.textContent !== text) node.textContent = text; }

const [gapNode, aheadNode] = document.querySelectorAll("#live .gap > *");
const speeds = [...document.querySelectorAll("#live .who")].map((box) => [...box.children]); // The name, the speed and its unit for both places.
/** The numbers that change with every picture. */
function numbers() {
  race.slots.forEach(({ run, state }, i) => {
    const [name, speed, unit] = speeds[i];
    put(name, run.label);
    put(speed, speedIn(page.metric, state.mps, 0));
    put(unit, page.metric ? "km/h" : "mph");
  });
  if (race.solo) {
    put(gapNode, `${clamp(race.clock, 0, race.a.duration).toFixed(2)} s`);
    put(aheadNode, "");
    return;
  }
  const value = race.liveGap;
  const even = Math.abs(value) < 0.005;
  put(gapNode, `${Math.abs(value).toFixed(2)} s`);
  put(aheadNode, even ? "Side by side" : `${value > 0 ? race.b.label : race.a.label} ahead`);
  const kind = even ? "" : kindOf(value);
  if (aheadNode.className !== kind) aheadNode.className = kind;
}

/** Bring every control in line with the state. */
function describe() {
  const { stretch, a, b } = race;
  const inCorner = stretch.kind !== "course";
  const segment = inCorner && stretch.sections.length === 1 ? stretch.sections[0] : null;
  const { segments } = event;
  compare = comparison(event, a, b, words, page.metric);
  day.show({ a, b, segment, everyone: page.everyone, armed: page.armed, racing: page.everyone && race.playing });
  writeLook(); // The colour of the first or of the second run can stand on another run now.
  page.facts = null;
  page.told = {};
  $("#facts").replaceChildren();
  if (inCorner) {
    const facts = race.racing.map(({ run }) => factsOf(event, run, stretch.sections));
    page.facts = facts;
    const rows = factRows(stretch, facts, page.metric);
    rows.forEach(({ name, unit, more, values }, row) => {
      const [box, title, small, long, ...cells] = ["div", "span", "small", "i", ...facts.map(() => "b")].map((tag) => document.createElement(tag));
      small.textContent = unit;
      long.textContent = more; // A small screen leaves this part out.
      small.append(long);
      title.append(name, small);
      cells.forEach((c, i) => { c.textContent = values[i]; c.className = `${i ? "b" : "a"}${row === 0 && !race.solo && facts.every(Boolean) && facts[i].time_s < facts[1 - i].time_s ? " best" : ""}`; });
      box.append(title, ...cells);
      $("#facts").append(box);
    });
    stage.marks.set(marks(event, stretch, race.racing.map(({ run }) => run), facts));
    if (segment && !race.solo && compare.verdict([segment])?.fair) {
      const place = compare.advantage(segment);
      page.told = { ...compare.pedals(segment), widest: place?.gain >= 0.9 ? place : null };
    }
  }
  timeline.pin = page.told.widest ?? null;
  const found = race.solo ? null : compare.finding();
  page.fix = found;
  timeline.fix = found;
  timeline.nameOf = words.nameOf;
  timeline.others = page.everyone ? event.tracks.filter((t) => t !== a && t !== b).map((t) => ({ track: t, gap: t.timeAtStation.map((v, i) => v - b.timeAtStation[i]) })) : [];
  const time = $("#time");
  time.setAttribute("aria-valuemin", 0);
  time.setAttribute("aria-valuemax", Math.round(event.course.length_m));
  for (const [name, on] of Object.entries({ corner: inCorner, charts: charted(), brief: page.brief, solo: race.solo, everyone: page.everyone })) document.body.classList.toggle(name, on);
  $("#all").setAttribute("aria-pressed", String(page.everyone));
  $("#charts").setAttribute("aria-pressed", String(page.charts));
  for (const node of $("#dial").children) node.setAttribute("aria-pressed", String(node.dataset.view === page.view));
  const place = inCorner ? segments.indexOf(stretch.sections[0]) : -1;
  put($("#place span"), segment ? `${segment.number} of ${segments.length}` : inCorner && !race.solo ? compare.advice(shownIds())?.tag ?? "" : "");
  $("#before").disabled = place <= 0;
  $("#after").disabled = inCorner && segments.indexOf(stretch.sections.at(-1)) === segments.length - 1;
  document.querySelectorAll("#live .who").forEach((n, i) => { n.classList.toggle("armed", i === page.armed); n.setAttribute("aria-pressed", String(i === page.armed)); n.setAttribute("aria-label", `${race.slots[i].run.label}. The next run that you choose takes this place.`); });
  put($("#event span"), event.name);
  speak();
  if (page.brief) nextRun.show(page.id, event, page.subject, page.metric);
  sceneLabels();
}

/** On a tall screen the names stand beside the course. The way out has them on one side and the way back on the other. */
function outer(s) {
  return wide() ? "up" : (s < event.course.length_m / 2) === (page.outside < 0) ? "right" : "left";
}

/** 1 when the outer side of the course is on the left of the driver, and -1 when it is on the right. */
function outsideOf({ course }) {
  let area = 0;
  course.points.forEach(([x, z], i, all) => { const [px, pz] = all[(i + 1) % all.length]; area += x * pz - px * z; });
  return area > 0 ? 1 : -1;
}

/** The names that stay while the race goes on. The names of the cars are put with every picture. */
let fixed = [];
function sceneLabels() {
  fixed = [];
  const { stretch, a, b } = race;
  if (stretch.kind !== "course") {
    fixed = markLabels(event, stretch, race.racing.map(({ run }) => run), page.facts, page.metric, page.told, words.nameOf);
    if (page.view !== "above") fixed = fixed.filter(({ key }) => !/entry|exit/.test(key));
    return;
  }
  if (page.view !== "above") return;
  const { start, finish } = event.gates;
  fixed.push({ key: "start", x: start.x, z: start.z, rank: 3, content: [{ text: "Start" }], side: outer(0) }, { key: "finish", x: finish.x, z: finish.z, rank: 3.5, content: [{ text: "Finish" }], side: outer(1e4) });
  if (page.everyone || race.solo) return;
  if (page.fix) {
    const { start_m, end_m, tag, amount: text } = page.fix;
    const at = event.course.at((start_m + end_m) / 2);
    fixed.push({ key: "fix", x: at.x, z: at.z, rank: 0, kind: "fix", side: outer((start_m + end_m) / 2), tap: () => act(() => actions.open(page.fix.segment_ids)), content: [{ text: tag }, { text }] });
  }
  // The four largest differences are enough. The strip under the picture has all of them.
  event.segments.map((g) => ({ g, told: compare.verdict([g]) })).filter(({ told }) => told?.fair).map(({ g, told }) => ({ g, d: told.diff_s })).filter(({ d }) => Math.abs(d) >= 0.05).sort((p, q) => Math.abs(q.d) - Math.abs(p.d)).slice(0, 4).forEach(({ g, d }, i) => {
    const s = g.apex_m ?? (g.start_m + g.end_m) / 2;
    const at = event.course.at(s);
    fixed.push({ key: `corner ${g.id}`, x: at.x, z: at.z, rank: 1 + i / 10, side: outer(s), tap: () => act(() => actions.corner(g.id)), content: [{ text: words.nameOf(g) }, { text: Math.abs(d).toFixed(2), kind: d > 0 ? "b" : "a" }] });
  });
}

// ---------- What a person can do ----------
/** A person did something, so the opening does not move the camera any more, and the path of the sun closes. */
function act(action) { page.opening = null; hours.turn(false); return action(); }

const day = new Day($("#day"), {
  choose: (id) => act(() => actions.choose(id)),
  wake: (track) => { page.wake = track; timeline.others.forEach((o) => { o.awake = o.track === track; }); wakeUp(); },
  about,
});
const timeline = new Timeline($("#time"), race, {
  seek: (s) => { race.seek(race.clockAt(s)); wakeUp(); },
  corner: (id) => act(() => actions.corner(id)),
  /** A finger holds the time (true), leaves it (false), or is on the strip (null). */
  held: (on) => {
    page.opening = null;
    if (on !== null) {
      if (on) { timeline.resume = race.playing; race.playing = false; } else race.playing = timeline.resume;
      rig.hold(on);
    }
    wakeUp();
  },
});
const charts = new Charts($("#traces"), $("#grip"), race, timeline);
const nextRun = new NextRun($("#brief"), store, {
  play: (a, b, segment_ids) => act(() => { actions.runs(event.track(a), event.track(b)); return actions.open(segment_ids); }),
  corner: (id, a, b) => act(() => { if (b !== a) actions.runs(event.track(a), event.track(b)); return actions.open([id]); }),
  writing: () => { stay(); news(); },
});
const hours = new Hours($("#sun"), $("#hours"), {
  move: (to) => { page.hour = to; remember("hour", to); wakeUp(); },
  turned: () => { texts = null; wakeUp(); },
});

/** Remember what the driver looks at. The newest run with its own rival is no choice, because then the page follows the storage, but a driver who writes a plan stays at its run. */
function stay() {
  if (!event) return;
  const { a, b } = race;
  const key = (run) => run.recording_key;
  const newest = event.raw.runs.at(-1);
  const own = defaultPair(event, newest);
  const follows = page.id === store.list[0]?.[0] && page.subject === newest && own.a === a && own.b === b && !nextRun.writing;
  page.shown = follows ? null : { event: page.id, subject: key(page.subject), a: key(a.run), b: key(b.run) };
}

/** The driver chose what to see, so the page tells them only of runs that come after this moment. */
function hold() {
  stay();
  page.known = newestKey();
  news();
}

const newestKey = () => { const [id, doc] = store.list[0] ?? []; return `${id} ${doc?.runs.at(-1)?.recording_key}`; };

/** The two runs for the brief of a run. A run without a complete recording lets the newest complete one race. */
function defaultPair(next, run) {
  const a = next.track(run.id) ?? next.tracks.at(-1);
  const b = next.track(next.raw.briefs[a.id].target?.run_id) ?? next.tracks.findLast((t) => t !== a) ?? a;
  return { a, b };
}

const actions = {
  play() {
    if (race.clock >= race.window[1] - 0.05) race.seek(race.window[0]);
    race.playing = true;
    wakeUp();
  },
  pause() { race.playing = false; wakeUp(); },
  /** Show a part of the course. The cars drive to it while the camera flies. */
  part(stretch, view) {
    race.setStretch(stretch, stretch.kind === "course" ? race.a.timeAt(race.slots[0].station) : race.window[0]);
    if (stretch.kind !== "course") race.clock = race.window[0];
    page.view = view;
    follow.set = false;
    describe(); fly(); wakeUp();
  },
  corner(id) { this.open([id]); },
  /** Open a section or a row of sections. Coming from the whole course it is shown from above, and a step from corner to corner keeps the view. */
  open(ids) {
    const sections = event.segments.filter((g) => ids.includes(g.id));
    if (page.brief && !besideBrief()) { page.brief = false; nextRun.close(); }
    if (race.stretch.kind === "course") page.wholeView = page.view;
    race.playing = race.playing || !calm.matches;
    this.part(partOf(sections), race.stretch.kind === "course" ? "above" : page.view);
  },
  whole() { this.part(race.whole, page.wholeView); },
  view(name) {
    page.view = name;
    follow.set = false;
    describe(); fly(); wakeUp();
  },
  /** Put one run into the chosen place. A run that is in the other place changes sides. A run that cannot race opens its brief. */
  choose(id) {
    const track = event.track(id);
    if (!track) {
      page.subject = event.raw.runs.find((r) => r.id === id);
      hold();
      return this.brief(true);
    }
    const pair = [race.a, race.b];
    const { armed } = page;
    page.armed = 1;
    if (pair[1 - armed] === track) pair.reverse(); else pair[armed] = track;
    this.runs(...pair);
  },
  /** The driver chose two runs. The brief is the one of the first. */
  runs(a, b) { enter(a, b, a.run); hold(); },
  allRuns(on) { page.everyone = on; describe(); fly(0.9, true); wakeUp(); },
  charts(on) { page.charts = on; if (on && page.brief) { page.brief = false; nextRun.close(); } describe(); fly(0.9); wakeUp(); },
  /** Open the brief. The camera shows the stretch to fix beside it. */
  brief(on) {
    page.brief = on;
    if (on) page.charts = false;
    const { subject } = page;
    const brief = event.raw.briefs[subject.id];
    if (on && brief.fix && race.a.run === subject && race.b.id === brief.target.run_id && race.stretch.kind === "course") {
      page.wholeView = page.view;
      race.playing = !calm.matches;
      this.part(partOf(event.segments.filter((g) => brief.fix.segment_ids.includes(g.id))), "above");
    } else { describe(); fly(0.9); wakeUp(); }
    if (!on) nextRun.close();
    (on ? $("#brief .close") : $("#next")).focus({ preventScroll: true });
  },
  units() {
    page.metric = !page.metric;
    remember("units", page.metric ? "metric" : "imperial");
    if (!event) return;
    words = wording(event.raw, page.metric);
    describe(); wakeUp();
  },
};

/** A row of sections as the shown part of the course. What it means for the two runs is found when it is said, because the runs can change. */
const partOf = (sections) => ({ kind: "part", sections, start_m: sections[0].start_m, end_m: sections.at(-1).end_m });

/** Put two runs into the race. `subject` is the run of the brief. */
function enter(a, b, subject) {
  [a, b].forEach((t, i) => race.setRun(i, t));
  if (calm.matches) race.slots.forEach((s) => { s.share = 1; s.before = null; });
  stage.old = true;
  page.subject = subject;
  describe(); fly(0.9, true); wakeUp();
}

function stepCorner(by) {
  const { stretch } = race;
  const list = event.segments;
  if (stretch.kind === "course") return actions.corner(event.segmentAt(clamp(race.slots[0].station, 0, event.course.length_m - 0.1)).id);
  const next = list[(by > 0 ? list.indexOf(stretch.sections.at(-1)) : list.indexOf(stretch.sections[0])) + by];
  if (next) actions.corner(next.id);
}

/** A tap on a name or on the road opens the corner there. After a turn of the view a tap returns it. */
function tapScene(px, py) {
  page.opening = null;
  if (!$("#menu").hidden) return menu(false);
  if (hours.open) return hours.turn(false);
  const name = labels.under(px, py);
  if (name) return name();
  if (rig.touched) return fly(0.8);
  if (race.stretch.kind !== "course" || page.view !== "above") return;
  let best = { d: 40 };
  const p = new THREE.Vector3();
  for (let s = 0; s < event.course.length_m; s += 4) {
    const { x, z } = event.course.at(s);
    p.set(x, 0, z).project(stage.picture.camera);
    const d = Math.hypot((p.x + 1) / 2 * win.w - px, (1 - p.y) / 2 * win.h - py);
    if (d < best.d && p.z < 1) best = { d, s };
  }
  if (best.s !== undefined) actions.corner(event.segmentAt(best.s).id);
}

// ---------- The events ----------
let removing = null; // The event that the driver was asked about.
function menu(on) {
  const box = $("#menu");
  box.hidden = !on;
  $("#event").setAttribute("aria-expanded", String(on));
  if (!on) { removing = null; return; }
  const focused = box.contains(document.activeElement);
  const el = (tag, text, className = "") => { const node = document.createElement(tag); node.textContent = text; if (className) node.className = className; return node; };
  const button = (className, action, ...content) => { const node = el("button", "", className); node.type = "button"; node.append(...content); node.onclick = action; return node; };
  const date = (iso) => new Date(`${iso}T12:00`).toLocaleDateString("en", { day: "numeric", month: "short", year: "numeric" });
  const rows = [...store.list, ...store.strange].map(([id, doc]) => {
    const row = el("div", "", "row");
    if (removing === id) {
      row.append(el("p", `Remove ${doc.name} and its plans from this page?`), button("keep", () => { removing = null; menu(true); }, "Keep it"), button("", () => { menu(false); act(() => store.remove(id, say)); }, "Remove it"));
      return row;
    }
    const readable = store.list.some(([known]) => known === id);
    const open = !readable ? el("p", `${doc.name} comes from another version of the app. Copy it again in Apex Hunter.`) : button("open", () => { menu(false); act(() => see(id)); }, outline(doc.course.centerline_xy), el("b", doc.name), el("span", `${date(doc.date)} · ${doc.runs.length} ${doc.runs.length === 1 ? "run" : "runs"}`));
    if (readable) open.setAttribute("aria-pressed", String(id === page.id));
    row.append(open);
    if (store.plansKnown) { const away = button("away", () => { removing = id; menu(true); }, "Remove"); away.setAttribute("aria-label", `Remove ${doc.name}`); row.append(away); }
    return row;
  });
  box.replaceChildren(...rows, button("wide", () => { menu(false); add(true); }, "Add an event"),
    button("wide", () => { menu(false); actions.units(); }, page.metric ? "Show mph and feet" : "Show km/h and metres"));
  if (removing) box.querySelector(".keep").focus(); else if (focused) box.querySelector("button").focus();
}

/** Open an event at its newest run. */
function see(id) {
  page.shown = id === store.list[0][0] ? null : { event: id };
  page.known = newestKey();
  sync();
}

/** The course as a small drawing. */
function outline(line) {
  const NS = "http://www.w3.org/2000/svg";
  const [svg, path] = ["svg", "path"].map((tag) => document.createElementNS(NS, tag));
  const [xs, ys] = [0, 1].map((k) => line.map((p) => p[k]));
  const [x0, y1] = [Math.min(...xs), Math.max(...ys)];
  const scale = Math.min(76 / (Math.max(...xs) - x0), 40 / (y1 - Math.min(...ys)));
  svg.setAttribute("viewBox", `-2 -2 80 ${(y1 - Math.min(...ys)) * scale + 4}`);
  svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", line.filter((_, i) => i % 6 === 0).map(([x, y], i) => `${i ? "L" : "M"}${((x - x0) * scale).toFixed(1)} ${((y1 - y) * scale).toFixed(1)}`).join(""));
  svg.append(path);
  return svg;
}

/** The field for a copy from the app. Without an event it is the whole page. */
function add(on) {
  const before = !$("#add").hidden;
  $("#add").hidden = !on;
  $("#add .close").hidden = !store.list.length;
  const names = store.strange.map(([, doc]) => doc.name).join(" and ");
  put($("#add .strange"), names && !store.list.length ? `${names} ${store.strange.length === 1 ? "comes" : "come"} from another version of the app. Copy the event again.` : "");
  if (on && !before) $("#paste").focus({ preventScroll: true });
}

/** A short message that goes away by itself. */
let saying = 0;
function say(text) {
  put($("#said"), text);
  $("#said").classList.add("on");
  clearTimeout(saying);
  saying = setTimeout(() => $("#said").classList.remove("on"), 7000);
}

async function take(copy) {
  add(true);
  const id = await store.take(copy, say);
  if (!id) return;
  add(false);
  see(id);
}

/** The words about the connection, and the way to a run that came after the driver chose what to see. */
function news() {
  put($("#link span"), store.linkText);
  $("#link").hidden = !store.linkText;
  $("#link button").hidden = !store.ended;
  const [id, doc] = store.list[0] ?? [];
  const run = doc?.runs.at(-1);
  const here = event && page.id === id && page.subject?.recording_key === run?.recording_key;
  $("#newer").hidden = !event || !run || here || store.missing > 0 || page.known === newestKey();
  if (!run) return;
  put($("#newer"), id === page.id ? `Show ${run.label}` : "Newest run");
  $("#newer").setAttribute("aria-label", `Show ${run.label} of ${doc.name}`);
}

/** Follow the storage. The page opens the newest run by itself, and it stays at a run that the driver chose or writes a plan for. */
function sync() {
  const chosen = store.list.find(([id]) => id === page.shown?.event) ? page.shown : null;
  const [id, doc] = store.list.find(([known]) => known === (chosen?.event ?? store.list[0]?.[0])) ?? [];
  const replays = store.motion(doc);
  if (!$("#menu").hidden) menu(true);
  if (!doc) {
    close(null, store.link.events === "current" ? "" : store.linkText || "Loading your events.");
    add(store.link.events === "current");
    return news();
  }
  news();
  if (!doc.runs.length) return close(id, "This event has no run that counts yet.");
  if (store.missing) return page.id === id && event ? undefined : close(id, `Loading the runs. ${doc.replays.length - store.missing} of ${doc.replays.length} are here.`); // The older analysis stays on the screen.
  if (models.get(id)?.doc !== doc) models.set(id, { doc, event: openEvent(doc, replays) });
  const next = models.get(id).event;
  if (!next.tracks.length) return close(id, "No run of this event has a complete recording, so none can race.");
  wait("");
  const found = (key) => (key ? sameRecording({ recording_key: key }, doc.runs) : null);
  const subject = found(chosen?.subject) ?? doc.runs.at(-1);
  const pair = defaultPair(next, subject);
  const kept = ["a", "b"].map((place) => next.track(found(chosen?.[place])?.id));
  if (kept.every(Boolean)) [pair.a, pair.b] = kept; // Without one of them, the subject gets its usual opponent.
  if (next !== event) return show(id, next, subject, pair);
  if (page.subject !== subject || race.a !== pair.a || race.b !== pair.b) enter(pair.a, pair.b, subject);
  else if (page.brief) nextRun.render();
  news();
}

/** Show no event, and say why. */
function close(id, text) {
  if (event) nextRun.clear();
  page.id = id;
  page.coming = page.opening = null;
  page.brief = false;
  event = null;
  put($("#event span"), store.events.size ? "Events" : "");
  ready(false);
  wait(text);
}

/** While no event is open, nobody can use the controls of the race. */
function ready(on) {
  document.body.classList.toggle("ready", on);
  for (const node of document.querySelectorAll("#deck, .say, #place, .step, #back, #sun, #next, #views, #brief")) node.inert = !on;
  if (!on) hours.turn(false);
}

function wait(text) { put($("#wait"), text); }

/** Give an event and two of its runs to every part of the page. */
function use(next, run, a, b) {
  event = next;
  words = wording(event.raw, page.metric);
  page.subject = run;
  page.outside = outsideOf(event);
  way = waysideOf(event);
  race.setEvent(event, a, b);
  stage.setEvent(event);
  day.setEvent(event);
}

/** Open an event, or the same event again with new facts. */
async function show(id, next, run, { a, b }) {
  if (event && page.id === id && sameRecording(page.subject, [run])) { // The same run with new facts, so the race goes on where it is.
    const { stretch, clock, playing } = race;
    const ids = stretch.kind === "course" ? [] : shownIds();
    use(next, run, a, b);
    const sections = event.segments.filter((g) => ids.includes(g.id));
    if (sections.length && sections.length === ids.length) race.setStretch(partOf(sections), 0);
    race.playing = playing;
    race.seek(clock);
    describe(); news(); fly(0.8, true); wakeUp();
    return;
  }
  const first = !event;
  ready(false);
  race.playing = false;
  const mine = page.coming = {};
  page.id = id;
  if (first) {
    wait("Drawing the course.");
    await Promise.all([stage.ready, document.fonts.ready]); // The names are measured, so their font must be here.
  } else if (!calm.matches) await new Promise((r) => setTimeout(r, 380));
  if (page.coming !== mine) return; // Another event took its place, or none is left.
  page.coming = null;
  page.opening = mine;
  wait("");
  add(false);
  nextRun.clear();
  use(next, run, a, b);
  Object.assign(page, { view: "above", wholeView: "trackside", everyone: false, charts: false, brief: false, armed: 1 });
  timeline.view = null;
  rig.shown = null;
  headline.key = null;
  describe(); news();
  race.clock = 0;
  race.step(0);
  fly(0);
  if (calm.matches) page.opening = null;
  else {
    // The camera first looks over the start to the setting sun, and it rises while the light runs along the course.
    const { start } = event.gates, west = AIR.uWest.value;
    rig.shown = { ...abovePose(), x: start.x, z: start.z, az: Math.atan2(-west.x, -west.y), el: 0.045, dist: 90 };
    rig.go(LIVE.above, REVEAL_S + 0.5);
    reveal = 0;
    setTimeout(() => {
      if (page.opening !== mine) return;
      page.view = "trackside";
      race.seek(race.window[0]);
      race.playing = true;
      describe();
      fly(DIVE_S);
      setTimeout(() => { if (page.opening === mine) page.opening = null; }, 6000);
      wakeUp();
    }, (REVEAL_S + LOOK_S) * 1000);
  }
  ready(true);
  wakeUp();
}

// ---------- One picture ----------
let last = 0;
let running = false;
function wakeUp() {
  if (running) return;
  running = true;
  last = performance.now();
  requestAnimationFrame(draw);
}

const slow = { sum: 0, late: 0, count: 0 };
/** A phone whose graphics are too slow gets fewer pixels. A long time between two pictures is not enough to know that, because the page can need the time itself, and Safari gives an embedded page only 30 pictures per second to save power. So the graphics card must also be `late` in most of them, which means that it is still busy with the last picture. */
function watchSpeed(ms, late) {
  slow.sum += Math.min(ms, 120); slow.count++; // One pause of the page weighs no more than a slow picture.
  if (late) slow.late++;
  if (slow.count < 50) return;
  const { sum, late: often, count } = slow;
  const { picture } = stage;
  const least = Math.min(1.5, devicePixelRatio);
  Object.assign(slow, { sum: 0, late: 0, count: 0 });
  if (sum / count > 21 && often > count / 2 && picture.pixelRatio > least) picture.resize(win.w, win.h, Math.max(least, picture.pixelRatio - 0.25));
}

/** One picture. First the state moves and the scene is drawn. Then the page is written, and the charts are drawn last, because their words make the browser find the style of the page. So it finds the style and the layout once. */
function draw(now) {
  const dt = clamp((now - last) / 1000, 0.001, 0.1);
  watchSpeed(now - last, stage.picture.late);
  last = now;
  if (!event || !win.w || !win.h) { running = false; return; } // A window without a size shows nothing. resize() starts again.
  const quick = calm.matches;
  const turns = page.hour_now !== page.hour;
  if (turns) {
    // The light keeps up with a finger, and it glides to a place that was tapped.
    const from = page.hour_now ?? page.hour, way = page.hour - from;
    page.hour_now = quick || Math.abs(way) < 0.002 ? page.hour : from + way * (1 - Math.exp(-dt * (hours.held ? 18 : 5)));
    stage.setHour(page.hour_now);
    setLook(page.hour_now);
  }
  if (reveal < 1) reveal = Math.min(1, reveal + dt / REVEAL_S);
  stage.old = race.step(quick && race.jump.share < 1 ? 9 : dt) || stage.old;
  rig.step(dt);

  // The place that the camera follows in a long corner.
  const [sa, sb] = race.slots.map((s) => s.state);
  const goal = { x: (sa.x + sb.x) / 2, z: (sa.z + sb.z) / 2 };
  let follows = false;
  if (!follow.set || quick) Object.assign(follow, goal, { set: true });
  else {
    const f = 1 - Math.exp(-dt * 3.2);
    follow.x += (goal.x - follow.x) * f; follow.z += (goal.z - follow.z) * f;
    follows = page.view === "above" && race.stretch.kind !== "course" && Math.hypot(goal.x - follow.x, goal.z - follow.z) > 0.08;
  }
  rig.place();
  const { shown: view } = rig;
  const metre = 2 * view.dist * Math.tan(view.fov * RAD / 2) / win.h;
  const whole = race.stretch.kind === "course";
  let busy = stage.draw({ race, dt, quick, metre, reveal, everyone: page.everyone, metric: page.metric, wake: page.wake, fix: whole ? page.fix : null,
    lean: page.view === "above" && !wide() ? 0.86 * page.outside : 0, height: win.h * (page.view === "above" ? (wide() ? 0.095 : 0.062) : 0.12) });
  stage.picture.render();
  busy = timeline.step(dt, quick) || busy;

  if (turns) { writeLook(); hours.draw(page.hour_now, page.hour); }
  if (document.body.classList.toggle("playing", race.playing) !== draw.playing) {
    draw.playing = race.playing;
    $("#play").setAttribute("aria-label", race.playing ? "Pause" : "Play");
  }
  $("#back").classList.toggle("on", rig.touched && !rig.moving);
  numbers();
  if (page.everyone && race.playing) day.live(behind(), dt);
  else if (day.moving) describe();
  speak();
  if (!texts) readTexts();
  drawLabels(metre, sa, sb); // The names come after the other words, because a new one is measured.
  timeline.draw();
  if (charted()) charts.draw(page.metric);

  if (turns || race.playing || !race.settled || rig.moving || rig.loose > 0 || busy || follows || reveal < 1 || labels.restless) requestAnimationFrame(draw);
  else {
    running = false;
    $("#time").setAttribute("aria-valuenow", Math.round(race.slots[0].station));
    $("#time").setAttribute("aria-valuetext", [words.segmentAt(race.slots[0].station), gapNode.textContent, aheadNode.textContent].filter(Boolean).join(", "));
  }
}

/** How far each run is behind the first one, at the place where the first car is now. The large gap is measured at the same place. */
function behind() {
  const { start_m, end_m } = race.stretch;
  const s = clamp(race.a.stationAt(race.timeOf(race.a)), start_m, end_m);
  const times = event.tracks.map((t) => [t.id, t.timeAt(s) - t.timeAt(start_m)]);
  const least = Math.min(...times.map(([, v]) => v));
  return Object.fromEntries(times.map(([id, v]) => [id, v - least]));
}

const spot = new THREE.Vector3();
function onScreen(x, y, z) {
  spot.set(x, y, z).project(stage.picture.camera);
  return spot.z < 1 ? [(spot.x + 1) / 2 * win.w, (1 - spot.y) / 2 * win.h] : null;
}

const line = { stretch: null, places: [] };
/** Places along the shown part of the course. Names stay off the drawn lines where they can. */
function placesAlong(stretch) {
  if (line.stretch !== stretch) {
    const { start_m: from, end_m: to } = stretch;
    Object.assign(line, { stretch, places: [] });
    for (let s = from; s <= to; s += (to - from) / 140) line.places.push(event.course.at(s));
  }
  return line.places;
}

/** The names of the scene. They hide while the camera flies, so that nobody has to read a moving word. */
function drawLabels(metre, sa, sb) {
  const { stretch, slots } = race;
  if (!rig.moving && reveal === 1) for (const label of fixed) labels.put(label.key, label);
  const near = Math.hypot(sa.x - sb.x, sa.z - sb.z);
  const carPx = CAR.length / metre;
  const taken = [...texts];
  if (reveal === 1 && race.shutter > 0.3) {
    race.racing.forEach(({ run, state }, i) => {
      const at = carPx > 26 && onScreen(state.x, 0.7, state.z);
      if (at) taken.push({ x0: at[0] - carPx * 0.42, x1: at[0] + carPx * 0.42, y0: at[1] - carPx * 0.2, y1: at[1] + carPx * 0.2 });
      labels.put(i ? "b" : "a", { x: state.x, y: carPx > 26 ? 1.6 : 0.7, z: state.z, rank: i ? 0.6 : 0.5, kind: "car", far: 5, content: [{ text: run.label, kind: i ? "b" : "a" }], side: i && near < 60 && carPx < 80 ? "down" : "up" });
    });
    if (page.everyone && !rig.moving) for (const t of event.tracks) {
      if (t === race.a || t === race.b) continue;
      const at = t.at(race.timeOf(t), {});
      labels.put(t.id, { x: at.x, y: 1.5, z: at.z, rank: page.wake === t ? 0.8 : 8, kind: "car tag", far: 2, content: [{ text: page.wake === t ? t.label : t.label.replace("Run ", ""), kind: "dim" }] });
    }
  }
  labels.sweep();
  labels.place(stage.picture.camera, free, win.w, win.h, taken, page.view === "above" && !rig.moving ? placesAlong(stretch) : []);
}

// ---------- Start ----------
function resizeCharts() {
  if (timeline.width !== $("#time").clientWidth || timeline.height !== $("#time").clientHeight || charts.height !== $("#traces").clientHeight) { timeline.resize(); charts.resize(); }
}

function resize() {
  Object.assign(win, { w: innerWidth, h: innerHeight });
  frames.clear(); // The pictures for another window are of no use now.
  stage.picture.resize(win.w, win.h, Math.min(2, devicePixelRatio || 1));
  timeline.resize();
  charts.resize();
  if (event) wakeUp();
}

for (const [view, name] of Object.entries(VIEWS)) {
  const node = document.createElement("button");
  node.type = "button";
  node.dataset.view = view;
  node.textContent = name;
  node.onclick = () => act(() => actions.view(view));
  $("#dial").append(node);
}
const on = (selector, action) => { $(selector).onclick = () => act(action); };
const goOrStop = () => (race.playing ? actions.pause() : actions.play());
on("#play", goOrStop);
on("#rate", () => {
  const next = RATES[(RATES.findIndex(([r]) => r === race.rate) + 1) % RATES.length];
  [race.rate, $("#rate").textContent] = next;
});
on("#before", () => stepCorner(-1));
on("#after", () => stepCorner(1));
on("#leave", () => actions.whole());
on("#back", () => fly(0.8));
on("#all", () => actions.allRuns(!page.everyone));
on("#charts", () => actions.charts(!page.charts));
on("#next", () => actions.brief(true));
on("#brief .close", () => actions.brief(false));
on("#newer", () => see(store.list[0][0]));
on("#event", () => menu($("#menu").hidden));
$("#sun").onclick = () => { menu(false); hours.turn(!hours.open); }; // It does not stop the opening.
on("#link button", () => store.connect());
on("#add .close", () => add(false));
document.querySelectorAll("#live .who").forEach((node, i) => { node.onclick = () => act(() => { page.armed = i; describe(); }); });
$("#gl").addEventListener("pointerdown", () => { page.opening = null; });
$("#gl").addEventListener("pointermove", (e) => { if (e.pointerType === "mouse" && !e.buttons) $("#gl").classList.toggle("over", Boolean(labels.under(e.clientX, e.clientY))); });
document.addEventListener("pointerdown", ({ target }) => { // The scene closes both with a tap, so that a drag can turn the view beside them.
  if (!$("#menu").hidden && !target.closest("#menu, #event, #gl")) menu(false);
  if (!target.closest("#hours, #sun, #gl")) hours.turn(false);
});
document.addEventListener("paste", (e) => {
  const copy = parsed(e.clipboardData.getData("text"));
  if (e.target.id === "planText" && !copy?.race_day) return;
  e.preventDefault();
  act(() => take(copy));
});
$("#paste").addEventListener("input", (e) => { e.target.value = ""; }); // Only a paste counts here.
addEventListener("keydown", (e) => {
  if (e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key === "Escape" && hours.open) { hours.turn(false); return $("#sun").focus(); }
  if (e.key === "Escape") return act(() => {
    if (!$("#menu").hidden) menu(false);
    else if (!$("#add").hidden) { if (store.list.length) add(false); }
    else if (event && page.brief) actions.brief(false);
    else if (event && race.stretch.kind !== "course") actions.whole();
  });
  if (e.target.tagName === "TEXTAREA" || !event) return;
  const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (e.key === " " && e.target.tagName !== "BUTTON") { e.preventDefault(); page.opening = null; goOrStop(); } // The path of the sun stays open, because the race goes on beside it.
  else if (move && e.shiftKey) act(() => stepCorner(move));
  else if (move) { e.preventDefault(); act(() => { race.playing = false; race.seek(race.clock + move * 0.1); wakeUp(); }); }
});
addEventListener("resize", () => { resize(); if (event) { describe(); fly(0, true); } });
$("#gl").addEventListener("webglcontextrestored", () => location.reload()); // A phone can take the graphics away from a page in the background.
addEventListener("online", news);
addEventListener("offline", news);

setLook(page.hour);
writeLook();
resize();
sync();
store.start();

function clamp(v, a, b) { return Math.min(b, Math.max(a, v)); }
