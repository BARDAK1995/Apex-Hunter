/**
 * Drives the dashboard in a headless browser for verify_app.py. Each check prints one JSON line.
 * A check acts like a driver and fails when the page or the server does not hold what it should.
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { cp, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import net from "node:net";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [debugPort, app, workspace, folder, clips] = process.argv.slice(2); // The workspace is a disposable copy.
const CRAZYTAXIWAY = "CrazyTaxiway"; // The newest event. The Fix of its newest run joins three sections.
const SALEM = "Salem TestnTune";
const RACE_DAY = "Race day"; // Clips of two runs that nobody has processed. It exists only with clips.
const BACK_TO_SCHOOL = "BacktoSchool";
const TWO_RUNS = clips ? RACE_DAY : BACK_TO_SCHOOL;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(what, test, limitS = 20) {
  for (const end = Date.now() + 1000 * limitS; Date.now() < end; await sleep(50)) {
    const seen = await test();
    if (seen) return seen;
  }
  throw new Error(`${what} did not come within ${limitS} s.`);
}

// ---------- Browser ----------
const target = await until("The browser", async () => {
  const targets = await fetch(`http://127.0.0.1:${debugPort}/json/list`).then((r) => r.json()).catch(() => []);
  return targets.find((t) => t.type === "page");
});
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => Object.assign(socket, { onopen: resolve, onerror: reject }));

const calls = [];
let problems = []; // Errors that the page reported during the present check.
let requested = []; // Addresses that the page asked for.
let answered = []; // Addresses that the server answered.
let held = []; // Requests that hold() keeps back.

socket.onmessage = ({ data }) => {
  const { id, method, params, result, error } = JSON.parse(data);
  if (id !== undefined) {
    if (error) calls[id].reject(new Error(error.message));
    else calls[id].resolve(result);
  } else if (method === "Runtime.exceptionThrown") {
    problems.push(params.exceptionDetails.exception?.description || params.exceptionDetails.text);
  } else if (method === "Runtime.consoleAPICalled" && params.type === "error") {
    problems.push(params.args.map((a) => a.value ?? a.description).join(" "));
  } else if (method === "Network.requestWillBeSent") {
    requested.push(params.request.url);
  } else if (method === "Network.responseReceived") {
    answered.push(params.response.url);
    // The browser asks for an icon by itself.
    if (params.response.status >= 400 && !params.response.url.endsWith("/favicon.ico")) problems.push(`${params.response.status} ${params.response.url}`);
  } else if (method === "Fetch.requestPaused") {
    held.push(params.requestId);
  }
};

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = calls.push({ resolve, reject }) - 1;
    socket.send(JSON.stringify({ id, method, params }));
  });
}

/** Run a function in the page. The app's store is there as `store` and its messages as `toasts`. */
async function page(fn, ...args) {
  const { result, exceptionDetails } = await send("Runtime.evaluate", {
    expression: `(${fn})(...${JSON.stringify(args)})`, awaitPromise: true, returnByValue: true,
  });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

const exists = (selector) => page((s) => Boolean(document.querySelector(s)), selector);
const text = (selector) => page((s) => document.querySelector(s).textContent.replaceAll("\xa0", " ").trim(), selector);
const click = (selector) => page((s) => document.querySelector(s).click(), selector);
const openTab = (view) => click(`.tab-btn[data-view=${view}]`);
const shown = () => page(() => [store.state.eventId, store.state.view, document.querySelector(".tab-btn.active").dataset.view]);
const type = (words) => send("Input.insertText", { text: words });

/** Put the cursor into a field and select what it holds, so that typing replaces it. */
const enter = (selector) => page((s) => {
  document.querySelector(s).focus();
  document.querySelector(s).select();
}, selector);

const choose = (selector, value) => page((s, v) => {
  const list = document.querySelector(s);
  list.value = v;
  list.dispatchEvent(new Event("change", { bubbles: true }));
}, selector, value);

async function press(key, windowsVirtualKeyCode, modifiers = 0) {
  for (const kind of ["rawKeyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type: kind, key, code: key, windowsVirtualKeyCode, modifiers });
}

const setScreen = (width, height) => send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });

/** Leave the page and wait until the next one is there. */
async function leave(action) {
  await page(() => { window.left = true; });
  await action();
  await until("The next page", () => page(() => !window.left && document.readyState === "complete").catch(() => false));
}

async function start(action) {
  await leave(action);
  await until("The start of the app", () => page(async () => {
    window.store = await import("/js/store.js");
    return Boolean(store.state.bundle);
  }));
  await page(() => {
    window.toasts = [];
    new MutationObserver((changes) => {
      for (const change of changes) for (const toast of change.addedNodes) toasts.push(`${toast.className} ${toast.textContent}`);
    }).observe(document.getElementById("toastStack"), { childList: true });
  });
}

const open = (event, view = "next", address = app) => start(() => send("Page.navigate", { url: `${address}/?event=${encodeURIComponent(event)}&view=${view}` }));

/** Keep the matching requests back. Each call waits for the next one and returns the function that lets it go or cuts it off. */
async function hold(urlPattern) {
  held = [];
  await send("Fetch.enable", { patterns: [{ urlPattern }] });
  return async () => {
    await until(`A request for ${urlPattern}`, () => held.length);
    const requestId = held.shift();
    return (end = "go") => (end === "cut"
      ? send("Fetch.failRequest", { requestId, errorReason: "ConnectionReset" })
      : send("Fetch.continueRequest", { requestId }));
  };
}

// ---------- Server ----------
const at = (event, action) => `/api/events/${encodeURIComponent(event)}/${action}`;

async function api(path, method = "GET", body = undefined) {
  const answer = await fetch(app + path, { method, body: body && JSON.stringify(body) });
  const data = await answer.json();
  assert.ok(answer.ok, `${method} ${path} answered ${JSON.stringify(data)}`);
  return data;
}

/** Another address of the app, whose connections can be cut. */
async function openLine() {
  const { hostname, port } = new URL(app);
  const ends = new Set();
  const line = net.createServer((page) => {
    const server = net.connect(port, hostname);
    for (const [end, other] of [[page, server], [server, page]]) {
      ends.add(end);
      end.on("error", () => {}).on("close", () => { ends.delete(end); other.destroy(); }).pipe(other);
    }
  });
  const listen = (at) => new Promise((resolve) => line.listen(at, hostname, resolve));
  await listen(0);
  const { port: own } = line.address();
  return {
    address: `http://${hostname}:${own}`,
    cut() {
      line.close();
      for (const end of ends) end.destroy();
    },
    restore: () => listen(own),
  };
}

/** Publish a newer analysis with the same sections under the next numbers, as when a rebuilt course has one more section before them. */
async function renumberSections(event) {
  const results = join(workspace, event, "processed", "raceapp");
  const runs = (await readdir(join(results, "runs"))).map((name) => join(results, "runs", name));
  for (const path of [join(results, "event_bundle.json"), ...runs]) {
    const doc = (await readFile(path, "utf8")).replace(/\bseg_(\d+)/g, (_, number) => `seg_${String(Number(number) + 1).padStart(2, "0")}`);
    await writeFile(path, doc.replace(/"generated_iso": *"[^"]*"/, `"generated_iso": "${new Date().toISOString()}"`));
  }
}

/** Publish a newer analysis in which two runs have each other's number. The answer puts the present analysis back. */
async function swapNumbers(event, one, other) {
  const results = join(workspace, event, "processed", "raceapp");
  const saved = join(workspace, "saved analysis");
  await cp(results, saved, { recursive: true });
  const files = (await readdir(join(results, "runs"))).map((name) => join(results, "runs", name));
  for (const path of [join(results, "event_bundle.json"), ...files]) {
    const doc = (await readFile(path, "utf8")).replace(new RegExp(`${one}|${other}`, "g"), (id) => (id === one ? other : one));
    await writeFile(path, doc.replace(/"generated_iso": *"[^"]*"/, `"generated_iso": "${new Date().toISOString()}"`));
  }
  const [first, second, spare] = [one, other, "spare"].map((name) => join(results, "runs", `${name}.json`));
  await rename(first, spare);
  await rename(second, first);
  await rename(spare, second);
  return async () => {
    await jobsEnd(event);
    await cp(saved, results, { recursive: true });
    await rm(saved, { recursive: true });
  };
}

const jobsOf = async (event) => (await api(`/api/jobs?event_id=${encodeURIComponent(event)}`)).jobs;
const jobsEnd = (event) => until(`The end of the jobs of ${event}`, async () => (await jobsOf(event)).every((j) => ["done", "error"].includes(j.status)));

// ---------- Checks ----------
async function check(name, run, { needsClips = false } = {}) {
  const started = Date.now();
  const report = (outcome, note) => console.log(JSON.stringify({ name, outcome, note, seconds: (Date.now() - started) / 1000 }));
  if (needsClips && !clips) {
    report("SKIP", "It needs the clips.");
    return;
  }
  problems = [];
  try {
    await setScreen(1600, 1000);
    const note = await Promise.race([run(), sleep(240000).then(() => { throw new Error("The check did not end within 240 s."); })]);
    assert.equal(problems.join("\n"), "", "The page reported an error.");
    report("PASS", note || "");
  } catch (err) {
    report("FAIL", [err.stack, ...problems].join("\n"));
  }
  await send("Fetch.disable");
}

for (const domain of ["Page", "Runtime", "Network"]) await send(`${domain}.enable`);

await check("The app opens the newest event with its brief", async () => {
  await start(() => send("Page.navigate", { url: app }));
  await until("The brief", () => exists(".nr-fix"));
  assert.deepEqual(await shown(), [CRAZYTAXIWAY, "next", "next"]);
  const { last, fix } = await api(at(CRAZYTAXIWAY, "next-run"));
  assert.ok((await text(".nr-head h1")).startsWith(last.label));
  const headline = await text(".nr-fix h2");
  assert.ok(headline.endsWith(`The net loss is ${fix.kept_s.toFixed(2)} s.`), headline);
  assert.ok(await exists("svg .nr-line-fix") && await exists("svg .nr-line-keep"), "The course map misses a stretch.");
  assert.equal(await page(() => document.querySelector(".kpi-strip").offsetParent), null, "The run summary shows above the brief.");
  return headline;
});

async function typePlan(words) {
  await until("The form", () => exists("#planText"));
  await enter("#planText");
  await type(words);
}

async function savePlan(words) {
  await click("form[data-plan] button");
  await until("The saved plan", () => page((w) => document.querySelector(".nr-plan h2")?.textContent === w, words));
  return (await api(at(CRAZYTAXIWAY, "next-run"))).plan;
}

await check("A plan is saved as plain text and cleared", async () => {
  await open(CRAZYTAXIWAY);
  const { fix } = await api(at(CRAZYTAXIWAY, "next-run"));
  await typePlan("Brake earlier <b>here</b>.");
  const plan = await savePlan("Brake earlier <b>here</b>.");
  assert.deepEqual([plan.text, plan.segment_ids], ["Brake earlier <b>here</b>.", fix.segment_ids]);
  await click("[data-act=clear]");
  await until("The empty form", () => exists("#planText"));
  assert.equal((await api(at(CRAZYTAXIWAY, "next-run"))).plan, null);
});

const cards = () => page(() => [...document.querySelectorAll(".nr-head h1, .nr-head p, .nr-fix h2, .nr-keep h2, .nr-beat h2, .nr-plan h2")].map((el) => el.textContent.trim()));

/** Select Run A and wait for its brief. */
async function pick(run) {
  await choose("#runASelect", run);
  await until(`The brief of ${run}`, () => page((id) => document.querySelector(".nr-head h1")?.textContent.startsWith(`${store.getRunSummary(id).label} ·`), run));
}

await check("A page older than the analysis loads the new one when a run is selected", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_10");
  const seen = await cards();
  await open(CRAZYTAXIWAY); // Now the page does not hold Run 10.
  await renumberSections(CRAZYTAXIWAY);
  await pick("run_10");
  assert.deepEqual(await cards(), seen); // The places are the same, so their names are too.
  assert.equal(await page(() => store.state.bundle.generated_iso), (await api(at(CRAZYTAXIWAY, "bundle"))).generated_iso);
});

await check("Run B on a page older than the analysis is compared on the same sections", async () => {
  await open(CRAZYTAXIWAY, "map");
  const splits = () => text("#segmentWaterfall");
  const before = await splits();
  await choose("#runBSelect", "run_05");
  await until("Run 5", async () => await splits() !== before);
  const seen = await splits();
  await open(CRAZYTAXIWAY, "map");
  await renumberSections(CRAZYTAXIWAY);
  await choose("#runBSelect", "run_05");
  await until("The comparison with Run 5", async () => await splits() === seen, 5);
});

await check("A run is never compared with itself", async () => {
  const runs = () => page(() => [store.state.runAId, store.state.runBId].join());
  await open(CRAZYTAXIWAY, "map"); // Run B is Run 8, the best run.
  await choose("#runASelect", "run_08");
  await until("The change of places", async () => await runs() === "run_08,run_11");
  await choose("#runBSelect", "run_08");
  await until("The change back", async () => await runs() === "run_11,run_08");
});

await check("The optimal lap never becomes Run A", async () => {
  const runs = () => page(() => ["runASelect", "runBSelect"].map((id) => document.getElementById(id).value).join());
  await open(CRAZYTAXIWAY, "map");
  await choose("#runBSelect", "_optimal");
  await until("The optimal lap", async () => await runs() === "run_11,_optimal");
  await choose("#runBSelect", "run_11");
  await click("#btnSwapRuns");
  assert.equal(await runs(), "run_11,_optimal");
  assert.equal(await page(() => toasts.filter((t) => t.includes("Run A must be a recorded run.")).length), 2);
});

await check("The chosen section and the race gate keep their place in a new analysis", async () => {
  await open(CRAZYTAXIWAY, "cockpit");
  const place = () => page(() => {
    const { syncGateMode, zoomRange } = store.state;
    const gate = store.getSegments().find((s) => `seg:${s.id}` === syncGateMode);
    return [store.getActiveSegment().start_m, zoomRange, gate.start_m];
  });
  const id = await page(() => store.getSegments()[7].id);
  await page((section) => store.setSegment(section), id);
  await choose("#compareSyncSelect", `seg:${id}`);
  const seen = await place();
  await renumberSections(CRAZYTAXIWAY);
  await page(() => store.reloadEvent(store.state.eventId));
  assert.notEqual(await page(() => store.state.segmentId), id);
  assert.deepEqual(await place(), seen);
});

await check("A plan from a page older than the analysis is saved for the same place", async () => {
  await open(CRAZYTAXIWAY);
  const { fix } = await api(at(CRAZYTAXIWAY, "next-run"));
  const planned = async (ids) => (await api(at(CRAZYTAXIWAY, "bundle"))).segments.filter((s) => ids.includes(s.id)).map((s) => s.start_m).join();
  const place = await planned(fix.segment_ids);
  await typePlan("Look further ahead.");
  const title = await text(".nr-plan .nr-tag");
  await renumberSections(CRAZYTAXIWAY);
  await click("form[data-plan] button");
  await until("The plan for the same place", async () => {
    const { plan } = await api(at(CRAZYTAXIWAY, "next-run"));
    return plan && await planned(plan.segment_ids) === place;
  });
  await until("The saved plan", async () => await page(() => document.querySelector(".nr-plan h2")?.textContent) === "Look further ahead.");
  assert.equal(await text(".nr-plan .nr-tag"), title);
  await click("[data-act=clear]");
  await until("The empty form", () => exists("#planText"));
});

await check("Typed words are still there after a look at another run", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_10");
  await pick("run_11");
  await typePlan("Look further ahead.");
  const title = await text(".nr-plan .nr-tag");
  await renumberSections(CRAZYTAXIWAY);
  await pick("run_10");
  await pick("run_11");
  assert.deepEqual([await text(".nr-plan .nr-tag"), await page(() => document.getElementById("planText").value)], [title, "Look further ahead."]);
});

const planWords = () => page(() => document.getElementById("planText").value);
const clearPlan = async (run) => api(at(CRAZYTAXIWAY, "next-run"), "PUT",
  { after: (await api(`${at(CRAZYTAXIWAY, "next-run")}?run=${run}`)).last.recording_key, text: "" });

await check("A double click on Save plan leaves the words for another run alone", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_10");
  await typePlan("For Run 10.");
  await pick("run_11");
  await typePlan("For Run 11.");
  await pick("run_10");
  answered = [];
  await page(() => { for (let i = 0; i < 2; i++) document.querySelector("form[data-plan] button").click(); });
  await until("Both answers", () => answered.filter((url) => url.endsWith("/next-run")).length === 2);
  await until("The saved plan", () => page(() => document.querySelector(".nr-plan h2")?.textContent === "For Run 10."));
  await pick("run_11");
  assert.equal(await planWords(), "For Run 11.");
  await clearPlan("run_10");
});

