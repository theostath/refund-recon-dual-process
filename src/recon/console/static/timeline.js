// Who did what on a case, in order. Steps do not name their worker, but every call to a model
// does, so a change of worker is read from the calls.

import { h, icon } from "./dom.js";
import { actor, callName, clockTime, count, duration, isBookkeeping, stepName } from "./words.js";
import { button } from "./parts.js";

/** The calls that never got an answer because their worker was gone. */
export function lostCalls(detail, living) {
  const last = detail.attempts.at(-1);
  return detail.attempts.filter((call) =>
    call.status === "started" && (call !== last || call.process_id !== living));
}

/** The process IDs of the workers on this case, in order. */
export const workersOf = (detail) => [...new Set(detail.attempts.map((call) => call.process_id))];

function entries(detail, living, everything) {
  const calls = new Map(detail.attempts.map((call) => [call.id, call]));
  const lost = new Set(lostCalls(detail, living).map((call) => call.id));
  const workers = workersOf(detail);
  const attempts = detail.timeline.filter((one) => one.source === "attempt");
  const covers = (step, call) => step.started_at <= call.started_at && (step.finished_at ?? Infinity) >= call.started_at;

  // A worker's share of the timeline begins with the step in which it made its first call, or
  // right after the call that the worker before it lost.
  const starts = workers.map((worker, i) => {
    if (i === 0) return -Infinity;
    const first = attempts.find((one) => one.process_id === worker);
    const before = attempts.filter((one) => one.process_id === workers[i - 1]).at(-1);
    if (before && lost.has(before.attempt_id)) return before.started_at + 0.5;
    const step = detail.timeline.find((one) => one.source === "step" && first && covers(one, first));
    return (step ?? first)?.started_at ?? Infinity;
  });
  const workerAt = (at) => workers[Math.max(0, starts.findLastIndex((start) => start <= at))] ?? null;

  const found = detail.timeline.map((one, i) => {
    const call = calls.get(one.attempt_id) ?? null;
    if (one.source === "attempt") {
      return {
        key: one.attempt_id, at: one.started_at, end: one.finished_at, worker: one.process_id,
        title: call ? callName(call) : stepName(one.name), call, lost: lost.has(one.attempt_id),
        failed: one.status === "failed", running: one.status === "started" && !lost.has(one.attempt_id),
        again: call !== null && detail.attempts.some((other) => lost.has(other.id) && other.id !== call.id &&
          ["purpose", "turn", "revision", "output_try"].every((name) => other[name] === call[name])),
      };
    }
    const inCall = attempts.some((other) => covers(one, other) && other.finished_at !== null && other.finished_at <= (one.finished_at ?? Infinity));
    if (!everything && (isBookkeeping(one.name) || (inCall && one.status !== "error"))) return null;
    return {
      key: `${one.workflow_id}/${one.name}/${one.started_at}/${i}`, at: one.started_at, end: one.finished_at,
      worker: workerAt(one.started_at), title: stepName(one.name), failed: one.status === "error", small: everything && isBookkeeping(one.name),
    };
  }).filter(Boolean);
  for (const review of detail.reviews) {
    const decision = review.decision;
    if (!decision) continue;
    const did = { approve: "approved the proposal", reject: "rejected the proposal", replace: "chose another correction" };
    found.push({ key: `decision/${review.id}`, at: decision.decided_at, end: null, worker: null, person: true, title: `${actor(decision.decided_by)} ${did[decision.kind] ?? decision.kind}` });
  }
  return found.sort((a, b) => a.at - b.at);
}

function line(entry, start) {
  const took = entry.end === null || entry.person ? null : duration(entry.end - entry.at);
  const kind = entry.lost ? "lost" : entry.person ? "person" : entry.failed ? "failed" : entry.running ? "running" : entry.small ? "small" : "plain";
  return h(`li.event.${kind}`, { "data-key": entry.key },
    h("time", { datetime: new Date(entry.at).toISOString(), title: clockTime(entry.at) }, `+${duration(entry.at - start)}`),
    h("span.dot", { "aria-hidden": "true" }, entry.lost ? icon("no") : entry.person ? icon("person") : null),
    h("span.event-text", null, h("span", null, entry.title),
      entry.lost ? h("span.under", null, "The worker stopped before the answer was saved. What this call cost is unknown.") : null,
      entry.again && !entry.lost ? h("span.under", null, "Asked again, because the first answer was lost.") : null,
      entry.running ? h("span.under", null, "Waiting for the answer") : null,
      entry.failed ? h("span.under", null, "This failed.") : null),
    h("span.took", null, took));
}

export function timeline(detail, living, everything) {
  const all = entries(detail, living, everything);
  if (!all.length) return h("p.quiet", { "data-key": "none" }, detail.case.state === "queued" ? "No work has been done yet." : "No step is recorded.");
  const workers = workersOf(detail);
  const start = all[0].at;
  const groups = [];
  for (const entry of all) {
    const worker = entry.worker ?? groups.at(-1)?.worker ?? workers[0] ?? null;
    if (!groups.length || groups.at(-1).worker !== worker) groups.push({ worker, entries: [] });
    groups.at(-1).entries.push(entry);
  }
  const content = groups.map((group, i) => {
    const place = workers.indexOf(group.worker);
    const lost = groups[i - 1]?.entries.some((entry) => entry.lost);
    const before = groups[i - 1]?.entries.at(-1);
    const gap = before ? group.entries[0].at - (before.end ?? before.at) : 0;
    return [
      i === 0 ? null : h("div.crash", { "data-key": `crash-${i}` }, icon("break"),
        h("p", null, h("strong", null, lost ? `Worker ${groups[i - 1].worker} stopped in the middle` : `Another worker took over`),
          h("span.under", null, `Worker ${group.worker} went on ${duration(gap)} later, from the last saved step.`))),
      h(`div.shift.shift-${Math.max(0, place) % 2}`, { "data-key": `shift-${i}` },
        group.worker === null ? null : h("h3.worker", null,
          workers.length > 1 ? `${["First", "Second", "Third", "Fourth"][place] ?? "Next"} worker ` : "Worker ",
          h("span", null, `process ${group.worker}`)),
        h("ol.events", null, group.entries.map((entry) => line(entry, start)))),
    ];
  });
  return [
    h("div.timeline", { "data-key": "timeline" }, content),
    detail.steps_known
      ? button(everything ? "Show fewer steps" : "Show every step", { "data-do": "steps", "data-key": "steps", "aria-pressed": String(everything) }, "small")
      : h("p.quiet", { "data-key": "unknown" }, "The list of steps cannot be read here, so only the calls to models are shown."),
    workers.length > 1 ? h("p.quiet", { "data-key": "how" }, `${count(workers.length, "worker")} made calls for this case. Steps between calls are placed with the worker that must have done them.`) : null,
  ];
}
