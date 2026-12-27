// The results of a run, the cases that wait, and the list of runs.

import { h, icon } from "./dom.js";
import { actor, count, dollars, money, modelName, ORDER, stateOf, tally } from "./words.js";
import {
  button, caseLink, costCell, costNote, empty, loading, mark, moment, moved, runLine, runLink, section, stateMark, story, table,
} from "./parts.js";

const FILTERS = {
  all: ["All", () => true],
  waiting: ["Waiting for a person", (row) => row.state === "in_review"],
  moved: ["Money moved", (row) => row.posted_cents !== null],
  alone: ["Closed without a person", (row) => row.closed_without_person],
  busy: ["Still working", (row) => ["queued", "investigating", "decision_queued"].includes(row.state)],
};

// What needs a person comes first, then what is still moving, then what is done.
const RANK = { in_review: 0, decision_queued: 1, investigating: 1, queued: 2, posted: 3 };
const byNeed = (a, b) => (RANK[a.state] ?? 4) - (RANK[b.state] ?? 4) || (a.case_id < b.case_id ? -1 : 1);

function caseRow(row, withRun) {
  return {
    "data-key": `${row.run_id}/${row.case_id}`, "data-case-id": row.case_id, "data-state": row.state, class: "case-row",
    cells: [
      [h("a.row-link", { href: caseLink(row) }, row.case_id),
        withRun ? h("span.under", null, "waits since ", moment(row.waiting_since ?? row.updated_at)) : null],
      [stateMark(row.state), h("span.under", null, story(row)),
        row.error ? h("span.under.problem", null, `Problem: ${row.error}`) : null,
        row.closed_without_person ? h("span.tag", null, "Closed without a person") : null],
      moved(row),
      row.amount_at_stake_cents === null ? h("span.quiet", null, "Not known yet") : money(row.amount_at_stake_cents),
      costCell(row),
      moment(row.updated_at),
    ],
  };
}

const COLUMNS = [["Case", "name"], ["What happened"], ["Money moved", "sum"], ["At stake", "sum"], ["Model cost", "sum"], ["Last change", "sum time"]];

const cases = (label, rows, withRun = false) =>
  table(label, COLUMNS, [...rows].sort(byNeed).map((row) => caseRow(row, withRun)), { className: "cases" });

function answers(run, summary) {
  const here = run.states.in_review ?? 0;
  const waiting = summary?.waiting ?? here;
  const corrected = run.states.posted ?? 0;
  const states = Object.entries(run.states).sort((a, b) => ORDER.indexOf(a[0]) - ORDER.indexOf(b[0]));
  const elsewhere = waiting - here;
  return h("dl.answers", { "data-key": "answers" },
    h("div.answer.answer-states", null, h("dt", null, "What happened?"),
      h("dd", null, h("span.answer-main", null, count(run.cases, "case")),
        h("ul.tally", null, states.map(([code, many]) => {
          const state = stateOf(code);
          return h(`li.state.${state.tone}`, { "data-key": code }, icon(state.icon), h("span", null, h("b", null, many), ` ${tally(code, many)}`));
        })))),
    h("div.answer", null, h("dt", null, "Was money moved?"),
      h("dd", null, h("span.answer-main", null, run.posted_cents ? money(run.posted_cents) : "No"),
        h("span.under", null, corrected ? `in ${count(corrected, "correction")}, written to ledger book ${run.book_id}` : "This run has made no correction."))),
    h("div.answer", null, h("dt", null, "What waits for a person?"),
      h("dd", null, h("span.answer-main", null, waiting ? h("a", { href: "#/waiting" }, count(waiting, "case")) : "Nothing"),
        h("span.under", null, !waiting ? "No case needs a decision."
          : elsewhere > 0 ? `${here} in this run, ${elsewhere} in other runs` : waiting === 1 ? "It is in this run." : "All of them are in this run."))),
    h("div.answer", null, h("dt", null, "What did it cost?"),
      h("dd", null, h("span.answer-main", null, dollars(run.cost_nusd)), " ",
        run.unknown_costs ? h("span.unknown", null, `and ${count(run.unknown_costs, "call")} of unknown cost`) : null,
        h("span.under", null, costNote(run.mode)))));
}