await check("Words typed while a plan is being saved are kept", async () => {
  await open(CRAZYTAXIWAY);
  const saves = await hold("*/next-run");
  await typePlan("Brake later");
  await click("form[data-plan] button");
  const letGo = await saves();
  await type(" at the second cone");
  await page(() => { window.before = store.state.bundle; });
  answered = [];
  await letGo();
  await until("The reload after the save", () => page(() => store.state.bundle !== before));
  await until("The new brief", () => answered.some((url) => url.includes("/next-run?")));
  await sleep(200);
  assert.equal(await planWords(), "Brake later at the second cone");
  assert.equal((await api(at(CRAZYTAXIWAY, "next-run"))).plan.text, "Brake later");
  await clearPlan("run_11");
});

await check("The cones of a card count for its run after a renumbering", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_08");
  const { recording_key } = (await api(`${at(CRAZYTAXIWAY, "next-run")}?run=run_08`)).last;
  const restore = await swapNumbers(CRAZYTAXIWAY, "run_08", "run_09");
  const briefs = await hold("*/next-run*");
  await page(() => store.reloadEvent(store.state.eventId));
  const letGo = await briefs(); // The page has the new analysis, and the card still shows the old one.
  await click("[data-settle] [data-cones='0']");
  const entries = async () => Object.keys(JSON.parse(await readFile(join(workspace, CRAZYTAXIWAY, "configs", "run_overrides.json"), "utf8")).runs);
  await until("The entry", async () => (await entries().catch(() => [])).length);
  assert.deepEqual(await entries(), [recording_key]);
  await letGo();
  await api(at(CRAZYTAXIWAY, "runs/run_08/meta"), "PUT", { recording_key, cone_penalties: null });
  await restore();
});

await check("A cone count that was not saved can be given again", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_08");
  const entries = await hold("*/meta");
  await click("[data-settle] [data-cones='1']");
  const end = await entries();
  await page(() => store.reloadEvent(store.state.eventId));
  await end("cut");
  await until("The notice", () => page(() => toasts.some((t) => t.includes("Run 8 was not saved."))));
  assert.equal(await page(() => document.querySelectorAll("[data-settle] button:disabled").length), 0);
});

await check("Keep leaves out a section where a cone may have been hit", async () => {
  await open(CRAZYTAXIWAY);
  await pick("run_08"); // The rear camera flags a cone in Slalom 3, where this run gained the most.
  const { last, keep, flagged_sections } = await api(`${at(CRAZYTAXIWAY, "next-run")}?run=run_08`);
  assert.ok(flagged_sections.length === 1 && !keep.segment_ids.includes(flagged_sections[0]), JSON.stringify(keep));
  const card = await text(".nr-keep");
  assert.ok(!card.includes("Repeat Slalom 3.") && card.includes("Slalom 3 is left out, because a cone may have been hit there."), card);
  await click("[data-settle=run_08] [data-cones='0']");
  await until("Slalom 3 in Keep", async () => (await text(".nr-keep h2")).startsWith("Repeat Slalom 3."));
  assert.ok(!(await text(".nr-keep")).includes("left out"));
  await api(at(CRAZYTAXIWAY, "runs/run_08/meta"), "PUT", { recording_key: last.recording_key, cone_penalties: null }); // Open again for the next checks.
  await jobsEnd(CRAZYTAXIWAY);
});

const filmsPlay = () => page(() => [...document.querySelectorAll("#videoTiles video")].filter((v) => !v.paused && v.readyState >= 2 && v.currentTime > 0).length === 2);
const cursor = () => page(() => store.state.cursorDist);

await check("Watch it starts both runs at the entry of the stretch", async () => {
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  const { fix, target } = await api(at(CRAZYTAXIWAY, "next-run"));
  await click("[data-act=watch][data-stretch=fix]");
  await until("The playback", clips ? filmsPlay : () => page(() => store.state.playing));
  assert.deepEqual(await page(() => [store.state.view, store.state.runBId, store.state.syncGateMode]),
    [clips ? "video" : "map", target.run_id, `seg:${fix.segment_ids[0]}`]);
  await openTab("next");
  assert.equal(await page(() => store.state.playing), false, "The playback goes on behind the Next run tab.");
});

