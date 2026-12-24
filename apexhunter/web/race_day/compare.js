/**
 * What two runs did differently, in numbers and in words. Every value is measured, or the difference of two measured values.
 * The words say what was different. They do not claim a cause.
 */
import { conePenalty, distanceIn, lapDelta, speedIn } from "../js/measure.js";
import { sameBraking } from "./data.js";

const STRETCH = 3; // A driver can work on one place at a time, so a stretch has at most three sections.
// The smallest differences that are worth a word. Next run uses the same steps for speed and braking.
const STEP = { mps: 0.7, brake_m: 5, throttle_m: 5, path_m: 1.5 };

/** A function that works out the answer for each argument once and then gives the same one again. It fits answers that never change. */
function once(answer) {
  const known = new Map();
  return (about) => {
    if (!known.has(about)) known.set(about, answer(about));
    return known.get(about);
  };
}

/** The comparison of run `a` with run `b`, which are tracks of the event. `words` is the wording of brief.js. Two runs always compare in the same way, so it keeps the answers that take long to find. */
export function comparison(event, a, b, words, metric) {
  const { split, braking, fault } = event;
  const unit = metric ? "km/h" : "mph";
  const seconds = (s, digits = 2) => `${Math.abs(s).toFixed(digits)}\xa0s`;
  const speed = (mps) => `${speedIn(metric, mps)}\xa0${unit}`;
  const length = (m) => distanceIn(metric, Math.abs(m)).replace(" ", "\xa0");
  // The table beside the words shows both values, so their difference is the one of the shown values.
  const speedApart = (p, q) => `${Math.abs(speedIn(metric, p) - speedIn(metric, q)).toFixed(1)}\xa0${unit}`;
  const placeApart = (p, q, from) => {
    const [x, y] = [p, q].map((m) => parseInt(distanceIn(metric, m - from), 10));
    return `${Math.abs(x - y)}\xa0${metric ? "m" : "ft"}`;
  };

  /** The place in a section where the faster run had its largest advantage in speed, without the places that were not recorded. `sign` is 1 when run b was faster. */
  function widest({ start_m, end_m }, sign) {
    let found = null;
    const [one, two] = [{}, {}];
    for (let s = Math.ceil(start_m); s <= end_m; s++) {
      const [ta, tb] = [a.timeAt(s), b.timeAt(s)];
      if (a.inGap(ta) || b.inGap(tb)) continue;
      const [va, vb] = [a.at(ta, one).mps, b.at(tb, two).mps];
      const gain = sign * (vb - va);
      if (gain > (found?.gain ?? 0)) found = { s_m: s, a_mps: va, b_mps: vb, gain };
    }
    return found;
  }

  /** Which run was on a pedal first in a section, and by how much. A pedal is null when the two runs do not compare there. */
  function pedals(segment) {
    const [p, q] = [a, b].map((t) => braking(t, segment));
    const [x, y] = [a, b].map((t) => t.sections[segment.id]?.throttle_on_m ?? null);
    const told = (s, t) => ({ early: s < t ? a : b, late: s < t ? b : a, m: Math.abs(s - t), text: placeApart(s, t, segment.start_m) });
    return {
      brake: sameBraking(p, q) && p.start_m !== q.start_m ? told(p.start_m, q.start_m) : null,
      throttle: x !== null && y !== null && x !== y ? told(x, y) : null,
    };
  }

  /** The differences that go with the lost time, the clearest first. `slow` is the slower run of the section. */
  function differences(segment, slow, fast) {
    const [x, y] = [slow, fast].map((t) => t.sections[segment.id]);
    const { brake, throttle } = pedals(segment);
    const found = [];
    const add = (size, step, text) => { if (size >= step) found.push({ weight: size / step, text }); };
    const slower = (key) => (x[key] === null || y[key] === null ? 0 : y[key] - x[key]);
    if (brake?.early === slow) add(brake.m, STEP.brake_m, `braked ${brake.text} earlier`);
    add(slower("slowest_mps"), STEP.mps, `was ${speedApart(y.slowest_mps, x.slowest_mps)} slower at its slowest place`);
    if (throttle?.late === slow) add(throttle.m, STEP.throttle_m, `was back on the throttle ${throttle.text} later`);
    add(x.path_m - y.path_m, STEP.path_m, `drove ${length(x.path_m - y.path_m)} more`);
    add(slower("exit_mps"), STEP.mps, `left ${speedApart(y.exit_mps, x.exit_mps)} slower`);
    return found.sort((p, q) => q.weight - p.weight);
  }

  /** Why the difference in these sections does not count, as sentences. A cut or a gap in the recording makes a run look fast. */
  function faults(parts) {
    const names = (why) => [a, b].filter((t, i, all) => all.indexOf(t) === i && parts.some((g) => fault(t, g) === why)).map((t) => t.label).join(" and ");
    const [cut, unseen] = [names("path"), names("recording")];
    return [
      cut && `This does not count, because ${cut} drove a much shorter path here.`,
      unseen && `This does not count, because too little of ${unseen} was recorded here.`,
    ].filter(Boolean);
  }

  /** Why the clocks parted in a section, as at most three short sentences, and the section before it when the speeds already differed at the entry. */
  const reasons = once((segment) => {
    const against = faults([segment]);
    if (against.length) return { lines: against, before: null };
    const lines = [];
    let before = null;
    const diff_s = total([segment]);
    if (diff_s !== null && Number(diff_s.toFixed(2)) !== 0) {
      const [slow, fast] = diff_s > 0 ? [a, b] : [b, a];
      const [x, y] = [slow, fast].map((t) => t.sections[segment.id]);
      const [first, second] = differences(segment, slow, fast);
      const place = advantage(segment);
      if (first) lines.push(`${slow.label} ${[first, second].filter(Boolean).map((d) => d.text).join(" and ")}.`);
      else if (place?.gain >= STEP.mps) {
        const [vs, vf] = slow === a ? [place.a_mps, place.b_mps] : [place.b_mps, place.a_mps];
        lines.push(`At one place ${slow.label} had ${speed(vs)} and ${fast.label} had ${speed(vf)}.`);
      }
      if (x.entry_mps !== null && y.entry_mps - x.entry_mps >= STEP.mps && segment.start_m > 0) {
        before = event.segments[event.segments.indexOf(segment) - 1];
        lines.push(`${slow.label} already came in ${speedApart(y.entry_mps, x.entry_mps)} slower.`);
      }
    }
    const unseen = (track) => track.replay.gaps.some(([from, to]) => to > track.timeAt(segment.start_m) && from < track.timeAt(segment.end_m));
    const lost = [a, b].filter(unseen).map((t) => t.label);
    if (lost.length) lines.push(`Part of ${lost.join(" and ")} was not recorded here.`);
    return { lines, before };
  });

  /** The place of the largest advantage of the run that was faster in a section. */
  const advantage = once((segment) => {
    const diff_s = total([segment]);
    return diff_s ? widest(segment, Math.sign(diff_s)) : null;
  });

  /** What a row of sections gave or cost run a, or null when one of them cannot be compared. `fair` is false when the difference does not count. */
  function verdict(parts) {
    const diff_s = total(parts);
    return diff_s === null ? null : { diff_s, even: Number(diff_s.toFixed(2)) === 0, lost: diff_s > 0, amount: seconds(diff_s), fair: fair(parts) };
  }

  const fair = (parts) => parts.every((g) => !fault(a, g) && !fault(b, g));

  function total(parts) {
    const all = parts.map((g) => [split(a, g), split(b, g)]);
    return all.flat().includes(null) ? null : all.reduce((sum, [x, y]) => sum + x - y, 0);
  }

  /** The stretch of at most three sections with the largest loss (sign 1) or gain (sign -1) of run a. */
  function largest(sign) {
    let found = null;
    event.segments.forEach((_, i) => {
      for (let n = 1; n <= STRETCH && i + n <= event.segments.length; n++) {
        const parts = event.segments.slice(i, i + n);
        const diff = fair(parts) ? total(parts) : null;
        // A longer stretch must add something, so that the shortest one that says it wins.
        if (diff !== null && sign * diff > (found ? sign * found.diff_s + 0.005 : 0.005)) found = { parts, diff_s: diff };
      }
    });
    return found && { ...found, start_m: found.parts[0].start_m, end_m: found.parts.at(-1).end_m, segment_ids: found.parts.map((g) => g.id) };
  }

  /** The brief of run a. It compares with the run to beat, so it says nothing when run b is another one. */
  const brief = event.raw.briefs[a.id]?.target?.run_id === b.id ? event.raw.briefs[a.id] : null;

  /** What the brief says about exactly these sections, as { tag, text }, or null. */
  function advice(ids) {
    const same = (stretch) => stretch?.segment_ids.join() === ids.join();
    if (same(brief?.fix)) return { tag: "To fix", text: words.action(brief.fix) };
    return same(brief?.keep) ? { tag: "To keep", text: "" } : null;
  }

  /** The lap difference on one clock, or null when the runs do not compare. */
  const lap = lapDelta(a.run, b.run);

  /** The finding for the headline. For a run and its run to beat it is the stretch to fix of the brief. */
  const finding = once(() => {
    const { fix } = brief ?? {};
    const parts = fix && event.segments.filter((g) => fix.segment_ids.includes(g.id));
    const stretch = fix ? { start_m: fix.start_m, end_m: fix.end_m, segment_ids: fix.segment_ids, diff_s: total(parts) ?? fix.time_s, parts }
      : largest((lap?.delta_s ?? 0) > 0 ? 1 : -1) ?? largest(1) ?? largest(-1);
    if (!stretch) return null;
    const lost = stretch.diff_s > 0;
    return {
      ...stretch, name: words.stretchName(stretch), lost, amount: seconds(stretch.diff_s),
      joint: stretch.segment_ids.length > 1 ? "from" : "in", tag: fix ? "Fix" : lost ? "Lost" : "Gained",
    };
  });

  function result() {
    if (!lap) return `${a.label} and ${b.label} have no lap times to compare.`;
    if (Number(lap.delta_s.toFixed(3)) === 0) return `${a.label} and ${b.label} took the same time.`;
    const [fast] = lap.delta_s > 0 ? [b] : [a];
    const clock = lap.clock === "Recorded times" ? "" : " in official time";
    return `${fast.label} was ${seconds(lap.delta_s, 3)} faster${clock}.`;
  }

  return { pedals, reasons, faults, advantage, verdict, advice, finding, result, lap };
}