export function resultsPage({ data, summary, ui, can, route }) {
  if (!data) return { head: h("h1", { "data-key": "title" }, "Results"), view: loading() };
  const { run, cases: rows, others } = data;
  if (run === null) {
    return {
      head: h("h1", { "data-key": "title" }, "Results"),
      view: empty("No case has been looked at yet.",
        can("start_run") ? h("a", { href: "#/start" }, "Start the first run") : "An operator can start a run. Its results then show here."),
    };
  }
  const working = (run.states.queued ?? 0) + (run.states.investigating ?? 0) + (run.states.decision_queued ?? 0);
  const idle = working > 0 && summary && summary.worker.process_id === null;
  const search = ui.search.trim().toLowerCase();
  const found = rows.filter((row) => FILTERS[ui.filter][1](row) && row.case_id.toLowerCase().includes(search));
  return {
    model: run.model,
    truth: true,
    head: [
      h("h1", { "data-key": "title" }, route.name === "run" ? "Results of one run" : "Results of the newest run"),
      h("p.lead", { "data-key": "lead" }, runLine(run)),
      idle ? h("p.notice.wait", { "data-key": "idle" }, icon("care"),
        h("span", null, `No worker is running, so ${count(working, "case")} cannot go on. `,
          can("restart_worker") ? h("a", { href: "#/controls" }, "Start a worker") : "An operator can start one.")) : null,
      answers(run, summary),
      run.cases > 0 && run.states.closed_match === run.cases ? h("p.notice", { "data-key": "unasked" }, icon("same"),
        h("span", null, `The records agree in ${run.cases === 1 ? "this case" : `all ${run.cases} cases`}, so no model was needed: neither Jev nor ${modelName(run.model)} was asked.`)) : null,
    ],
    view: [
      others?.length ? section("others", "Waiting from other runs", { wide: true }, cases("Cases of other runs that wait", others, true)) : null,
      section("cases", "Cases", {
        wide: true,
        tools: h("div.tools", null,
          h("div.filters", { role: "group", "aria-label": "Which cases to show" },
            Object.entries(FILTERS).map(([name, [title, test]]) =>
              button([title, h("span.many", null, ` ${rows.filter(test).length}`)],
                { "data-do": "filter", "data-value": name, "aria-pressed": String(ui.filter === name), "data-key": name }, "chip"))),
          h("label.search", null, h("span.unseen", null, "Find a case by its ID"), icon("look"),
            h("input", { type: "search", name: "search", "data-change": "search", placeholder: "Case ID", value: ui.search, autocomplete: "off", spellcheck: "false" }))),
      }, found.length ? cases("Cases of this run", found)
        : empty("No case fits.", button("Show all cases", { "data-do": "filter", "data-value": "all" }))),
    ],
  };
}

export function waitingPage({ data, can }) {
  const head = [
    h("h1", { "data-key": "title" }, "Waiting for a person"),
    h("p.lead", { "data-key": "lead" }, can("decide")
      ? "These cases of all runs need a decision. Open one to see why, and to decide."
      : "These cases of all runs need a decision by an approver. Open one to see why."),
  ];
  if (!data) return { head, view: loading(3), truth: true };
  return {
    head, truth: true,
    view: data.cases.length
      ? section("cases", count(data.cases.length, "case"), { wide: true }, cases("Cases that wait", data.cases, true))
      : empty("Nothing waits.", "Every case has been decided, or needed no decision."),
  };
}

export function runsPage({ data, can }) {
  const head = [
    h("h1", { "data-key": "title" }, "All runs"),
    h("p.lead", { "data-key": "lead" }, "A run looks at a set of cases with one System 2 model."),
  ];
  if (!data) return { head, view: loading() };
  if (!data.runs.length) {
    return { head, view: empty("There is no run yet.", can("start_run") ? h("a", { href: "#/start" }, "Start the first run") : null) };
  }
  const shown = data.runs.length < data.total ? `The newest ${data.runs.length} of ${data.total}` : null;
  const rows = data.runs.map((run) => ({
    "data-key": run.run_id, class: "case-row",
    cells: [
      [h("a.row-link", { href: runLink(run.run_id) }, moment(run.created_at)), h("span.under", null, `by ${actor(run.started_by)}`)],
      run.cases ? h("ul.tally", null, Object.entries(run.states).sort((a, b) => ORDER.indexOf(a[0]) - ORDER.indexOf(b[0])).map(([code, many]) =>
        h("li", { "data-key": code }, mark(stateOf(code).tone, stateOf(code).icon, `${many} ${tally(code, many)}`))))
        : h("span.quiet", null, "No case: all were skipped"),
      run.posted_cents ? h("strong", null, money(run.posted_cents)) : h("span.quiet", null, "None"),
      costCell(run),
      [h("span", { title: run.model }, modelName(run.model)), h("span.under", null, `${run.effort} effort, ${run.mode}`)],
    ],
  }));
  return {
    head, truth: true,
    view: section("runs", "Runs", { wide: true, note: shown },
      table("Runs", [["Started", "name"], ["Cases"], ["Money moved", "sum"], ["Model cost", "sum"], ["System 2 model"]], rows)),
  };
}