await check("Watch it stays with its event", async () => {
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  await page(() => store.setRuns(store.state.runAId, "_optimal"));
  const { target } = await api(at(CRAZYTAXIWAY, "next-run"));
  const runs = await hold(`*CrazyTaxiway/runs/${target.run_id}`);
  await click("[data-act=watch][data-stretch=fix]");
  const letGo = await runs();
  await choose("#eventSelect", SALEM);
  await until("Salem", async () => (await shown())[0] === SALEM);
  await letGo();
  await sleep(500);
  assert.deepEqual(await page(() => ["eventId", "view", "segmentId", "zoomRange", "syncGateMode", "playing"].map((key) => store.state[key])),
    [SALEM, "next", null, null, "start", false]);
});

await check("Watch it shows one stretch whatever is pressed while the run loads", async () => {
  const { fix, keep, target } = await api(at(CRAZYTAXIWAY, "next-run"));
  const wait = async () => {
    await open(CRAZYTAXIWAY);
    await until("The brief", () => exists(".nr-fix"));
    await page(() => store.setRuns(store.state.runAId, "_optimal"));
    const runs = await hold(`*CrazyTaxiway/runs/${target.run_id}`);
    await click("[data-act=watch][data-stretch=fix]");
    return [await runs(), runs];
  };
  const shows = async ({ segment_ids: [id], start_m, end_m }) => {
    await until("The playback", () => page(() => store.state.playing));
    assert.deepEqual(await page(() => ["segmentId", "syncGateMode", "zoomRange"].map((key) => store.state[key])), [id, `seg:${id}`, [start_m, end_m]]);
  };

  let [first] = await wait();
  const { segments } = await api(at(CRAZYTAXIWAY, "bundle"));
  await page((id) => store.setSegment(id), segments.at(-1).id);
  await first();
  await shows(fix);

  let runs;
  [first, runs] = await wait();
  await click("[data-act=watch][data-stretch=keep]"); // The last press counts, also when its answer comes first.
  const second = await runs();
  await second();
  await shows(keep);
  await first();
  await sleep(500);
  await shows(keep);
});

await check("Watch it does not start against a run that was chosen later", async () => {
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  const { target } = await api(at(CRAZYTAXIWAY, "next-run"));
  const { runs } = await api(at(CRAZYTAXIWAY, "bundle"));
  const other = runs.find((r) => ![target.run_id, runs.at(-1).id].includes(r.id)).id;
  await choose("#runBSelect", other);
  await until("Run B", async () => page((id) => store.state.runCache.has(id), other));
  await renumberSections(CRAZYTAXIWAY);
  const bundles = await hold("*CrazyTaxiway/bundle");
  await click("[data-act=watch][data-stretch=fix]");
  const letGo = await bundles();
  await choose("#runBSelect", other);
  await letGo();
  for (const end = Date.now() + 1500; Date.now() < end; await sleep(100)) for (; held.length;) await (await bundles())();
  assert.deepEqual(await page(() => [store.state.runBId, store.state.view, store.state.playing]), [other, "next", false]);
});

await check("Watch it plays the whole stretch on a phone, also after Pause and Play", async () => {
  await setScreen(390, 844);
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  const { fix } = await api(at(CRAZYTAXIWAY, "next-run"));
  const { segments } = await api(at(CRAZYTAXIWAY, "bundle"));
  assert.ok(fix.segment_ids.length > 1, "This check needs a stretch of several sections.");
  await page(() => store.bus.on("cursor:changed", ({ dist }) => { if (store.state.playing) path.push(dist); }));
  await choose("#playbackRate", "2");
  for (const stretch of ["keep", "fix"]) { // Keep stands further down.
    await openTab("next");
    await page((s) => {
      window.path = [];
      document.querySelector(s).scrollIntoView();
      document.querySelector(s).click();
    }, `[data-act=watch][data-stretch=${stretch}]`);
    await until("Both films", filmsPlay);
    const places = await page(() => [...document.querySelectorAll("#videoTiles video")].map((video) => {
      const { left, right, top, bottom } = video.getBoundingClientRect();
      const free = [[left + 2, top + 2], [right - 2, bottom - 2]].every(([x, y]) => document.elementFromPoint(x, y)?.closest("#videoStage"));
      return { left, right, top, bottom, free };
    }));
    assert.ok(places.every((p) => p.free && p.right - p.left > 150), `A film of ${stretch} is not on the screen. ${JSON.stringify(places)}`);
  }

  const lastEntry = segments.find((s) => s.id === fix.segment_ids.at(-1)).start_m;
  await until("The last section", async () => await cursor() > lastEntry);
  await click("#btnPlay");
  const rest = await cursor();
  await sleep(300);
  assert.equal(await cursor(), rest, "Pause did not stop the cars.");
  await click("#btnPlay");
  await until("Both films after the pause", filmsPlay);
  await until("The end of the playback", () => page(() => !store.state.playing));
  const path = [fix.start_m, ...await page(() => window.path)];
  assert.equal(path.at(-1), fix.end_m);
  const back = path.findIndex((place, i) => place < path[i - 1]);
  assert.equal(back, -1, `The playback went back from ${path[back - 1]} to ${path[back]} m.`);
  return `From ${fix.start_m} to ${fix.end_m} m with a pause at ${rest.toFixed(0)} m`;
}, { needsClips: true });

/** True when a canvas is on the screen and holds more than a plain surface. */
const drawn = (id) => page((id) => {
  const canvas = document.getElementById(id);
  if (!canvas.offsetParent || !canvas.width) return false;
  const { data } = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
  return new Set(new Uint32Array(data.buffer)).size > 20;
}, id);

await check("Every tab draws its data and fits a phone", async () => {
  await open(CRAZYTAXIWAY, "map");
  const canvases = { map: ["mapCanvas"], telemetry: ["telemetryCanvas"], cockpit: ["mapCanvas", "telemetryCanvas", "ggCanvas"], paddock: ["sessionTrendsCanvas"] };
  for (const [view, ids] of Object.entries(canvases)) {
    await openTab(view);
    for (const id of ids) await until(`${id} in the tab ${view}`, () => drawn(id));
  }
  assert.match(await text("#mapSlamBadge:not([hidden])"), /Cone-SLAM/);
  assert.ok(await exists("#sessionTrendsAlerts > *"), "The session trends name no alert.");
  await setScreen(390, 844);
  for (const view of await page(() => store.VIEWS)) {
    await openTab(view);
    await sleep(150);
    assert.ok(await page(() => innerWidth === 390 && document.documentElement.scrollWidth <= 390), `The tab ${view} is wider than 390 px.`);
  }
});

await check("A race from a section shows both films side by side", async () => {
  await open(CRAZYTAXIWAY, "cockpit");
  const [last, target] = await page(() => [store.state.runAId, store.state.runBId]);
  assert.ok(target !== "_optimal" && target !== last);
  const section = await page(() => store.getSegments()[4].id);
  const ways = {
    "the playbook": () => click("#heatPlaybookList button[data-action=ghost], #heatPlaybookList button"),
    "Sync Here": () => click("#btnSyncHere"),
    "the sync list": () => choose("#compareSyncSelect", `seg:${section}`),
  };
  for (const [way, act] of Object.entries(ways)) {
    await click("#videoLayoutPills [data-layout=single]");
    assert.equal(await page(() => document.querySelectorAll("#videoTiles video").length), 1);
    await act();
    await until(`The second film from ${way}`, () => page(() => document.querySelectorAll("#videoTiles video").length === 2));
  }
});

await check("Theme, units and shortcuts", async () => {
  await open(CRAZYTAXIWAY, "cockpit");
  const look = () => page(() => [store.state.theme, store.state.units]);
  assert.deepEqual(await look(), ["light", "imperial"]);
  await press("t", 84, 4); // Cmd+T opens a browser tab on a Mac.
  assert.deepEqual(await look(), ["light", "imperial"]);
  await press("t", 84);
  await click("#btnUnits");
  assert.deepEqual(await look(), ["dark", "metric"]);
  await click("#btnTheme");
  await press("u", 85);
  assert.deepEqual(await look(), ["light", "imperial"]);
  // The scrubber moves the cursor by itself, and the shortcuts must still work on it.
  await page(() => document.getElementById("courseScrubber").focus());
  const before = await cursor();
  await press("ArrowRight", 39, 8);
  assert.equal(await cursor(), before + 10);
});

await check("A reload keeps the event and the tab, and Back returns to the tab before", async () => {
  await open(CRAZYTAXIWAY);
  await choose("#eventSelect", SALEM);
  await until("Salem", async () => (await shown())[0] === SALEM);
  await openTab("map");
  await openTab("paddock");
  await start(() => send("Page.reload"));
  assert.deepEqual(await shown(), [SALEM, "paddock", "paddock"]);
  await page(() => history.back());
  await until("The map", async () => (await shown())[1] === "map");
  assert.deepEqual(await shown(), [SALEM, "map", "map"]);
});

const openFilms = () => click("#btnExportVideo");
const filmsHidden = () => page(() => document.getElementById("videoExportModal").hidden);

await check("The event opens although its first answer is lost", async () => {
  const bundles = await hold("*/bundle");
  const opened = open(SALEM);
  await (await bundles())("cut");
  await (await bundles())();
  await opened;
  assert.deepEqual(await shown(), [SALEM, "next", "next"]);
});

await check("An event that cannot be read leaves the choice of another one", async () => {
  const path = join(workspace, SALEM, "processed", "raceapp", "event_bundle.json");
  const saved = await readFile(path);
  await writeFile(path, "{");
  await leave(() => send("Page.navigate", { url: `${app}/?event=${encodeURIComponent(SALEM)}` }));
  await until("The notice", () => page(() => document.getElementById("emptyTitle").textContent === "No event is open"));
  assert.equal(await page(() => document.getElementById("emptyState").hidden || document.getElementById("eventSelect").value), "");
  assert.match(problems.splice(0).join("\n"), /^\d+ \S+\/bundle$/);
  await click("#btnSwapRuns");
  assert.match(await text("#toastStack"), /Run A must be a recorded run\.$/);

  // The first event is still loading when the driver chooses this one.
  const bundles = await hold("*CrazyTaxiway/bundle");
  await leave(() => send("Page.navigate", { url: `${app}/?event=${encodeURIComponent(CRAZYTAXIWAY)}` }));
  const letGo = await bundles();
  await choose("#eventSelect", SALEM);
  await until("The notice", () => page(() => !document.getElementById("emptyState").hidden));
  await letGo();
  await sleep(500);
  assert.equal(await page(() => document.getElementById("emptyTitle").textContent), "No event is open");
  assert.match(problems.splice(0).join("\n"), /^\d+ \S+\/bundle$/);

  await writeFile(path, saved);
  await choose("#eventSelect", SALEM);
  await until("Salem", () => exists(".nr-fix"));
});

