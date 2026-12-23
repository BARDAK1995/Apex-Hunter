/**
 * Drives the dashboard in a headless browser for verify_app.py. Each check prints one JSON line.
 * A check acts like a driver and fails when the page or the server does not hold what it should.
 */
import assert from "node:assert/strict";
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

/** The race-day page with a stand-in for the storage of Claude. The answer opens it again as after a reload. */
async function openRaceDay() {
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `if (location.pathname === "/race_day.html") {${standIn}}` });
  const load = () => leave(() => send("Page.navigate", { url: `${app}/race_day.html` }));
  await load();
  await page(() => localStorage.clear());
  await load();
  await until("The empty page", async () => await said("#note") === "There is no event yet.");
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
  await writeFile(path, JSON.stringify({ ...bundle, runs }));
  try {
    return await api(at(event, "race-day"));
  } finally {
    await writeFile(path, saved);
  }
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
  await until("The event", async () => (await said("#said")).startsWith(`${CRAZYTAXIWAY} is here with ${runs.length} runs.`));
  assert.equal(await said("#title"), expected[Object.keys(expected).at(-1)][0][1], "The page does not open the newest run.");
  assert.deepEqual(expected["Run 11"][1], ["Last fix", "Left Sweeper (92°) to Finish Chute was 0.28 s faster than in Run 10.", "It was 0.02 s faster than in Run 3."]);
  assert.match(expected["Run 10"].at(-1)[2], /^Run 8 was 0\.147 s faster than Run 10, but the rear camera flags 2 cones in it\.$/);
  for (const [label, cards] of Object.entries(expected)) {
    await page((l) => [...document.querySelectorAll("#runs button")].find((b) => b.firstElementChild.textContent === l).click(), label);
    assert.deepEqual(await words([
      [".none", "#title", ".none"], ["#outcome .tag", "#outcome strong", "#outcome .lines p"],
      ["#fixText .tag", "#fixText h2, #fixText .measure", "#fixLines > .lines p"],
      ...(cards.length > 4 ? ["keep", "beat"].map((id) => [`#${id} .tag`, `#${id} h3`, `#${id} > .lines p`]) : []),
      [".none", ".none", ".check > p:first-child"],
    ]), cards, label);
    if (label === "Run 4") assert.match(await said("#note"), /its path through Right Sweeper is much shorter/);
    if (label === "Run 11") {
      assert.equal(await said("#key"), "Slalom 3 Run 11 39.2 mph Run 10 46.7 mph");
      const list = await page(() => [...document.querySelectorAll("#runs button")].map((b) => b.textContent.replace(/\s+/g, " ").trim()));
      assert.deepEqual(list.slice(1, 4), ["Run 10 49.785 The run to beat.", "Run 9 50.436 +0.650 s", "Run 8 49.639 −0.147 s The cone check is open."]);
      const ends = await page(() => ["you", "them"].map((c) => document.querySelector(`#chart .${c}`).getAttribute("d").match(/^M\S+ (\S+?)L/)[1]).map(Number));
      assert.ok(ends[0] < ends[1], "Run 11 came in faster, so its line begins higher.");
    }
    const { fix, keep } = JSON.parse(copy).briefs[runs[Object.keys(expected).indexOf(label)]];
    assert.deepEqual(await page(() => ["#map .nr-line-fix", "#map .nr-line-keep", "#chart .you"].map((s) => Boolean(document.querySelector(s)?.getClientRects().length))),
      [Boolean(fix), Boolean(keep), Boolean(fix)], `The drawings of ${label}`);
  }
  return `${runs.length} runs`;
});

/** Another device stores an event, or this one stores it again. */
const deliver = (event) => page((data) => {
  const all = JSON.parse(localStorage.getItem("stand_in") || "{}");
  const path = Object.keys(all).find((p) => p.startsWith("events/") && all[p].name === data.name) || `events/${Object.keys(all).length}`;
  localStorage.setItem("stand_in", JSON.stringify({ ...all, [path]: data }));
  dispatchEvent(new Event("storage"));
}, event);

/** The same event after its clock moved, as after a moved gate. */
function withOtherKeys(event) {
  const next = (key) => key.replace(/@.*/, (pts) => `@${(Number(pts.slice(1)) + 0.1).toFixed(6)}`);
  return JSON.parse(JSON.stringify(event), (name, value) => (name === "recording_key" ? next(value) : value));
}

const title = async (run) => (await said("#title")).startsWith(`${run.label} `);
const planText = () => page(() => document.getElementById("planText")?.value);
const answer = (name, value) => page((n, v) => (v ? localStorage.setItem(`reads_${n}`, v) : localStorage.removeItem(`reads_${n}`)), name, value);

