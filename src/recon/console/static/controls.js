// Starting a run, the worker and the ledger book, and the diary of what people did.

import { startChoice } from "./choice.js";
import { h, icon } from "./dom.js";
import { actor, capital, clockTime, count, diary, dollars, exactly, modelName, MOMENTS, money, SYSTEMS, words } from "./words.js";
import { button, empty, loading, mark, moment, pairs, section, table } from "./parts.js";

const perMillion = (nusd) => `$${((nusd * 1e6) / 1e9).toFixed(2)}`;

export function startPage({ options, ui, summary, can, busy }) {
  const title = h("h1", { "data-key": "title" }, "Start a run");
  if (!can("start_run")) return { head: title, view: empty("Only an operator can start a run.") };
  if (!options) return { head: title, view: loading(4) };
  const form = ui.start;
  const { limited, offered, chosen, clear, request } = startChoice(options, form);
  const model = options.models.find((one) => one.id === request.model);
  const effort = request.effort;
  const free = new Set(options.clear_case_ids);
  const left = options.case_ids.length - offered.length;
  const asking = chosen - clear;
  const find = form.find.trim().toLowerCase();
  const replay = options.mode === "replay";
  const missing = form.which === null ? "Choose the cases first." : chosen === 0 ? "Tick at least one case." : null;
  return {
    model: model.id,
    head: [
      title,
      h("p.lead", { "data-key": "lead" }, "The models look at each case. No money moves unless a person approves it."),
      h("form.form", { id: "start-form", "data-form": "start", "data-key": "form" },
        h("fieldset", null, h("legend", null, "Which cases?"),
          h("label.option", null, h("input", { type: "radio", name: "which", value: "all", checked: form.which === "all", "data-change": "start" }), h("span", null, limited ? `All ${offered.length} cases that can be replayed` : `All ${offered.length} cases`)),
          h("label.option", null, h("input", { type: "radio", name: "which", value: "some", checked: form.which === "some", "data-change": "start" }), h("span", null, "Only some")),
          form.which === "some" ? h("div.pick", { "data-key": "pick" },
            h("label", { for: "find" }, `Find by ID (${count(chosen, "case")} ticked)`),
            h("input", { id: "find", type: "search", name: "find", value: form.find, "data-change": "start", autocomplete: "off", spellcheck: "false" }),
            h("div.ticks", null, [...offered].sort((a, b) => free.has(a) - free.has(b)).map((id) =>
              h("label.tick", { "data-key": id, hidden: find !== "" && !id.toLowerCase().includes(find) },
                h("input", { type: "checkbox", name: `case ${id}`, value: id, checked: form.cases.includes(id), "data-change": "start" }), h("span", null, id, h("span.under", null, free.has(id) ? "records agree" : "needs a model")))))) : null,
          left ? h("p.under", { "data-key": "left" }, `${count(left, "case")} left out: they need a model, and replay mode has no saved answers for them.`) : null),
        h("div.fields", null,
          h("div.field", null, h("label", { for: "model" }, "System 2 model"),
            h("select", { id: "model", name: "model", "data-change": "start" }, options.models.map((one) =>
              h("option", { value: one.id, selected: one === model, disabled: limited && one !== model, "data-key": one.id }, `${modelName(one.id)}${one.default ? " (default)" : limited ? " (no saved answers)" : ""}`))),
            h("p.under", null, `${perMillion(model.input_nusd_per_token)} for a million tokens read, ${perMillion(model.output_nusd_per_token)} for a million written.`)),
          h("div.field", null, h("label", { for: "effort" }, "Effort"),
            h("select", { id: "effort", name: "effort", "data-key": model.id, "data-change": "start" }, model.efforts.map((one) =>
              h("option", { value: one, selected: one === effort, disabled: limited && one !== effort, "data-key": one }, `${capital(one)}${limited && one !== effort ? " (no saved answers)" : ""}`))),
            h("p.under", null, "How long the model thinks before it answers.")))),
    ],
    view: h("div", { "data-key": "go" },
      h("p", null, replay
        ? `Mode: replay. Saved answers are used and nothing is paid.${limited ? " To try another model or the other cases, start the console in live mode." : " A case or a model without saved answers ends with a person, as something that went wrong."}`
        : `Mode: live. Real models are asked and paid. System 2 may cost up to ${dollars(model.case_limit_nusd)} for one case${asking ? `, so up to ${dollars(model.case_limit_nusd * asking)} for ${count(asking, "case")}` : ""}, and never more than what is left of the budget.`),
      clear ? h("p.notice", { "data-key": "clear" }, icon("same"), h("span", null, clear === chosen
        ? `The records agree in ${chosen === 1 ? "this case" : `all ${chosen} cases`}, so no model will be asked, whichever you choose.`
        : `In ${clear} of the ${chosen} cases the records agree, so no model is asked about ${clear === 1 ? "it" : "them"}.`)) : null,
      summary?.worker.process_id === null ? h("p.notice.wait", { "data-key": "idle" }, icon("care"), h("span", null, "No worker is running. The cases will wait in line until one is started.")) : null,
      h("div.buttons", null,
        h("button.button.primary", { type: "submit", form: "start-form", "data-action": "start-run", disabled: busy || missing !== null }, chosen ? `Start with ${count(chosen, "case")}` : "Start"),
        missing ? h("span.quiet", null, missing) : null)),
  };
}