await check("Back closes the MP4 dialog of the event before", async () => {
  await open(CRAZYTAXIWAY);
  await choose("#eventSelect", SALEM);
  await until("Salem", async () => (await shown())[0] === SALEM);
  await openFilms();
  assert.equal(await filmsHidden(), false);
  await page(() => history.back());
  await until("The event before", async () => (await shown())[0] === CRAZYTAXIWAY);
  assert.equal(await filmsHidden(), true);
});

await check("A film without camera files is refused", async () => {
  await rm(join(workspace, BACK_TO_SCHOOL, "raw"), { recursive: true, force: true });
  await open(BACK_TO_SCHOOL);
  await openFilms();
  await click("#btnStartVidExport");
  await until("The refusal", () => page(() => toasts.some((t) => t.endsWith("The front-camera clips of Run 2 are not on this computer."))));
  assert.match(problems.splice(0).join("\n"), /^400 \S+\/export-video$/);
  assert.deepEqual((await jobsOf(BACK_TO_SCHOOL)).filter((j) => j.mode === "film"), []);
});

await check("A film that renders is followed after a reload", async () => {
  await open(CRAZYTAXIWAY);
  await openFilms();
  await choose("#vidExpScope", await page(() => store.getSegments()[5].id));
  await choose("#vidExpQuality", "high_1080p"); // Slow enough for a reload.
  await click("#btnStartVidExport");
  const percent = async () => parseInt(await text("#vidExpProgPct"));
  await until("The progress", percent);
  await start(() => send("Page.reload"));
  await openFilms();
  assert.ok(await percent() < 100 && await page(() => document.getElementById("btnStartVidExport").disabled), "The dialog does not show the film.");
  const note = await until("The film", () => page(() => toasts.find((t) => t.includes("MP4 exported"))), 120);
  await until("The film in the list", () => page(() => document.querySelectorAll("#vidExpHistory .vid-exp-row").length === 1));
  assert.equal(await page(() => document.getElementById("btnStartVidExport").disabled), false);
  return note;
}, { needsClips: true });

await check("A lost connection during processing is no failure, and the result appears", async () => {
  const line = await openLine();
  await open(RACE_DAY, "next", line.address);
  await click("#btnEmptyProcess");
  await until("The progress", () => page(() => parseInt(document.getElementById("jobPct").textContent) > 0));
  line.cut();
  await until("The notice", async () => (await text("#jobMessage")) === "The app does not answer. This page tries again.");
  await sleep(4000); // The browser tries again after 3 s, in vain.
  assert.equal(await page(() => document.getElementById("jobBanner").hidden), false);
  assert.equal((await jobsOf(RACE_DAY))[0].status, "running", "The job ended before the line was back.");
  await line.restore();
  await until("The brief of the new run", () => exists(".nr-fix"), 170);
  assert.match(await text(".nr-head h1"), /^Run 2 · 30\.\d+ s$/);
  assert.deepEqual((await page(() => toasts)).filter((t) => t.includes("toast-err")), []);
}, { needsClips: true });

const timeField = (run) => `#runsMatrixBody [data-run-id=${run}] [data-field=official_time_s]`;
const officialTime = async (run) => (await api(at(TWO_RUNS, "bundle"))).runs.find((r) => r.id === run).official_time_s;
const RECALCULATION = clips ? "" : "Without clips the recalculation fails, so only the reload after the entry was checked.";

/** Enter an official time. The page loads the event again after the entry and after the recalculation. Both wait for the returned function. */
async function enterTime(run, seconds) {
  const bundles = await hold("*/bundle");
  await enter(timeField(run));
  await type(seconds);
  await press("Tab", 9);
  return async () => {
    for (const reason of clips ? ["entry", "recalculation"] : ["entry"]) {
      const letGo = await bundles();
      await page(() => { window.before = store.state.bundle; });
      answered = [];
      await letGo();
      await until(`The reload after the ${reason}`, () => page(() => store.state.bundle !== before));
      await until("The new brief", () => answered.some((url) => url.includes("/next-run")));
      await sleep(200);
    }
    await jobsEnd(TWO_RUNS);
  };
}

if (clips) { // A recalculation needs the files that a processing leaves.
  await api(at(TWO_RUNS, "process"), "POST", { mode: "fast" });
  await jobsEnd(TWO_RUNS);
}

await check("An entry for one run leaves a half-typed value of another run alone", async () => {
  await open(TWO_RUNS, "paddock");
  const reload = await enterTime("run_01", "30.5");
  await enter(timeField("run_02"));
  await type("30");
  await reload();
  assert.equal(await officialTime("run_01"), 30.5);
  assert.equal(await officialTime("run_02"), null, "The page saved a value before the driver was done.");
  await type(".25");
  assert.equal(await page((s) => document.querySelector(s).value, timeField("run_02")), "30.25");
  await press("Tab", 9);
  await until("The second entry", async () => await officialTime("run_02") === 30.25);
  await jobsEnd(TWO_RUNS);
  return RECALCULATION;
});

await check("The draft of a plan survives a recalculation", async () => {
  await open(TWO_RUNS, "paddock");
  const reload = await enterTime("run_01", "30.7");
  await openTab("next");
  await until("The form", () => exists("#planText"));
  await enter("#planText");
  await type("Look past");
  await reload();
  await type(" the second cone.");
  assert.equal(await page(() => document.getElementById("planText").value), "Look past the second cone.");
  assert.equal((await api(at(TWO_RUNS, "next-run"))).plan, null);
  return RECALCULATION;
});

// ---------- The race-day page ----------
const standIn = await readFile(new URL("./claude_stand_in.js", import.meta.url), "utf8");
const said = (selector) => page((s) => (document.querySelector(s)?.innerText || "").replace(/\s+/g, " ").trim(), selector);
const every = (selector) => page((s) => [...document.querySelectorAll(s)].map((el) => el.textContent.replace(/\s+/g, " ").trim()), selector);
const has = (name) => page((n) => document.body.classList.contains(n), name);
const calmly = (reduce) => send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: reduce ? "reduce" : "" }] });

/** The race-day page with a stand-in for the storage of Claude. The answer opens it again as after a reload. */
async function openRaceDay({ motion = false } = {}) {
  await setScreen(1280, 800);
  await calmly(!motion);
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `if (location.pathname === "/race_day.html") {${standIn}}` });
  const load = () => leave(() => send("Page.navigate", { url: `${app}/race_day.html` }));
  await load();
  await page(() => localStorage.clear());
  await load();
  await until("The empty page", async () => await said("#addTitle") === "Add an event");
  return load;
}

const paste = (words) => page((data) => {
  const clipboardData = new DataTransfer();
  clipboardData.setData("text", data);
  document.getElementById("paste").dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true, cancelable: true }));
}, words);

/** The copy that the app gave when only the first runs of the day were there. */
async function copyOfFirstRuns(event, count) {
  const path = join(workspace, event, "processed", "raceapp", "event_bundle.json");
  const saved = await readFile(path, "utf8");
  const bundle = JSON.parse(saved);
  const runs = [...bundle.runs].sort((a, b) => (a.start_wall_iso < b.start_wall_iso ? -1 : 1)).slice(0, count);
  await writeFile(path, JSON.stringify({ ...bundle, runs, generated_iso: "2026-01-01T00:00:00+00:00" }));
  try {
    return await api(at(event, "race-day"));
  } finally {
    await writeFile(path, saved);
  }
}

/** Put a run into the race. Place 0 is the run that the page talks about, and place 1 is its rival. */
async function race(label, place = 0) {
  if (await has("brief")) await click("#brief .close");
  await page((l, n) => {
    document.querySelectorAll("#live .who")[n].click();
    [...document.querySelectorAll(".run")].find((run) => run.ariaLabel.startsWith(`${l},`)).click();
  }, label, place);
}

const readBrief = async () => { if (!await has("brief")) await click("#next"); };
const subject = async (run) => (await said("#live .a .name")) === run.label;
const planText = () => page(() => document.getElementById("planText")?.value);
const answer = (name, value) => page((n, v) => (v ? localStorage.setItem(`reads_${n}`, v) : localStorage.removeItem(`reads_${n}`)), name, value);

async function mouse(x, y, ...then) {
  const event = (type, px, py) => send("Input.dispatchMouseEvent", { type, x: px, y: py, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1 });
  await event("mousePressed", x, y);
  for (const [px, py] of then) await event("mouseMoved", px, py);
  await event("mouseReleased", ...(then.at(-1) ?? [x, y]));
}

/** Two frames later the page has taken a new size or a new hour. */
const nextPicture = () => page(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));

/** The red, green, blue and alpha of each pixel in a part of the screen, from 0 to 255. */
async function pixels(clip) {
  const { data } = await send("Page.captureScreenshot", { format: "png", clip });
  return page(async (png) => {
    const picture = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
    const pen = new OffscreenCanvas(picture.width, picture.height).getContext("2d");
    pen.drawImage(picture, 0, 0);
    return [...pen.getImageData(0, 0, picture.width, picture.height).data];
  }, data);
}

await check("The race-day page shows what the Next run tab shows", async () => {
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  // A headless browser has no focus and may not copy, so this looks at what the click gives to the clipboard.
  await page(() => { navigator.clipboard.write = async (items) => { window.copied = items; }; });
  await click("[data-act=copy]");
  assert.ok(await page(() => Boolean(window.copied)), "The browser refuses a copy that comes later than the click.");
  await until("The message", () => page(() => toasts.some((t) => t.includes("The event is copied."))));
  const copy = await page(async () => (await window.copied[0].getType("text/plain")).text());

  const words = (cards) => page((list) => list.map(([tag, title, rest]) => [tag, title, rest].map((selector) =>
    [...document.querySelectorAll(selector)].map((el) => el.textContent.replace(/\s+/g, " ").trim()).join(" ").trim())), cards);
  const runs = Object.keys(JSON.parse(copy).briefs);
  const expected = {};
  for (const run of runs) {
    await choose("#runASelect", run);
    const { label } = await page((id) => store.getRunSummary(id), run);
    await until(`The brief of ${run}`, () => page((l) => document.querySelector(".nr-head h1")?.textContent.startsWith(`${l} ·`) && Boolean(document.querySelector(".nr-beat")), label));
    const lead = await exists(".nr-fix") ? "fix" : "beat";
    expected[label] = await words([
      [".nr-none", ".nr-head h1", ".nr-none"], [".nr-outcome .nr-tag", ".nr-outcome h2", ".nr-outcome > p"],
      ...[lead, ...(lead === "fix" ? ["keep", "beat"] : [])].map((kind) => [`.nr-${kind} .nr-tag`, `.nr-${kind} h2`, `.nr-${kind} > p`]),
      [".nr-none", ".nr-none", ".nr-check > p:first-child"],
    ]);
  }

  await openRaceDay();
  await paste(copy);
  await until("The event", async () => (await said("#said")) === `${CRAZYTAXIWAY} is here with ${runs.length} runs.`);
  await until("The newest run", async () => await said("#live .a .name") === Object.keys(expected).at(-1));
  assert.deepEqual(expected["Run 11"][1], ["Last fix", "Left Sweeper (92°) to Finish Chute was 0.28 s faster than in Run 10.", "It was 0.02 s faster than in Run 3."]);
  assert.match(expected["Run 10"].at(-1)[2], /^Run 8 was 0\.147 s faster than Run 10, but the rear camera flags 2 cones in it\.$/);
  for (const [label, cards] of Object.entries(expected)) {
    await race(label);
    await readBrief();
    assert.deepEqual(await words([
      [".none", "#brief h2", ".none"], ["#brief .outcome .tag", "#brief .outcome h3", "#brief .outcome .lines p"],
      ...["fix", ...(cards.length > 4 ? ["keep", "beat"] : [])].map((kind) => [`#brief .${kind} .tag`, `#brief .${kind} h3`, `#brief .${kind} .lines p`]),
      [".none", ".none", "#brief .check > p:first-child"],
    ]), cards, label);
  }
  assert.match(await page(() => document.querySelectorAll(".run")[3].ariaLabel), /^Run 4, .* one segment has a much shorter path\.$/);
  return `${runs.length} runs`;
});

