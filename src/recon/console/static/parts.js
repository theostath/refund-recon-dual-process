// Pieces that several pages use.

import { h, icon } from "./dom.js";
import {
  action, actor, capital, cause, cost, count, dollars, exactly, finding, KINDS, modelName, money, reason, stateOf, when,
} from "./words.js";

export const caseLink = (row) => `#/case/${encodeURIComponent(row.run_id)}/${encodeURIComponent(row.case_id)}`;
export const runLink = (id) => `#/run/${encodeURIComponent(id)}`;

/** A moment in short, with the exact one as its title. */
export const moment = (at) => h("time", { datetime: new Date(at).toISOString(), title: exactly(at) }, when(at));

export function stateMark(code) {
  const state = stateOf(code);
  return h(`span.state.${state.tone}`, null, icon(state.icon), h("span", null, state.name));
}

export const mark = (tone, name, text) => h(`span.state.${tone}`, null, icon(name), h("span", null, text));

/** A section with the same header everywhere. */
export function section(key, title, { note = null, tools = null, wide = false } = {}, ...content) {
  return h(
    `section.section${wide ? ".wide" : ""}`,
    { "data-key": key, id: `s-${key}`, "aria-labelledby": `t-${key}` },
    h("header.section-head", null, h("h2", { id: `t-${key}` }, title), tools),
    note ? h("p.section-note", null, note) : null,
    h("div.section-body", null, content),
  );
}

/** Names and values. */
export const pairs = (...items) =>
  h("dl.pairs", null, items.filter(Boolean).map(([name, ...value]) => h("div", null, h("dt", null, name), h("dd", null, value))));

/**
 * A table that becomes a list of cards on a narrow screen.
 * `columns` are [title, kind], where the kind "sum" aligns numbers to the right.
 */
export function table(label, columns, rows, { className = "" } = {}) {
  return h(
    `table.table${className ? `.${className}` : ""}`,
    { "aria-label": label, role: "table" },
    h("thead", { role: "rowgroup" }, h("tr", { role: "row" }, columns.map(([title, kind]) =>
      h("th", { scope: "col", role: "columnheader", class: kind ?? null }, title)))),
    h("tbody", { role: "rowgroup" }, rows.map(({ cells, ...attributes }) =>
      h("tr", { role: "row", ...attributes }, cells.map((cell, i) =>
        h("td", { role: "cell", class: columns[i][1] ?? null, "data-label": columns[i][0] }, h("div", null, cell)))))),
  );
}

export function loading(rows = 5) {
  return h("div.loading", { "data-key": "loading", role: "status" },
    h("span.unseen", null, "Loading"),
    Array.from({ length: rows }, () => h("div.bone", { "aria-hidden": "true" })));
}

export const empty = (title, ...content) =>
  h("div.empty", { "data-key": "empty" }, h("p.empty-title", null, title), content.length ? h("p", null, content) : null);

export const button = (text, attributes, kind = "") =>
  h(`button.button${kind ? `.${kind}` : ""}`, { type: "button", ...attributes }, text);

export const modeText = (mode) =>
  mode === "replay" ? "saved answers, nothing paid" : "real models, paid";

/** What a cost means: in replay mode nobody paid it. */
export const costNote = (mode) => (mode === "replay" ? "price of the saved answers, not paid" : "paid");

export function runLine(run) {
  return [
    run.kind === "full" ? null : `${KINDS[run.kind] ?? run.kind}. `,
    "Started ", moment(run.created_at), ` by ${actor(run.started_by)}. `,
    "System 2 is ", h("span", { title: run.model }, modelName(run.model)), ` with ${run.effort} effort. `,
    `Mode: ${run.mode}, ${modeText(run.mode)}.`,
  ];
}

/** What happened to a case, in one line below its state. */
export function story(row) {
  const { state, proposed, final } = row;
  if (state === "posted" && final) return `${capital(action(final))}: ${finding(final)}.`;
  if (state === "closed_match") return "There is nothing to correct.";
  if (state === "closed_no_correction" && final) return `${capital(finding(final))}.`;
  if (state === "in_review") {
    const why = row.cause === null ? "A person has to decide" : capital(cause(row.cause));
    return `${why}. ${proposed ? `Proposal: ${action(proposed)}, because ${finding(proposed)}.` : "There is no proposal."}`;
  }
  if (state === "investigating" && row.reasons?.length) return `System 2 was asked, because ${reason(row.reasons[0])}.`;
  if (state === "decision_queued" && proposed) return `The proposal was to ${action(proposed)}.`;
  if (state === "closed_rejected" && proposed) return `It was not approved to ${action(proposed)}.`;
  return `${capital(stateOf(state).end)}.`;
}

export function moved(row) {
  if (row.posted_cents !== null) return h("strong", null, money(row.posted_cents));
  if (row.state === "already_posted") return h("span.quiet", null, "Not by this run");
  if (["queued", "investigating", "in_review", "decision_queued"].includes(row.state)) return h("span.quiet", null, "Not yet");
  return h("span.quiet", null, "None");
}

export function costCell(row) {
  if (!row.attempts && row.attempts !== undefined) return h("span.quiet", null, "No model asked");
  return [
    h("span", null, dollars(row.cost_nusd)),
    row.unknown_costs ? " " : null,
    row.unknown_costs ? h("span.unknown", null, `and ${count(row.unknown_costs, "call")} of unknown cost`) : null,
  ];
}

export { cost };