const SENDING = {
  on: "They are sent to Langfuse.",
  replay: "They stay on this machine, because replay mode sends nothing.",
  ci: "They stay on this machine, because this is an automatic test.",
  test: "They stay on this machine, because this is a test.",
  not_configured: "They stay on this machine, because no Langfuse account is set.",
};
const SENT = { pending: "to be sent", sending: "being sent", sent: "sent", uncertain: "uncertain: may have arrived", failed: "not sent" };

function workerSection(summary, can, busy) {
  const id = summary.worker.process_id;
  return section("worker", "Worker", { note: "The worker is the program that does the work on the cases. If it is killed, the next one goes on from the last saved step." },
    h("p.big", null, id === null ? mark("wait", "care", "No worker is running") : mark("good", "done", `Running as process ${id}`)),
    can("kill_worker") || can("restart_worker") ? h("div.buttons", null,
      can("restart_worker") ? button("Start a worker", { "data-action": "restart-worker", disabled: busy || id !== null }, id === null ? "primary" : "") : null,
      can("kill_worker") ? button("Kill the worker", { "data-action": "kill-worker", disabled: busy || id === null }, "danger") : null)
      : h("p.quiet", null, "Only an operator can stop or start it."));
}

function crashSection(summary, options, ui, can, busy) {
  const form = ui.crash;
  const point = options?.crash_points.find((one) => one.name === form.name);
  const armed = summary.crash_points.map((one) =>
    h("li", { "data-key": `${one.name}/${one.case_id}/${one.system}` }, icon("break"),
      h("span", null, `${words(MOMENTS, one.name)}, `, h("code", null, one.case_id), one.system && one.system !== "posting" ? `, ${words(SYSTEMS, one.system)}` : null,
        h("span.under", null, `set by ${actor(one.armed_by)} `, moment(one.armed_at)))));
  return section("crash", "Test crashes", { note: "Makes the worker die once, at a chosen moment of a case, to show that nothing is lost or done twice." },
    h("h3", null, "Set and not used yet"),
    armed.length ? h("ul.plain.rules", null, armed) : h("p", null, "None."),
    can("arm_crash_point") && options ? h("form.form", { "data-form": "crash", "data-key": "form" },
      h("h3", null, "Set one"),
      h("div.field", null, h("label", { for: "crash-case" }, "Case"),
        h("input", { id: "crash-case", name: "case_id", list: "case-ids", required: true, value: form.case_id, autocomplete: "off", spellcheck: "false", placeholder: "Type or choose a case ID", "data-change": "crash" }),
        h("datalist", { id: "case-ids" }, options.case_ids.map((id) => h("option", { value: id, "data-key": id })))),
      h("div.field", null, h("label", { for: "crash-name" }, "Moment"),
        h("select", { id: "crash-name", name: "name", required: true, "data-change": "crash" },
          h("option", { value: "", "data-key": "none" }, "Choose a moment"),
          options.crash_points.map((one) => h("option", { value: one.name, selected: one.name === form.name, "data-key": one.name }, words(MOMENTS, one.name))))),
      point?.systems.length ? h("div.field", { "data-key": "system" }, h("label", { for: "crash-system" }, "Which model"),
        h("select", { id: "crash-system", name: "system", required: true, "data-change": "crash" },
          h("option", { value: "", "data-key": "none" }, "Choose a model"),
          point.systems.map((one) => h("option", { value: one, selected: one === form.system, "data-key": one }, words(SYSTEMS, one))))) : null,
      h("div.buttons", null, h("button.button", { type: "submit", "data-action": "arm-crash-point", disabled: busy }, "Set the test crash")))
      : h("p.quiet", null, "Only an operator can set one."));
}

function bookSection(summary, can, busy) {
  const { book } = summary;
  return section("book", "Ledger book", { note: "Corrections are written to the current book, up to its limit. In one book, a case can be corrected only once." },
    pairs(["Current book", `number ${book.id}`], ["Opened", moment(book.opened_at), ` by ${actor(book.opened_by)}`],
      ["Corrections", count(book.entries, "entry", "entries")],
      ["Money moved", `${money(book.posted_cents)} of at most ${money(book.limit_cents)}`]),
    can("open_book") ? h("div.buttons", null, button("Open a new book", { "data-action": "open-book", disabled: busy })) : h("p.quiet", null, "Only an operator can open a new one."));
}