await check("Every number of the race is a number of the analysis", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  await openRaceDay();
  await paste(JSON.stringify(event));
  await until("The event", () => has("ready"));
  const [a, b] = [event.replays.run_11, event.replays.run_10];
  assert.equal(await said(".say h1"), "Run 11 lost 0.82 s from Slalom 3 to Slalom 4");
  assert.match(await said(".say .more"), /^Run 10 was 0\.226 s faster\./);

  const mph = (mps) => (mps / 0.44704).toFixed(1);
  await page(() => document.querySelector("#gl").focus());
  for (const [i, segment] of event.segments.entries()) {
    await click("#after"); // From the whole course it opens the section where the cars are, which is the first one.
    assert.equal(await said("#place span"), `${i + 1} of ${event.segments.length}`);
    await until(segment.name, async () => segment.name.startsWith(await said(".say h1")));
    const [one, two] = [a, b].map((run) => run.sections[segment.id]);
    const facts = await page(() => [...document.querySelectorAll("#facts div")].map((div) => [...div.querySelectorAll("b")].map((el) => el.textContent)));
    const feet = (m) => (m === null ? "none" : String(parseInt(((m - segment.start_m) * 3.280839895).toFixed(0), 10)).replace("-", "−"));
    const longest = (list) => list.find((z) => z.id) ?? list.reduce((p, q) => (q.release_m - q.start_m > p.release_m - p.start_m ? q : p));
    const pedal = [a, b].map(({ braking }) => {
      const [own, begun] = [braking.filter((z) => z.section === segment.id), braking.filter((z) => z.start_m >= segment.start_m && z.start_m < segment.end_m)];
      return own.length ? longest(own).start_m : begun.length ? longest(begun).start_m : null;
    });
    assert.deepEqual(facts, [[one, two].map((s) => s.split_s.toFixed(3)), ...["entry_mps", "slowest_mps", "exit_mps"].map((key) => [one, two].map((s) => (s[key] === null ? "gap" : mph(s[key])))),
      pedal.map(feet), [one, two].map((s) => feet(s.throttle_on_m))], segment.name);
    const diff = one.split_s - two.split_s;
    assert.match(await said(".say .more"), Math.abs(diff) < 0.005 ? /^Both runs were equally fast here\./ : new RegExp(`^Run 11 ${diff > 0 ? "lost" : "gained"} ${Math.abs(diff).toFixed(2)} s here\\.`), segment.name);
  }

  // At the end of the course the gap is the difference of the two times.
  await click("#leave");
  const box = await page(() => { const { left, top, width } = document.getElementById("time").getBoundingClientRect(); return [left, top, width]; });
  await mouse(box[0] + 40, box[1] + 30, [box[0] + box[2] / 2, box[1] + 30], [box[0] + box[2] + 6, box[1] + 30]);
  await until("The end of the race", async () => await said(".say h1") === "Run 10 was 0.226 s faster");
  assert.equal(await said("#live .gap"), "0.23 s Run 10 ahead");
  await until("The spoken value", () => page(() => document.getElementById("time").getAttribute("aria-valuetext") === "Finish Chute, 0.23 s, Run 10 ahead"));

  // The rival changes with one tap, and the first car stays.
  await race("Run 8", 1);
  await until("The other comparison", async () => /^Run 11 lost/.test(await said(".say h1")) || /^Run 8 was/.test(await said(".say h1")));
  const names = async () => `${await said("#live .a .name")}, ${await said("#live .b .name")}`;
  assert.equal(await names(), "Run 11, Run 8");
  assert.match(await said(".say .more"), /The cone check of Run 8 is open\./);
  await race("Run 8", 0);
  await until("The change of sides", async () => await names() === "Run 8, Run 11");
});

/** Whether the page has stopped to draw. A page that nobody uses must not take the battery. */
const still = () => page(async () => {
  const { requestAnimationFrame: real } = window;
  let asked = 0;
  window.requestAnimationFrame = (f) => { asked++; return real(f); };
  await new Promise((r) => setTimeout(r, 300));
  window.requestAnimationFrame = real;
  return asked <= 1;
});

/** Another device stores an event, or this one stores it again. `named` are the runs whose replays the event names. */
const deliver = ({ replays, ...rest }, named = Object.keys(replays)) => {
  const id = (...texts) => createHash("sha256").update(texts.join("\n")).digest("hex");
  const { name, generated_iso, runs } = rest;
  const docs = Object.entries(replays).map(([run, replay]) => {
    const { recording_key } = runs.find((r) => r.id === run);
    return [`replays/${id(name, generated_iso, recording_key)}`, { event: name, generated_iso, run: recording_key, ...replay }];
  });
  return page((list) => {
    for (const [path, data] of list) localStorage.setItem(`stand_in ${path}`, JSON.stringify(data));
    dispatchEvent(new Event("storage"));
  }, [...docs, [`events/${id(name)}`, { ...rest, replays: named }]]);
};

/** The same event after its clock moved, as after a moved gate. */
function withOtherKeys(event) {
  const next = (key) => key.replace(/@.*/, (pts) => `@${(Number(pts.slice(1)) + 0.1).toFixed(6)}`);
  return JSON.parse(JSON.stringify({ ...event, generated_iso: `${event.generated_iso} again` }), (name, value) => (name === "recording_key" ? next(value) : value));
}

await check("The race starts by itself, and every part of the picture answers", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  await openRaceDay({ motion: true });
  await paste(JSON.stringify(event));
  await until("The view from the course", () => page(() => document.querySelector("[data-view=trackside]").ariaPressed === "true"));
  await until("The moving cars", async () => (await said("#live .gap b")) !== "0.00 s");
  const play = async (on) => { if (await has("playing") !== on) await click("#play"); };
  await play(false);
  await click("[data-view=above]");
  const spot = await until("The name of a corner", () => page(() => {
    const label = [...document.querySelectorAll("button.label.on")].find((el) => el.textContent.startsWith("Slalom 4"));
    const at = label?.querySelector(".words").getBoundingClientRect();
    return at && [at.x + at.width / 2, at.y + at.height / 2];
  }));
  await mouse(...spot);
  await until("The corner", async () => await said(".say h1") === "Slalom 4");
  await press("Escape", 27);
  await until("The whole course", async () => !await has("corner"));

  // A pane that is closed for a moment has no size. The same picture comes back with the pane.
  await play(false);
  await until("The end of the flight", still);
  const middle = () => pixels({ x: 340, y: 150, width: 600, height: 250, scale: 0.5 });
  const before = await middle();
  await page(() => {
    window.realHeight = Object.getOwnPropertyDescriptor(window, "innerHeight");
    Object.defineProperty(window, "innerHeight", { value: 0, configurable: true });
    dispatchEvent(new Event("resize"));
  });
  await nextPicture();
  await page(() => {
    Object.defineProperty(window, "innerHeight", window.realHeight);
    dispatchEvent(new Event("resize"));
  });
  await until("The end of the movement after the pane is open again", still);
  const change = (await middle()).reduce((sum, v, i) => sum + Math.abs(v - before[i]), 0) / before.length;
  assert.ok(change < 0.5, `The picture differs by ${change.toFixed(1)} of 255 after the pane is open again.`);

  await mouse(700, 420, [760, 420], [840, 430]);
  await until("The way back to the view", () => page(() => document.getElementById("back").classList.contains("on")));
  await click("#back");
  await until("The first view", () => page(() => !document.getElementById("back").classList.contains("on")));

  await click("#all");
  await play(true);
  const live = await until("The gaps of all runs", async () => { const values = await every(".run .value"); return values.filter((v) => v === "first").length === 1 && values; });
  assert.equal(live.length, event.runs.length);
  await play(false);
  await until("The end of the movement", still);

  // A second finger on the time line changes nothing, and the page rests when both are gone.
  await click("[data-view=above]");
  const line = await page(() => { const { left, top, width, height } = document.getElementById("time").getBoundingClientRect(); return [left + width / 2, top + 30, top + height - 30]; });
  const touch = (type, ...points) => send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y], id) => ({ x, y, id })) });
  const [first, second] = [[line[0], line[1]], [line[0] + 80, line[2]]];
  await touch("touchStart", first);
  await touch("touchStart", first, second);
  await touch("touchEnd", first);
  await touch("touchEnd");
  assert.equal(await has("corner"), false, "The second finger opened a section.");
  await until("The end of the movement", still);
});