await check("The race-day page follows the newest run and keeps the plan", async () => {
  const before = await copyOfFirstRuns(CRAZYTAXIWAY, 10);
  const after = await api(at(CRAZYTAXIWAY, "race-day"));
  const [ten, eleven] = [before.runs.at(-1), after.runs.at(-1)];
  const reload = await openRaceDay();
  await paste(JSON.stringify(before));
  await until("The form", () => exists("#planText"));
  assert.ok(await title(ten));
  await enter("#planText");
  await type("Look <b>up</b>.");
  await page(() => { window.refuseWrites = true; });
  await click("#planForm button");
  await until("The refusal", async () => (await said("#planSaid")).startsWith(`The plan after ${ten.label} was not saved.`));
  assert.equal(await planText(), "Look <b>up</b>.");
  await page(() => { window.refuseWrites = false; window.writeTime = 600; });
  await click("#planForm button");
  await enter("#planText");
  await type("Later. ");
  await until("The first words", () => page(() => localStorage.getItem("stand_in").includes("Look <b>up</b>.")));
  await sleep(100);
  assert.match(await planText(), /Later\./, "Words that were typed during a save are gone.");
  await page(() => { window.writeTime = 0; document.getElementById("planText").value = "Look <b>up</b>."; document.getElementById("planText").dispatchEvent(new Event("input", { bubbles: true })); });
  await click("#planForm button");
  await until("The plan", async () => await said("#plan blockquote") === "Look <b>up</b>.");
  await reload();
  await until("The plan after a reload", async () => await said("#plan blockquote") === "Look <b>up</b>.");

  await deliver(after);
  await until("The new run", () => title(eleven));
  const outcome = await said("#outcome");
  assert.match(outcome, /^Last plan ?Left Sweeper \(92°\) to Finish Chute was 0\.28 s faster than in Run 10\. ?You planned “Look <b>up<\/b>\.”/);

  // A run comes in while the driver writes. The page stays until the driver saves or asks for the new run.
  await deliver(before);
  await until("The earlier copy", () => title(ten));
  await click("[data-act=change]");
  const place = await said("#planForm h3");
  await deliver(withOtherKeys(after));
  await until("The button for the new run", async () => await said("#newer") === `Show ${eleven.label}`);
  assert.ok(await title(ten));
  assert.notDeepEqual(after.briefs[ten.id].fix.segment_ids, before.briefs[ten.id].fix.segment_ids, "This check needs a stretch to fix that moves.");
  assert.equal(await said("#planForm h3"), place, "The words changed their stretch.");
  await enter("#planText");
  await type("Look further");
  await click("[data-act=newest]");
  await until("The new run", () => title(eleven));
  await page((l) => [...document.querySelectorAll("#runs button")].find((b) => b.firstElementChild.textContent === l).click(), ten.label);
  assert.match(await planText(), /Look further/);
  assert.equal(await said("#planForm h3"), place);
  await click("#planForm button");
  await until("The new plan", async () => /Look further/.test(await said("#plan blockquote")));
  await click("[data-act=newest]");
  assert.match(await said("#outcome"), /Look further/);

  // A run comes in just before the save. The page shows the saved words, and the button stays on the screen.
  await deliver(before);
  await until("The earlier copy", () => title(ten));
  await click("[data-act=change]");
  await enter("#planText");
  await type("Eyes up");
  await deliver(after);
  await until("The button for the new run", async () => await said("#newer") === `Show ${eleven.label}`);
  assert.ok(await page(() => { document.getElementById("planText").scrollIntoView(); return document.getElementById("newer").getBoundingClientRect().top >= 0; }), "The button is out of sight.");
  await click("#planForm button");
  await until("The saved words", async () => await said("#plan blockquote") === "Eyes up");
  assert.ok(await title(ten));

  // An empty field clears the plan.
  await click("[data-act=change]");
  await page(() => { document.getElementById("planText").value = ""; document.getElementById("planText").dispatchEvent(new Event("input", { bubbles: true })); });
  await page(() => document.querySelector("#planForm button").click());
  await until("The cleared plan", async () => (await planText()) === after.briefs[ten.id].plan?.text || /\S/.test(await planText() || ""));
  assert.ok(!(await said("#runs")).includes("not saved"));
  await click("[data-act=newest]");
  await until("The new run", () => title(eleven));
  assert.match(await said("#outcome"), /^Last fix/);

  // A phone can load the page again while the driver writes.
  await enter("#planText");
  await type("Half a pl");
  await reload();
  await until("The words after a reload", async () => await planText() === "Half a pl");

  // A new event comes in while the driver writes, and then while an older event is on the screen.
  await enter("#planText");
  await type("Half a plan");
  await deliver({ ...after, name: "Another event", date: "2999-01-01" });
  await until("The button for the new event", async () => await said("#newer") === `Show Another event, ${eleven.label}`);
  assert.equal(await planText(), "Half a plan");
  await click("[data-act=newest]");
  await until("The new event", async () => await said("#event option:checked") === "Another event");
  assert.notEqual(await planText(), "Half a plan", "The words went to another event.");
  await choose("#event", await page((name) => [...document.querySelectorAll("#event option")].find((o) => o.textContent === name).value, CRAZYTAXIWAY));
  assert.equal(await planText(), "Half a plan");
  assert.equal(await said("#newer"), `Show Another event, ${eleven.label}`);

  // A copy is taken anywhere on the page, and other words go into the field.
  const intoField = (words) => page((data) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData("text", data);
    return document.getElementById("planText").dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true, cancelable: true }));
  }, words);
  assert.equal(await intoField("Brake later"), true, "The field does not take words.");
  assert.equal(await intoField(JSON.stringify({ ...before, name: "Another event", date: "2999-01-01" })), false, "The copy went into the field.");
  await until("The copy", async () => (await said("#said")).startsWith("Another event is here with 10 runs."));
  return outcome;
});