function budgetSection(summary) {
  const { budget, models } = summary;
  const left = Math.max(0, budget.limit_nusd - budget.cost_nusd - budget.reserved_nusd);
  return section("budget", "Money for models", { note: "Over all runs. Only live calls are paid, so only they count against the budget." },
    pairs(["Budget", dollars(budget.limit_nusd)],
      ["Spent", dollars(budget.cost_nusd), budget.unknown_costs ? h("span.unknown", null, ` and ${count(budget.unknown_costs, "call")} of unknown cost`) : null],
      budget.unknown_costs ? ["Held back for the unknown ones", dollars(budget.reserved_nusd)] : null,
      ["Left", dollars(left)]),
    models.length ? table("Cost by model", [["Model", "name"], ["Calls", "sum"], ["Cost", "sum"]], models.map((one) => ({
      "data-key": `${one.model}/${one.mode}`, cells: [
        [h("span", { title: one.model }, modelName(one.model)), h("span.under", null, one.mode === "replay" ? "saved answers, not paid" : "live, paid")],
        one.attempts,
        [h("span", null, dollars(one.cost_nusd)), " ", one.unknown_costs ? h("span.unknown", null, `and ${count(one.unknown_costs, "call")} of unknown cost`) : null]] })))
      : h("p.quiet", null, "No model has been asked yet."));
}

function telemetrySection(summary) {
  const { telemetry } = summary;
  const list = (states) => Object.entries(states).filter(([, many]) => many > 0).map(([state, many]) => `${many} ${words(SENT, state)}`).join(", ") || "none";
  return section("telemetry", "Recorded steps", { note: "Each step is recorded, so that a case can be followed from start to end (telemetry)." },
    h("p", null, SENDING[telemetry.delivery] ?? words({}, telemetry.delivery)),
    pairs(["Steps recorded", telemetry.spans],
      telemetry.delivery === "on" || telemetry.span_states.sent ? ["Sending of steps", list(telemetry.span_states)] : null,
      telemetry.delivery === "on" || telemetry.score_states.sent ? ["Sending of scores", list(telemetry.score_states)] : null,
      ["Could not be recorded", telemetry.failed_writes],
      telemetry.last_error ? ["Last problem", telemetry.last_error] : null));
}

export function controlsPage({ summary, options, ui, can, busy }) {
  const head = [
    h("h1", { "data-key": "title" }, "Worker and ledger"),
    h("p.lead", { "data-key": "lead" }, "What runs behind the cases: the worker, the ledger book, and the money for models."),
  ];
  if (!summary) return { head, view: loading() };
  return { head, view: h("div.columns", { "data-key": "columns" },
    h("div", null, workerSection(summary, can, busy), crashSection(summary, options, ui, can, busy)),
    h("div", null, bookSection(summary, can, busy), budgetSection(summary), telemetrySection(summary))) };
}

export const AUDIT_FIRST = 20;
export const AUDIT_MORE = 50;

export function auditPage({ data, can, busy }) {
  const head = [
    h("h1", { "data-key": "title" }, "Audit log"),
    h("p.lead", { "data-key": "lead" }, "Who did what, newest first. Nobody can change it."),
  ];
  if (!can("read_audit")) return { head, view: empty("Only an administrator can read the audit log.") };
  if (!data) return { head, view: loading(8) };
  if (!data.entries.length) return { head, view: empty("Nothing has been recorded yet.") };
  let day = null;
  const rows = [];
  for (const entry of data.entries) {
    const today = exactly(entry.at).split(",")[0];
    rows.push({
      "data-key": entry.id,
      cells: [[h("span", null, clockTime(entry.at)), today === day ? null : h("span.under", null, today)],
        actor(entry.actor), diary(entry.action),
        [target(entry.target), entry.detail === null ? null : h("span.under", null, details(entry.detail))]],
    });
    day = today;
  }
  return { head, view: section("audit", "Entries", { wide: true },
    table("Audit log", [["When", "name"], ["Who"], ["What"], ["About"]], rows),
    h("div.buttons", null,
      data.more ? button("Show more", { "data-do": "audit-more", disabled: busy }) : null,
      data.entries.length > AUDIT_FIRST ? button("Show less", { "data-do": "audit-less" }) : null)) };
}

function target(text) {
  if (text === null) return h("span.quiet", null, "Nothing in particular");
  const [kind, run, id] = text.split(":");
  if (kind === "case" && id) return h("a", { href: `#/case/${encodeURIComponent(run)}/${encodeURIComponent(id)}` }, id);
  if (kind === "worker") return `process ${run}`;
  if (kind === "book") return `book ${run}`;
  return h("code", null, text);
}

const details = (detail) =>
  typeof detail === "object" ? Object.entries(detail).map(([name, value]) => `${words({}, name)}: ${typeof value === "object" ? JSON.stringify(value) : words({}, value)}`).join(", ") : String(detail);