await check("The words of a stretch belong to the two runs that race", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  await openRaceDay();
  await paste(JSON.stringify(event));
  await until("The event", () => has("ready"));
  await click(".say .play");
  await until("The stretch to fix", async () => await said("#place > span") === "To fix");
  const [name, advice] = [await said(".say h1"), await said(".say .more p:last-child")];
  await readBrief();
  assert.ok((await said("#brief .fix")).includes(advice), advice);
  await click("#brief .close");
  await race("Run 8"); // The run to beat has no stretch to fix.
  await until("The other runs", async () => (await said(".say .more")).startsWith("Run 8 "));
  assert.deepEqual([await said(".say h1"), await said("#place > span")], [name, ""]);
  assert.ok(!(await said(".say .more")).includes(advice), "The words are the ones for two other runs.");

  // A section with a much shorter path does not count, and the page says so instead of a reason.
  const cut = event.segments.findIndex(({ id }) => event.replays.run_04.sections[id]?.fault === "path");
  await race("Run 11");
  await race("Run 4", 1);
  await click("#leave");
  assert.ok(!(await said(".say h1")).endsWith(`in ${event.segments[cut].name}`), "The headline is about a section that does not count.");
  await click("#after"); // It opens the section where the cars are.
  for (let at; (at = parseInt(await said("#place > span")) - 1) !== cut;) await click(at < cut ? "#after" : "#before");
  await until("The reason", async () => (await said(".say .more")).endsWith("This does not count, because Run 4 drove a much shorter path here."));

  // Settled cones change the result, also when the analysis is the same.
  await click("#leave");
  await race("Run 10", 1);
  await until("The result", async () => (await said(".say .more")).startsWith("Run 10 was 0.226 s faster."));
  await deliver({ ...event, runs: event.runs.map((run) => (run.label === "Run 10" ? { ...run, cone_penalties: 1 } : run)) });
  await until("The new result", async () => /^Run 11 was 1\.774 s faster\..*Run 10 hit 1 cone, which adds 2 s\./.test(await said(".say .more")));

  // One of the two runs is not in the next copy. The run that comes instead does not race itself.
  await race("Run 9", 1);
  await deliver(await copyOfFirstRuns(CRAZYTAXIWAY, 9));
  await until("The newest run that is left", () => subject(event.runs[8]));
  assert.equal(await has("solo"), false, "The run races itself.");
});

await check("Copies that come together, stop or have another format leave no broken event", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  const reload = await openRaceDay();
  await page((name) => localStorage.setItem("stand_in events/old", JSON.stringify({ race_day: 1, name, date: "2999-01-01", generated_iso: "2999", runs: [] })), "Old event");
  await reload();
  await until("The words about the old event", async () => await said("#add .strange") === "Old event comes from another version of the app. Copy the event again.");

  await page(() => { window.refuseWrites = true; });
  await paste(JSON.stringify(event));
  await until("The refusal", async () => (await said("#said")).startsWith("The event was not saved."));
  await sleep(300);
  assert.match(await said("#said"), /^The event was not saved\./, "Another message replaced the refusal.");
  await page(() => { window.refuseWrites = false; window.writeTime = 20; });

  const again = withOtherKeys(event);
  await page(() => { window.shortAnswers = true; }); // An answer of the storage can hold only a part of the replays that must go.
  await paste(JSON.stringify(event));
  await paste(JSON.stringify(again));
  await until("The event", () => has("ready"));
  const stored = () => page(() => Object.entries(localStorage).filter(([key]) => key.startsWith("stand_in replays/")).map(([, value]) => JSON.parse(value).generated_iso));
  await until("Only the replays of the last copy", async () => { const all = await stored(); return all.length === event.runs.length && all.every((iso) => iso === again.generated_iso); });
  await until("The race", () => subject(event.runs.at(-1)));

  // The storage can have a new analysis before its replays. The page keeps the race that it has, and says it.
  await deliver({ ...event, generated_iso: "2999-02-02", replays: {} }, Object.keys(event.replays));
  await until("The words about the missing runs", async () => (await said("#link span")) === `A new copy of ${CRAZYTAXIWAY} is not complete yet. ${event.runs.length} of its runs are missing.`);
  assert.ok(await has("ready"));
  await deliver({ ...event, generated_iso: "2999-02-02" });
  await until("The end of these words", async () => (await said("#link span")) === "");

  await click("#event");
  const row = () => page(() => [...document.querySelectorAll("#menu .row")].find((el) => el.textContent.includes("Old event"))?.querySelector("button:last-child").click());
  await row(); // The question.
  await row(); // The answer.
  await until("The end of the old event", async () => (await said("#said")) === "Old event is removed. The app still has it.");

  // A copy that is pasted while its event is being removed waits for the end of the removal. Then it is complete.
  await page(() => { window.writeTime = 60; });
  await click("#event");
  for (let k = 0; k < 2; k++) await page((name) => [...document.querySelectorAll("#menu .row")].find((el) => el.textContent.includes(name)).querySelector("button:last-child").click(), CRAZYTAXIWAY);
  await until("The start of the removal", () => page(() => !Object.keys(localStorage).some((key) => key.startsWith("stand_in events/"))));
  await paste(JSON.stringify(again));
  await until("The words about the copy", async () => (await said("#said")) === `${CRAZYTAXIWAY} is here with ${event.runs.length} runs.`);
  await sleep(300);
  assert.equal((await stored()).length, event.runs.length);
  await until("The race of the new copy", () => subject(event.runs.at(-1)));
});

await check("The race-day page follows the newest run and keeps the plan", async () => {
  const before = await copyOfFirstRuns(CRAZYTAXIWAY, 10);
  const after = await api(at(CRAZYTAXIWAY, "race-day"));
  const [ten, eleven] = [before.runs.at(-1), after.runs.at(-1)];
  const reload = await openRaceDay();
  await paste(JSON.stringify(before));
  await until("The run", () => subject(ten));
  await readBrief();
  await until("The form", () => exists("#planText"));
  await enter("#planText");
  await type("Look <b>up</b>.");
  await page(() => { window.refuseWrites = true; });
  await click("#brief .save");
  await until("The refusal", async () => (await said("#brief .said")).startsWith(`The plan after ${ten.label} was not saved.`));
  assert.equal(await planText(), "Look <b>up</b>.");
  await page(() => { window.refuseWrites = false; window.writeTime = 600; });
  await click("#brief .save");
  await enter("#planText");
  await type("Later. ");
  await until("The first words", () => page(() => JSON.stringify(localStorage).includes("Look <b>up</b>.")));
  await sleep(100);
  assert.match(await planText(), /Later\./, "Words that were typed during a save are gone.");
  await page(() => { window.writeTime = 0; document.getElementById("planText").value = "Look <b>up</b>."; document.getElementById("planText").dispatchEvent(new Event("input", { bubbles: true })); });
  await click("#brief .save");
  await until("The plan", async () => await said("#brief blockquote") === "Look <b>up</b>.");
  await reload();
  await until("The run", () => subject(ten));
  await readBrief();
  await until("The plan after a reload", async () => await said("#brief blockquote") === "Look <b>up</b>.");

  await deliver(after);
  await until("The new run", () => subject(eleven));
  await readBrief();
  const outcome = await said("#brief .outcome");
  assert.match(outcome, /^Last plan ?Left Sweeper \(92°\) to Finish Chute was 0\.28 s faster than in Run 10\. ?You planned “Look <b>up<\/b>\.”/);

  // A run comes in while the driver writes. The page stays until the driver saves or asks for the new run.
  await deliver(before);
  await until("The earlier copy", () => subject(ten));
  await readBrief();
  const change = () => page(() => [...document.querySelectorAll("#brief .row button")].find((b) => b.textContent === "Change").click());
  await change();
  const place = await said("#brief label");
  await deliver(withOtherKeys(after));
  await until("The button for the new run", async () => await exists("#newer:not([hidden])") && await said("#newer") === `Show ${eleven.label}`);
  assert.ok(await subject(ten));
  assert.ok(await page(() => { const el = document.getElementById("newer"); const { left, top, width, height } = el.getBoundingClientRect(); return document.elementFromPoint(left + width / 2, top + height / 2) === el; }), "Nobody can see the button.");
  assert.notDeepEqual(after.briefs[ten.id].fix.segment_ids, before.briefs[ten.id].fix.segment_ids, "This check needs a stretch to fix that moves.");
  assert.equal(await said("#brief label"), place, "The words changed their stretch.");
  await enter("#planText");
  await type("Look further");

  // Another device saves a plan for the same run in the meantime. The driver sees both.
  const elsewhere = (text, saved_at) => page((words, time) => {
    const [key, plan] = Object.entries(localStorage).find(([k]) => k.startsWith("stand_in plans/"));
    localStorage.setItem(key, JSON.stringify({ ...JSON.parse(plan), text: words, saved_at: time }));
    dispatchEvent(new Event("storage"));
  }, text, saved_at);
  await elsewhere("From the phone.", "2998-01-01T00:00:00.000Z");
  await until("The other plan", async () => (await said("#brief .newer")).startsWith("A plan was saved since then. “From the phone.”"));
  assert.match(await planText(), /Look further/);
  await page(() => { document.activeElement.setSelectionRange(0, 0); });
  await type("Now. ");
  assert.match(await planText(), /^Now\. .*Look further/, "The field lost its cursor.");
  await click("#newer");
  await until("The new run", () => subject(eleven));
  await race(ten.label);
  await readBrief();
  assert.match(await planText(), /Look further/);
  assert.equal(await said("#brief label"), place);
  await click("#brief .save");
  await until("The new plan", async () => /Look further/.test(await said("#brief blockquote")));
  await race(eleven.label);
  await readBrief();
  assert.match(await said("#brief .outcome"), /Look further/);

  // An empty field clears the plan.
  await race(ten.label);
  await readBrief();
  await change();
  await page(() => { document.getElementById("planText").value = ""; document.getElementById("planText").dispatchEvent(new Event("input", { bubbles: true })); });
  await click("#brief .save");
  await until("The empty form", async () => /\S/.test(await planText() || ""));
  assert.ok(!(await page(() => document.querySelectorAll(".run")[9].ariaLabel)).includes("not saved"));
  await race(eleven.label);
  await readBrief();
  assert.match(await said("#brief .outcome"), /^Last fix/);

  // A phone can load the page again while the driver writes.
  await enter("#planText");
  await type("Half a pl");
  await reload();
  await until("The run", () => subject(eleven));
  await readBrief();
  await until("The words after a reload", async () => await planText() === "Half a pl");

  // A new event comes in while the driver writes. It does not take the words.
  await enter("#planText");
  await type("Half a plan");
  await deliver({ ...after, name: "Another event", date: "2999-01-01" });
  await until("The button for the new event", async () => await exists("#newer:not([hidden])") && await said("#newer") === "Newest run");
  assert.equal(await planText(), "Half a plan");
  await click("#newer");
  await until("The new event", async () => await said("#event") === "Another event" && await has("ready"));
  await readBrief();
  assert.notEqual(await planText(), "Half a plan", "The words went to another event.");
  await click("#event");
  await page((name) => [...document.querySelectorAll("#menu .open")].find((row) => row.textContent.includes(name)).click(), CRAZYTAXIWAY);
  await until("The first event", async () => await said("#event") === CRAZYTAXIWAY && await has("ready"));
  await readBrief();
  assert.equal(await planText(), "Half a plan");

  // A copy is taken anywhere on the page, and other words go into the field.
  const intoField = (words) => page((data) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData("text", data);
    return document.getElementById("planText").dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true, cancelable: true }));
  }, words);
  assert.equal(await intoField("Brake later"), true, "The field does not take words.");
  assert.equal(await intoField(JSON.stringify({ ...before, name: "Another event", date: "2999-01-01" })), false, "The copy went into the field.");
  await until("The copy", async () => (await said("#said")) === "Another event is here with 10 runs.");
  await until("The end of the old replays", () => page(() => Object.values(localStorage).filter((v) => v.startsWith('{"event":"Another event"')).length === 10));
  return outcome;
});