await check("A plan without a stretch stays, and a run with an open cone check is named", async () => {
  const first = await copyOfFirstRuns(SALEM, 1);
  const second = await copyOfFirstRuns(SALEM, 2);
  await openRaceDay();
  await paste(JSON.stringify(first));
  await until("The form", async () => await said("#planForm h3") === "Plan for the next run");
  await enter("#planText");
  await type("Look at the second cone.");
  await click("#planForm button");
  await until("The plan", async () => await said("#plan blockquote") === "Look at the second cone.");
  await deliver(second);
  await until("The second run", () => title(second.runs.at(-1)));
  assert.equal(await said("#outcome"), "Last plan “Look at the second cone.”");
  assert.match(await said("#fixLines"), /Run 1 is not settled, because the rear camera flags 1 cone in it\./);
  await click("[data-act=run]:not([aria-current])");
  await click("[data-act=clear]");
  await until("The empty form", () => exists("#planText"));
});

await check("The race-day page says when it may be out of date", async () => {
  const event = await api(at(CRAZYTAXIWAY, "race-day"));
  const reload = await openRaceDay();
  await paste(JSON.stringify(event));
  await until("The event", () => title(event.runs.at(-1)));
  assert.equal(await said("#link"), "");

  await answer("plans", "silent");
  await reload();
  await until("The event without plans", () => title(event.runs.at(-1)));
  assert.equal(await exists("#planText"), false, "A plan could replace one that is not here yet.");
  await answer("plans", null);

  await answer("events", "old");
  await reload();
  await until("The warning", async () => (await said("#link")) === "There is no connection now, so a newer run or plan may be missing.");
  await answer("events", null);
  await page(() => dispatchEvent(new Event("storage")));
  await until("The end of the warning", async () => (await said("#link")) === "");

  const offline = (off) => send("Network.emulateNetworkConditions", { offline: off, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await offline(true);
  await until("The warning without a network", async () => (await said("#link")).startsWith("There is no connection now"));
  await offline(false);
  await until("The end of the warning", async () => (await said("#link")) === "");

  await answer("events", "refused");
  await page(() => dispatchEvent(new Event("storage")));
  await until("The end of the connection", async () => (await said("#link")).startsWith("The page is no longer up to date."));
  await click("#units");
  assert.match(await said("#link"), /^The page is no longer up to date\./);
  await answer("events", null);
  await click("[data-act=connect]");
  await until("The new connection", async () => (await said("#link")) === "");
});

await check("The race-day page fits a phone and refuses what is no copy", async () => {
  await openRaceDay();
  for (const wrong of ["", "50.012", "null", "{\"runs\":[]}"]) {
    await paste(wrong);
    await until("The refusal", async () => (await said("#said")).startsWith("This is not a copy from Apex Hunter."));
    await page(() => { document.getElementById("said").textContent = ""; });
  }
  await paste(JSON.stringify({ race_day: 2, runs: [] }));
  await until("The refusal", async () => (await said("#said")).startsWith("This copy comes from another version"));
  for (const event of [CRAZYTAXIWAY, BACK_TO_SCHOOL, SALEM]) {
    await paste(JSON.stringify(await api(at(event, "race-day"))));
    await until(event, async () => (await said("#said")).startsWith(`${event} is here`));
    for (const [width, height] of [[360, 740], [720, 900], [1280, 800]]) {
      await setScreen(width, height);
      await sleep(100);
      const wide = await page(() => [...document.querySelectorAll("body *")].filter((el) => !el.closest("svg") && el.getBoundingClientRect().right > document.documentElement.clientWidth + 1).map((el) => el.id || el.className));
      assert.deepEqual(wide, [], `${event} at ${width} pixels`);
    }
  }
  await click("#units");
  assert.match(await said("#key"), /km\/h.*km\/h/);
  assert.match(await said("#fixLines"), /km\/h/);
  await click("[data-act=ask]");
  await click("[data-act=remove]");
  await until("The end of the event", async () => (await page(() => [...document.querySelectorAll("#event option")].map((o) => o.textContent))).join() === `${CRAZYTAXIWAY},${BACK_TO_SCHOOL}`);
  await page(() => localStorage.clear());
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
