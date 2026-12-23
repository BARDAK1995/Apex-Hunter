/**
 * The words and the course drawing of a brief. apexhunter/next_run.py describes the brief.
 * The Next run tab and the race-day page both use this module, so they say the same.
 * It returns plain text, and the course drawing holds only numbers and fixed words.
 */
import { distanceIn, lapDelta, speedIn } from "./measure.js";

/** The words for the briefs of one event. Its rows are the runs and segments of the analysis. */
export function wording({ runs, segments, best_clean_run_id: bestId }, metric) {
  const rowOf = (id) => runs.find((r) => r.id === id);
  const speed = (mps) => `${speedIn(metric, mps)}\xa0${metric ? "km/h" : "mph"}`;
  const distance = (meters, digits) => distanceIn(metric, meters, digits);

  /** The name of a segment without its angle or turn count, unless two segments would then share it. */
  function nameOf(segment) {
    const short = (s) => s.name.replace(/ \(.*\)$/, "");
    const shared = segments.filter((s) => short(s) === short(segment)).length > 1;
    return shared ? segment.name : short(segment);
  }

  function segmentsOf(ids) {
    return segments.filter((s) => ids.includes(s.id));
  }

  function listOf(ids) {
    const names = segmentsOf(ids).map(nameOf);
    return [names.slice(0, -1).join(", "), names.at(-1)].filter(Boolean).join(" and ");
  }

  function segmentAt(s_m) {
    return nameOf(segments.filter((s) => s.start_m <= s_m).pop());
  }

  function stretchName({ segment_ids }) {
    const parts = segmentsOf(segment_ids);
    return [parts[0], ...parts.slice(1).slice(-1)].map(nameOf).join(" to ");
  }

  /** Why a run with suspected_off_course does not count. The reconstruction sets that for a short path only, and a wide line has no mark. */
  function shortPath(ids = []) {
    return `its path through ${listOf(ids) || "a segment"} is much shorter than in the other runs`;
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

  // ---------- One card each: { tag, call, measure, lines } ----------
  function head({ last, short_sections }) {
    const run = rowOf(last.run_id);
    const time = last.official_time_s ?? last.time_s;
    return {
      title: [last.label, run.dnf ? "did not finish" : time && `${time.toFixed(3)} s`].filter(Boolean).join(" · "),
      note: [
        !run.dnf && time && (last.official_time_s ? "Official time." : "Recorded time."),
        last.cone_penalties > 0 && `${count(last.cone_penalties)} hit, which adds ${2 * last.cone_penalties} s.`,
        run.is_partial && "The recording does not cover the whole run.",
        run.suspected_off_course && `It is not a run to beat, because ${shortPath(short_sections)}.`,
      ].filter(Boolean).join(" "),
    };
  }

  /** How the plan after the run before went. Without a plan it is the stretch to fix of that run, and the text is null. */
  function outcome({ change_s, to_target_s, after_label, target_label, text, segment_ids }) {
    const name = segment_ids.length ? stretchName({ segment_ids }) : "";
    return {
      tag: text === null ? "Last fix" : "Last plan",
      call: !name ? "The course no longer has the stretch of this plan."
        : change_s === null ? `${name} cannot be compared with ${after_label}.`
        : `${name} was ${comparison(change_s)} in ${after_label}.`,
      lines: [
        text !== null && `You planned “${text}”`,
        to_target_s !== null && `It was ${comparison(to_target_s)} in ${target_label}.`,
      ].filter(Boolean),
    };
  }

  /** What to change in the stretch, in the words of the four findings that the brief can hold. */
  function action(fix) {
    if (fix.change === "arrive_slower") return `Arrive slower at ${listOf([fix.widest.segment_id])}.`;
    if (fix.change === "shorter_line") return `Drive a shorter line through ${stretchName(fix)}.`;
    if (fix.change === "brake_later") return `Brake later for ${listOf([fix.braking.segment_id])}.`;
    return `Carry more speed through ${listOf([fix.widest.segment_id])}.`;
  }

  function evidence(stretch, goal, lost) {
    const { change, entry, widest, braking, path_m: path, time_s, kept_s } = stretch;
    const unchecked = listOf(stretch.unchecked_sections);
    const place = listOf([widest.segment_id]);
    const beside = [
      seconds(time_s) !== seconds(kept_s) && `The segments beside it ${lost ? "gave" : "took"} back all but ${seconds(kept_s)}.`,
      unchecked && `${unchecked} beside it could not be checked.`,
    ].filter(Boolean);
    return [
      change === "shorter_line"
        ? `You drove ${distance(path.last, 1)}, ${goal} drove ${distance(path.target, 1)}.`
        : change === "brake_later"
        ? `You began to brake ${distance(braking.target - braking.last)} earlier than ${goal}.`
        : `You entered ${place} at ${speed(entry.last_mps)}, ${goal} at ${speed(entry.target_mps)}.`,
      `You ${lost ? "lost" : "gained"} time fastest in ${place}, at ${speed(widest.last_mps)} against ${speed(widest.target_mps)}.`,
      beside.length && [`You ${lost ? "lost" : "gained"} ${seconds(time_s)} here.`, ...beside].join(" "),
    ];
  }

  /** The stretch to fix or to keep. Both compare with the run to beat, so a brief without one has neither. */
  function stretch(brief, kind) {
    const found = brief[kind];
    const goal = brief.target.label;
    const lost = kind === "fix";
    const tag = lost ? "Fix" : "Keep";
    const flagged = !lost && brief.flagged_sections.length
      && `${listOf(brief.flagged_sections)} ${brief.flagged_sections.length === 1 ? "is" : "are"} left out, because a cone may have been hit there.`;
    if (!found) {
      return { tag, call: `No net ${lost ? "loss" : "gain"} of 0.10 s or more.`, measure: "",
               lines: [`This counts the segments that can be compared with ${goal}.`, flagged].filter(Boolean) };
    }
    const name = stretchName(found);
    return {
      tag: `${tag} · ${name}`,
      call: lost ? action(found) : `Repeat ${name}.`,
      measure: `The net ${lost ? "loss" : "gain"} is ${seconds(found.kept_s)}.`,
      lines: [...evidence(found, goal, lost), flagged].filter(Boolean),
    };
  }

  /** How far a run that does not count is ahead of another one. */
  function ahead(run, other) {
    const lap = lapDelta(run, rowOf(other.run_id));
    return `${run.label} ${lap?.delta_s < 0 ? `was ${comparison(lap.delta_s, 3)}` : "ranks ahead of"} ${other.label}`;
  }

  /** The lap difference and why the ranking does not follow it. The rule is raceapp.analytics.ranking.rank_runs. */
  function disagreement({ last, target, short_sections }, lap) {
    const run = rowOf(last.run_id);
    const difference = `This run was ${comparison(lap.delta_s, 3)} ${target.label}`;
    if (last.cone_penalties) return `${difference}. That includes 2 s per cone, and a run with a cone is not a run to beat.`;
    if (run.is_partial) return `${difference}, but its recording does not cover the whole run, so it is not a run to beat.`;
    if (run.suspected_off_course) return `${difference}, but it is not a run to beat, because ${shortPath(short_sections)}.`;
    const official = [last, target].filter((r) => r.official_time_s !== null).length;
    if (lap.delta_s === 0 && official !== 1) return `${difference}. Equal times rank by the recorded time, then by the start of the run.`;
    return `${difference}${official === 1 ? " in recorded time" : ""}, but the ranking uses official times and estimates the missing ones.`;
  }

  function beat(brief) {
    const { last, target, leads } = brief;
    if (!target) {
      return { tag: "Beat", call: "There is no other settled run to compare with.", measure: "", lines: [
        "A run is settled when it is complete, has no penalty and no open cone check, and has no segment with a much shorter path than in the other runs.",
      ] };
    }
    const best = rowOf(bestId);
    const lap = lapDelta(rowOf(last.run_id), rowOf(target.run_id));
    const agrees = lap && (leads ? lap.delta_s < 0 : lap.delta_s > 0);
    const gap = agrees && seconds(lap.delta_s, 3);
    const time = lap?.clock === "Official times"
      ? `took ${seconds(target.official_time_s, 3)} officially`
      : `took ${seconds(target.time_s, 3)} in recorded time`;
    return {
      tag: "Beat",
      call: leads ? `This run ${last.open_cones.length ? "leads if no cone was hit" : "is the one to beat"}${agrees ? `, by ${gap}` : ""}.`
        : `Beat ${target.label}.`,
      measure: agrees && !leads ? `It was ${gap} faster.` : "",
      lines: [
        leads ? `${target.label} is next. It ${time}.` : `${target.label} ${time}.`,
        lap && !agrees && disagreement(brief, lap),
        agrees && last.cone_penalties > 0 && "The difference includes 2 s per cone.",
        best?.suspected_off_course && best.id !== last.run_id && `${ahead(best, leads ? last : target)}, but ${shortPath()}.`,
      ].filter(Boolean),
    };
  }

  /** The runs with an open cone check that matters here, each with its text and the names of its cones. */
  function checks({ last, target, leads, unsettled }) {
    const names = (run) => run.open_cones.map((cue) =>
      `Cone ${cue.cone_id}${cue.s_m === null ? "" : ` in ${segmentAt(cue.s_m)}`}`);
    const flags = (run) => `the rear camera flags ${count(run.open_cones.length)} in it`;
    // A run behind the leader can only become the next one.
    const standing = (run) => (leads && !(lapDelta(rowOf(run.run_id), rowOf(last.run_id))?.delta_s < 0)
      ? `${run.label} would be next instead of ${target.label}` : ahead(rowOf(run.run_id), leads ? last : target));
    return [
      ...(last.open_cones.length ? [{ run: last, cones: names(last),
        text: `The rear camera flags ${count(last.open_cones.length)} in this run. Each cone hit adds 2 s.` }] : []),
      ...unsettled.map((run) => ({ run, cones: names(run), text: target
        ? `${standing(run)}, but ${flags(run)}.`
        : `${run.label} is not settled, because ${flags(run)}.` })),
    ];
  }

  return { nameOf, segmentAt, stretchName, action, head, outcome, stretch, beat, checks };
}

/** The stretches of a brief as the course drawing takes them. */
export function marked(brief) {
  return [["fix", "Fix"], ["keep", "Keep"]].filter(([kind]) => brief[kind]).map(([kind, name]) => ({ kind, name, ...brief[kind] }));
}

function extent({ centerline_xy: line }) {
  return [0, 1].map((k) => {
    const values = line.map((p) => p[k]);
    return [Math.min(...values), Math.max(...values)];
  });
}

/** Height over width of a course. */
export function courseRatio(course) {
  const [[left, right], [bottom, top]] = extent(course);
  return (top - bottom) / (right - left);
}

/** Draw the course with its marked stretches. A course often runs beside itself, so each label looks for free space. */
export function drawCourse(course, stretches, W, H) {
  const { s_m: stations, centerline_xy: line } = course;
  const [[left, right], [bottom, top]] = extent(course);
  const scale = Math.min((W - 72) / (right - left), (H - 72) / (top - bottom));
  const points = line.map(([x, y]) => [W / 2 + (x - (left + right) / 2) * scale, H / 2 - (y - (bottom + top) / 2) * scale]);
  const path = (from, to) => `M${points.slice(from, to + 1).map((p) => p.map((v) => v.toFixed(1)).join(" ")).join("L")}`;

  const at = (s_m) => Math.max(0, stations.findLastIndex((s) => s <= s_m));
  const marks = stretches.map(({ kind, name, start_m, end_m }) => ({ kind, name, from: at(start_m), to: at(end_m) }));
  const labels = [
    ...marks.map(({ kind, name, from, to }) => [kind, name, points[Math.round((from + to) / 2)]]),
    ["start", "Start", points[0]],
    ["finish", "Finish", points[points.length - 1]],
  ];

  const arrows = [];
  let travelled = 25;
  for (let i = 3; i < points.length - 3; i++) {
    travelled += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    if (travelled < 60) continue;
    // On a highlighted stretch only its own direction may show, also where another leg crosses it.
    if (marks.some(({ from, to }) => (i < from || i > to)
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
  return `
    <svg viewBox="0 0 ${W} ${H}" aria-hidden="true">
      ${marks.map(({ kind, from, to }) => `<path class="nr-line-${kind}" d="${path(from, to)}"/>`).join("")}
      <path class="nr-course" d="${path(0, points.length - 1)}"/>
      ${arrows.join("")}
      <circle class="nr-gate" cx="${start[0]}" cy="${start[1]}" r="5"/>
      <rect class="nr-gate" x="${finish[0] - 5}" y="${finish[1] - 5}" width="10" height="10"/>
      ${texts.join("")}
    </svg>`;
}