await check("A plan without a stretch stays, and one run drives alone", async () => {
  const first = await copyOfFirstRuns(SALEM, 1);
  const second = await copyOfFirstRuns(SALEM, 2);
  await openRaceDay();
  await paste(JSON.stringify(first));
  await until("The run", () => subject(first.runs[0]));
  assert.ok(await has("solo"));
  assert.match(await said(".say h1"), /^Run 1 took \d+\.\d{3} s$/);
  await click("#after");
  await until("The first section", async () => (await said("#place > span")).startsWith("1 of "));
  await click("#leave");
  await readBrief();
  await until("The form", async () => await said("#brief label") === "Plan for the next run");
  await enter("#planText");
  await type("Look at the second cone.");
  await click("#brief .save");
  await until("The plan", async () => await said("#brief blockquote") === "Look at the second cone.");
  await deliver({ ...second, generated_iso: `${second.generated_iso} again` });
  await until("The second run", () => subject(second.runs.at(-1)));
  await readBrief();
  assert.equal(await said("#brief .outcome"), "Last plan “Look at the second cone.”");
  assert.match(await said("#brief .check"), /Run 1 is not settled, because the rear camera flags 1 cone in it\./);
});

await check("A recording with a missing part is in the day, but it does not race", async () => {
  const event = await copyOfFirstRuns(SALEM, 5);
  delete event.replays[event.runs[3].id];
  await openRaceDay();
  await paste(JSON.stringify(event));
  await until("The newest run", () => subject(event.runs[4]));
  await race(event.runs[3].label);
  await until("Its brief", async () => (await said("#brief h2")).startsWith(event.runs[3].label));
  assert.equal(await said("#live .a .name"), event.runs[4].label);
  assert.match(await page(() => document.querySelectorAll(".run")[3].ariaLabel), /The recording is not complete, so it cannot race\./);

  // News from the storage leave this brief open, and the next choice of a run that can race changes it.
  const pair = await said("#live .name");
  await deliver({ ...event, generated_iso: `${event.generated_iso} again` });
  await sleep(300);
  assert.ok((await said("#brief h2")).startsWith(event.runs[3].label), "The page left the brief.");
  assert.equal(await said("#live .name"), pair);
  await race(event.runs[4].label);
  await readBrief();
  assert.ok((await said("#brief h2")).startsWith(event.runs[4].label));
});

await check("The race-day page says when it may be out of date", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  const reload = await openRaceDay();
  await paste(JSON.stringify(event));
  await until("The event", () => subject(event.runs.at(-1)));
  assert.equal(await said("#link span"), "");

  await answer("plans", "silent");
  await reload();
  await until("The event without plans", () => subject(event.runs.at(-1)));
  await readBrief();
  assert.equal(await exists("#planText"), false, "A plan could replace one that is not here yet.");
  await answer("plans", null);

  await answer("replays", "silent");
  await reload();
  await until("The missing runs", async () => await said("#wait") === `Loading the runs. 0 of ${event.runs.length} are here.`);
  await answer("replays", null);
  await page(() => dispatchEvent(new Event("storage")));
  await until("The runs", () => has("ready"));
  assert.deepEqual(await page(() => window.heard), ["events", "plans"], "The page still listens to replays, which never change.");

  // A replay that the device kept is as good as a new one. When the storage refuses one, the page asks again on demand.
  await answer("replays", "old");
  await reload();
  await until("The kept runs", () => has("ready"));
  await answer("replays", "refused");
  await reload();
  await until("The end of the connection", async () => (await said("#link span")).startsWith("The page is no longer up to date."));
  await answer("replays", null);
  await click("#link button");
  await until("The runs", () => has("ready"));
  assert.equal(await said("#link span"), "");

  await answer("events", "old");
  await reload();
  await until("The warning", async () => (await said("#link span")) === "There is no connection now, so a newer run or plan may be missing.");
  await answer("events", null);
  await page(() => dispatchEvent(new Event("storage")));
  await until("The end of the warning", async () => (await said("#link span")) === "");

  const offline = (off) => send("Network.emulateNetworkConditions", { offline: off, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await offline(true);
  await until("The warning without a network", async () => (await said("#link span")).startsWith("There is no connection now"));
  await offline(false);
  await until("The end of the warning", async () => (await said("#link span")) === "");

  await answer("events", "refused");
  await page(() => dispatchEvent(new Event("storage")));
  await until("The end of the connection", async () => (await said("#link span")).startsWith("The page is no longer up to date."));
  await answer("events", null);
  await click("#link button");
  await until("The new connection", async () => (await said("#link span")) === "");
});

await check("The race-day page fits every screen and refuses what is no copy", async () => {
  await openRaceDay();
  for (const wrong of ["", "50.012", "null", "{\"runs\":[]}"]) {
    await paste(wrong);
    await until("The refusal", async () => (await said("#said")).startsWith("This is not a copy from Apex Hunter."));
    await page(() => { document.getElementById("said").textContent = ""; });
  }
  await paste(JSON.stringify({ race_day: 3, runs: [] }));
  await until("The refusal", async () => (await said("#said")).startsWith("This copy comes from another version"));
  // While a newer run waits, the header has one more button. Each button keeps its own place.
  const first = await copyOfFirstRuns(CRAZYTAXIWAY, 10);
  await paste(JSON.stringify(first));
  await until("The first runs", () => subject(first.runs.at(-1)));
  await race(first.runs.at(-2).label);
  await deliver(await api(at(CRAZYTAXIWAY, "race-day")));
  await until("The button for the new run", () => exists("#newer:not([hidden])"));
  for (const [width, height] of [[320, 640], [360, 740], [390, 844], [844, 390], [1024, 768], [1920, 1080]]) {
    await setScreen(width, height);
    assert.deepEqual(await page(() => {
      const parts = ["event", "newer", "sun", "next"].map((id) => [id, document.getElementById(id).getBoundingClientRect()]);
      return parts.filter(([, { left, right, width: wide }], i) => wide < 30 || left < 0 || right > innerWidth || parts.slice(i + 1).some(([, next]) => right > next.left + 0.5)).map(([id]) => id);
    }), [], `The header at ${width} pixels`);
  }
  for (const event of [CRAZYTAXIWAY, BACK_TO_SCHOOL, SALEM]) {
    await paste(JSON.stringify(await api(at(event, "race-day"))));
    await until(event, async () => (await said("#said")).startsWith(`${event} is here`) && await said("#event") === event && await has("ready"));
    for (const [width, height] of [[320, 640], [360, 740], [375, 667], [390, 844], [844, 390], [1024, 768], [1280, 800], [1920, 1080]]) {
      await setScreen(width, height);
      await nextPicture();
      for (const part of ["#after", "#charts", "#sun", "#next", "#brief .close", "#leave", "#sun"]) {
        await click(part);
        await sleep(60);
        const wrong = await page(() => {
          const inside = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
          const others = [...document.querySelectorAll("#top button, .say h1, #place *, #hours div, #grip, #deck, #brief")]
            .filter((el) => el.checkVisibility({ opacityProperty: true, visibilityProperty: true })).map((el) => el.getBoundingClientRect());
          return [...document.querySelectorAll("body *")].filter((el) => {
            if (el.closest("svg, #labels, #menu, #said") || !el.getClientRects().length || getComputedStyle(el).visibility === "hidden") return false;
            const { left, right, top, bottom } = el.getBoundingClientRect();
            if (left < -0.5 || right > innerWidth + 0.5 || (top < -0.5 && !el.closest("#brief, .shade")) || (bottom > innerHeight + 1 && !el.closest("#brief"))) return true;
            if (el.matches(".step:enabled")) return others.some((other) => inside(el.firstElementChild.getBoundingClientRect(), other));
            return el.matches("#top button, #live *, #facts *, #bar button, .say *") && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== "inline";
          }).map((el) => el.id || el.className || `${el.tagName} ${el.textContent}`);
        });
        assert.deepEqual(wrong, [], `${event} at ${width} x ${height} pixels after ${part}`);
      }
    }
  }
  await click("#event");
  await page(() => [...document.querySelectorAll("#menu .wide")].at(-1).click());
  await until("The metric units", async () => /km\/h/.test(await said("#live .a")));
  await readBrief();
  assert.match(await said("#brief .fix"), /km\/h/);
  const remove = () => page((name) => [...document.querySelectorAll("#menu .row")].find((row) => row.textContent.includes(name)).querySelector("button:last-child").click(), SALEM);
  if (await page(() => document.getElementById("menu").hidden)) await click("#event");
  await remove(); // The question.
  await remove(); // The answer.
  await until("The end of the event", async () => (await said("#said")) === `${SALEM} is removed. The app still has it.`);
  await until("The end of its data", () => page((name) => !Object.values(localStorage).some((v) => v.includes(name)), SALEM));
  await until("The newest event that is left", async () => await said("#event") === CRAZYTAXIWAY);
  await page(() => localStorage.clear());
  await calmly(false);
});

await check("The sun follows the finger, the light follows the sun, and a reload keeps the hour", async () => {
  const load = await openRaceDay({ motion: true });
  await paste(JSON.stringify(await api(at(CRAZYTAXIWAY, "race-day"))));
  await until("The race", () => has("ready"));
  const hour = async () => {
    await nextPicture();
    return page(() => {
      const { ariaValueNow, ariaValueText } = document.querySelector("#hours [role=slider]");
      return [Number(ariaValueNow), ariaValueText];
    });
  };
  const isOpen = () => page(() => document.getElementById("sun").ariaExpanded === "true" && document.querySelector("#hours [role=slider]").checkVisibility({ visibilityProperty: true }));
  const words = () => page(() => (getComputedStyle(document.body).color.match(/\d+/g).slice(0, 3).every((v) => v > 128) ? "light" : "dark"));
  /** How bright the middle of the picture is, from 0 to 255. */
  const light = async () => {
    const values = await pixels({ x: 340, y: 250, width: 600, height: 200, scale: 0.1 });
    return values.reduce((sum, v, i) => sum + (i % 4 < 3 ? v : 0), 0) / values.length * 4 / 3;
  };
  assert.deepEqual([await hour(), await words(), await isOpen()], [[50, "Sunset"], "light", false]);

  // The opening goes on while the sun moves.
  await click("#sun");
  assert.ok(await isOpen(), "The path of the sun did not open.");
  await page(() => document.querySelector("#hours [role=slider]").focus());
  await press("End", 35);
  assert.deepEqual(await hour(), [100, "Night"]);
  await until("The view from the course", () => page(() => document.querySelector("[data-view=trackside]").ariaPressed === "true"));
  if (await has("playing")) await click("#play");
  await click("[data-view=above]");
  if (!await isOpen()) await click("#sun");
  await sleep(1500);
  const night = await light();

  const [left, right, top, bottom] = await page(() => { const box = document.querySelector("#hours [role=slider]").getBoundingClientRect(); return [box.left, box.right, box.top, box.bottom]; });
  assert.ok(bottom - top >= 44, "The path is too low for a finger.");
  const touch = (type, ...points) => send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y]) => ({ x, y })) });
  await touch("touchStart", [right - 3, (top + bottom) / 2]);
  const hours = [];
  for (let k = 1; k <= 10; k++) {
    await touch("touchMove", [right - 3 - (right - left - 6) * k / 10, (top + bottom) / 2]);
    hours.push((await hour())[0]);
  }
  await touch("touchEnd");
  assert.deepEqual(hours, [...hours].sort((a, b) => b - a), "The sun did not follow the finger.");
  assert.deepEqual(await hour(), [0, "Day"]);
  await until("The dark words of the day", async () => await words() === "dark");
  await sleep(1500);
  const day = await light();
  assert.ok(day > 1.5 * night, `The middle of the picture has ${day.toFixed(0)} in the day and ${night.toFixed(0)} in the night.`);

  await press("PageUp", 33);
  await press("PageUp", 33);
  assert.deepEqual(await hour(), [50, "Sunset"]);
  await press("ArrowRight", 39);
  const between = await hour();
  assert.ok(between[0] > 50 && between[0] < 75, `The arrow led to ${between}.`);
  for (const on of [true, false]) {
    await press(" ", 32);
    await nextPicture();
    assert.deepEqual([await has("playing"), await isOpen()], [on, true], "The space bar starts and stops the race beside the path of the sun.");
  }
  await press("Escape", 27);
  assert.deepEqual([await isOpen(), await page(() => document.activeElement.id)], [false, "sun"]);
  await until("The end of the movement", still);
  await click("#sun");
  await click("#next");
  assert.deepEqual([await isOpen(), await has("brief")], [false, true]);

  await load();
  await until("The race after a reload", () => has("ready"));
  assert.deepEqual([await hour(), await words()], [between, "light"]);
  await page(() => { for (const key of Object.keys(localStorage)) if (/hour/.test(key)) localStorage.setItem(key, "late"); });
  await load();
  await until("The race after a broken value", () => has("ready"));
  assert.deepEqual(await hour(), [50, "Sunset"]);
  return `The middle of the picture has ${day.toFixed(0)} of 255 in the day and ${night.toFixed(0)} in the night.`;
});

await check("Each picture of the race costs the browser little, and the page stays sharp", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  // Count the pictures and the programs of the graphics card. A test sets the time between two pictures and whether the card is late.
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `if (location.pathname === "/race_day.html") {
    Object.assign(window, { pictures: 0, programs: 0, between: 0, late: false });
    const next = requestAnimationFrame, card = WebGL2RenderingContext.prototype, { linkProgram, getSyncParameter } = card;
    let last = 0;
    window.requestAnimationFrame = (draw) => next(function wait(now) {
      if (now - last < between - 2) return next(wait);
      last = now;
      pictures++;
      draw(now);
    });
    card.linkProgram = function (program) { programs++; linkProgram.call(this, program); };
    card.getSyncParameter = function (sync, name) { return name === this.SYNC_STATUS ? (late ? this.UNSIGNALED : this.SIGNALED) : getSyncParameter.call(this, sync, name); };
  }` });
  await openRaceDay({ motion: true });
  // The browser finds a module early only when race_day.html names it.
  const unnamed = await page(() => {
    const named = new Set([...document.querySelectorAll("link[rel=modulepreload]")].map((link) => link.href));
    return performance.getEntriesByType("resource").map(({ name }) => name).filter((name) => /\.js$/.test(name) && !named.has(name));
  });
  assert.deepEqual(unnamed, [], "race_day.html does not name these modules, so the browser finds them late.");
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  for (const name of [CRAZYTAXIWAY, BACK_TO_SCHOOL]) {
    await paste(JSON.stringify(name === CRAZYTAXIWAY ? event : await api(at(name, "race-day"))));
    await until(name, async () => await said("#event") === name && await has("ready"));
  }
  const ready = await page(() => programs);
  await click("#event");
  await page((name) => [...document.querySelectorAll("#menu .open")].find((el) => el.textContent.includes(name)).click(), CRAZYTAXIWAY);
  await until("The first event", async () => await said("#event") === CRAZYTAXIWAY && await has("ready"));
  await click("#after");
  await until("The corner", () => has("corner"));
  await sleep(1500);
  await click("#leave");
  await click("#all");
  await sleep(1500);
  assert.equal(await page(() => programs) - ready, 0, "The graphics card gets programs while the race runs.");

  await send("Performance.enable");
  const work = async () => {
    const { metrics } = await send("Performance.getMetrics");
    const of = (name) => metrics.find((m) => m.name === name).value;
    return [of("LayoutCount"), of("RecalcStyleCount"), await page(() => pictures)];
  };
  const before = await work();
  await sleep(2000);
  const [layouts, styles, drawn] = (await work()).map((n, i) => n - before[i]);
  await send("Performance.disable");
  assert.ok(drawn > 20, `The race drew ${drawn} pictures.`);
  assert.ok(layouts <= 1.05 * drawn && styles <= 1.05 * drawn, `${drawn} pictures took ${layouts} layouts and ${styles} passes of style.`);

  // Safari gives a page in a frame 30 pictures per second until the first touch. That alone says nothing about the graphics card.
  const sharp = () => page(() => document.getElementById("gl").width / innerWidth);
  await page(() => { between = 1000 / 30; });
  await sleep(4000);
  assert.equal(await sharp(), 2, "The picture lost pixels although the graphics card was in time.");
  await page(() => { late = true; });
  await until("The smaller picture for a late graphics card", async () => await sharp() < 2);
  return `${(layouts / drawn).toFixed(2)} layouts and ${(styles / drawn).toFixed(2)} passes of style for each picture`;
});

await check("Words for a plan keep their stretch after Fix has moved", async () => {
  await open(CRAZYTAXIWAY);
  const { fix, target } = await api(at(CRAZYTAXIWAY, "next-run"));
  await typePlan("First words.");
  const title = await text(".nr-plan .nr-tag");
  await click("[data-settle] [data-cones='0']"); // The flagged run becomes the run to beat.
  const moved = await until("The new target", async () => {
    const brief = await api(at(CRAZYTAXIWAY, "next-run"));
    return brief.target.run_id !== target.run_id && brief;
  });
  await until("The new brief", async () => (await text(".nr-beat h2")).startsWith(`Beat ${moved.target.label}.`));
  assert.notDeepEqual(moved.fix.segment_ids, fix.segment_ids, "This check needs a Fix that moves.");
  assert.equal(await text(".nr-plan .nr-tag"), title);
  for (const words of ["First words.", "Better words."]) { // The second time they replace a saved plan.
    const plan = await savePlan(words);
    assert.deepEqual([plan.text, plan.segment_ids, plan.target_run_id], [words, fix.segment_ids, target.run_id]);
    await click("[data-act=change]");
    assert.equal(await page(() => document.getElementById("planText").value), words);
    await typePlan("Better words.");
  }
});

await check("An upload goes to the event that was open when it began", async () => {
  await open(CRAZYTAXIWAY, "paddock");
  await click("#btnNewEvent");
  await enter("#newEventName");
  await type("Upload check");
  await click("#btnCreateEventConfirm");
  await until("The new event", async () => (await shown())[0] === "Upload check");
  // Both upload forms offer to process at once, and they agree.
  const automatic = () => page(() => ["chkAutoProcess", "chkEmptyAutoProcess"].map((id) => document.getElementById(id).checked));
  assert.deepEqual(await automatic(), [true, true]);
  await click("#chkEmptyAutoProcess");
  assert.deepEqual(await automatic(), [false, false]);
  await click("#chkAutoProcess");
  assert.deepEqual(await automatic(), [true, true]);
  const files = ["a.mp4", "b.mp4", "c.mp4"].map((name) => join(folder, name));
  for (const file of files) await writeFile(file, `No recording. ${file}`);
  const { result } = await send("Runtime.evaluate", { expression: "document.getElementById('fileInputFiles')" });
  const uploads = await hold("*/upload*");
  await send("DOM.setFileInputFiles", { files, objectId: result.objectId });
  const first = await uploads();
  await choose("#eventSelect", SALEM);
  await until("Salem", async () => (await shown())[0] === SALEM);
  await first();
  await (await uploads())();
  await (await uploads())();
  await until("The processing", async () => (await jobsOf("Upload check")).length);
  const counts = Object.fromEntries((await api("/api/events")).events.map((e) => [e.id, e.raw_clip_count]));
  assert.equal(counts["Upload check"], 3, JSON.stringify(counts));
  assert.deepEqual(await jobsOf(SALEM), []);
  assert.equal((await shown())[0], SALEM);
  await jobsEnd("Upload check");
});

await check("The offline report opens from disk", async () => {
  await open(CRAZYTAXIWAY);
  await until("The brief", () => exists(".nr-fix"));
  const live = await cards();
  await send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: folder });
  await click("#btnExport");
  const name = await until("The download", async () => (await readdir(folder)).find((n) => n.endsWith(".html")));
  requested = [];
  await leave(() => send("Page.navigate", { url: pathToFileURL(join(folder, name)).href }));
  await until("The brief", () => exists(".nr-fix"));
  assert.deepEqual(await cards(), live);
  for (const [view, id] of [["map", "mapCanvas"], ["telemetry", "telemetryCanvas"], ["cockpit", "ggCanvas"], ["video", "mapCanvas"], ["paddock", "sessionTrendsCanvas"]]) {
    await openTab(view);
    await until(`${id} in the tab ${view}`, () => drawn(id));
  }
  assert.deepEqual(requested.filter((url) => !/^(file|data|blob):/.test(url)), []);
  return name;
});

process.exit(0);
