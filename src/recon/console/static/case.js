// One case: what happened, why, and what a person can do about it.

import { aboutCase } from "./about.js";
import { boxState, examples, fits, isOld, kindText, placeOf, problemText, sourceName } from "./asking.js";
import { bar, h, icon } from "./dom.js";
import {
  action, actor, CALL_STATES, callName, CANCELABLE, capital, cause, CHECKS, count, DIFFERENCES, dollars, duration, exactly, finding,
  guardrail, modelName, money, number, percent, reason, recordDay, UNFINISHED, words,
} from "./words.js";
import { button, costCell, costNote, empty, loading, mark, moment, moved, pairs, runLink, section, stateMark, story, table } from "./parts.js";
import { lostCalls, timeline, workersOf } from "./timeline.js";

// Records with names that a person can follow

function recordList(refundCase) {
  if (!refundCase) return [];
  const { booking, payment, fare_rules: fare, refunds, settlement, chargebacks, linked_bookings: linked } = refundCase;
  const nth = (list, name, i) => (list.length > 1 ? `${name} ${i + 1}` : name);
  return [
    { ...payment, name: "Payment by the customer", amount: money(payment.amount_cents), day: `paid ${recordDay(payment.paid_on)}` },
    { ...booking, name: "Booking", amount: null, day: `cancelled ${recordDay(booking.cancelled_on)}` },
    { ...fare, name: "Cancellation fee in the fare rules", amount: money(fare.cancellation_fee_cents), day: "if the customer cancelled" },
    ...refunds.map((one, i) => ({ ...one, name: nth(refunds, "Refund", i), amount: money(one.amount_cents), day: `paid out ${recordDay(one.refunded_on)}` })),
    { ...settlement, name: "Money from the airline", amount: `${money(settlement.settled_cents)} of ${money(settlement.expected_cents)}`,
      day: `${settlement.settled_on ? `arrived ${recordDay(settlement.settled_on)}, ` : "nothing arrived, "}due ${recordDay(settlement.due_on)}` },
    ...chargebacks.map((one, i) => ({ ...one, name: nth(chargebacks, "Chargeback through the bank", i), amount: money(one.amount_cents), day: `opened ${recordDay(one.opened_on)}` })),
    ...linked.map((one, i) => ({ ...one, name: nth(linked, "Linked booking", i), amount: money(one.refund_outstanding_cents), day: "refund still owed" })),
  ];
}

function namesOf(refundCase) {
  const names = new Map(recordList(refundCase).map((record) => [record.id, record.name]));
  (refundCase?.notes ?? []).forEach((note, i, all) => names.set(note.id, all.length > 1 ? `Note ${i + 1}` : "The note"));
  return names;
}

const nameOf = (names, id) => names.get(id) ?? id;

/** A text of a model with its record IDs marked, so that their names can be seen. */
function withNames(text, names) {
  const parts = [];
  let rest = text;
  while (rest) {
    let at = -1;
    let id = null;
    for (const one of names.keys()) {
      const found = rest.indexOf(one);
      if (found >= 0 && (at < 0 || found < at)) [at, id] = [found, one];
    }
    if (id === null) break;
    parts.push(rest.slice(0, at), h("abbr", { title: names.get(id) }, id));
    rest = rest.slice(at + id.length);
  }
  return [...parts, rest];
}

const quote = (text) => h("blockquote", null, text);

function describe(candidate, names) {
  if (!candidate) return "a correction that is no longer among the options";
  const target = candidate.record_ids.length === 1 ? ` (${nameOf(names, candidate.record_ids[0])})` : "";
  return `${action(candidate)}${target}`;
}

const candidateOf = (facts, id) => facts?.candidates.find((one) => one.id === id) ?? null;

// Sections

/** What the case is about, before anything is judged: the facts, the notes and the possible answers. */
function aboutSection(detail, names) {
  const { refund_case: refundCase, facts, case: row } = detail;
  if (!refundCase) return null;
  const { notes } = refundCase;
  const [id, label] = row.final ? [row.final.id, "How it ended"] : row.proposed ? [row.proposed.id, "Proposed"] : [null, null];
  const open = !facts?.clear_match && facts?.candidates.length;
  const possible = open ? [...facts.candidates].sort((a, b) => (b.id === id) - (a.id === id)) : [];
  return h("section.about", { "data-key": "about", "aria-labelledby": "t-about" },
    h("div.about-part", null, h("h2", { id: "t-about" }, "What this case is about"),
      h("ul.about-facts", null, aboutCase(refundCase).facts.map((fact, i) => h("li", { "data-key": i }, fact)))),
    h("div.about-part", null, h("h2", null, notes.length === 1 ? "What the note says" : "What the notes say"),
      notes.length ? h("ul.plain", null, notes.map((note) => h("li", { "data-key": note.id, id: `record-${note.id}` }, quote(note.text)))) : h("p.quiet", null, "There are no notes.")),
    possible.length ? h("div.about-part.about-question", null, h("h2", null, "The question: what went wrong, and does money have to move?"),
      h("ul.about-options", null, possible.map((one) => h(`li${one.id === id ? ".picked" : ""}`, { "data-key": one.id },
        h("span", null, h("strong", null, capital(finding(one))), h("span.under", null, `Then: ${describe(one, names)}`)),
        one.id === id ? h("span.tag", null, label) : null)))) : null);
}

function decisionBox(detail, names, can, busy) {
  const { case: row, may_decide: may, facts } = detail;
  if (row.state !== "in_review" || row.review_item_id === null) return null;
  const proposed = row.proposed;
  const options = (facts?.candidates ?? []).filter((one) => one.id !== proposed?.id);
  const ids = { "data-item": row.review_item_id, disabled: busy };
  return h("section.decide", { "data-key": `decide-${row.review_item_id}`, "aria-labelledby": "t-decide" },
    h("h2", { id: "t-decide" }, proposed ? `Proposal: ${describe(proposed, names)}` : "There is no proposal to approve"),
    h("p", null,
      proposed ? `The reason given is that ${finding(proposed)}. ` : null,
      row.cause === "approval" ? "Nothing happens until a person approves it."
        : h("strong", null, `Take care: ${row.cause === null ? "a person has to look" : cause(row.cause)}.`)),
    row.waiting_since === null ? null : h("p.quiet", null, "Waiting since ", moment(row.waiting_since), "."),
    may?.allowed ? h("div", { "data-key": "may" },
      h("div.buttons", null,
        proposed ? button(`Approve: ${action(proposed)}`, { "data-action": "approve", ...ids }, "primary") : null,
        button("Reject", { "data-action": "reject", ...ids }, "danger")),
      options.length ? h("details", { "data-key": "other" },
        h("summary", null, "Choose another correction"),
        h("form.replace", { "data-form": "replace", "data-item": row.review_item_id },
          h("fieldset", null, h("legend", null, "What is right for this case?"),
            options.map((one) => h("label.option", { "data-key": one.id },
              h("input", { type: "radio", name: "candidate", value: one.id, required: true }),
              h("span", null, capital(describe(one, names)), h("span.under", null, `because ${finding(one)}`))))),
          h("button.button", { type: "submit", "data-action": "replace", disabled: busy }, "Carry out this one instead"))) : null)
      : h("p.notice", { "data-key": "may-not" }, icon("person"), h("span", null, may?.message ?? "You cannot decide this case.")),
  );
}

/** One question of the person who looks, with its answer or the reason why there is none. */
function questionItem(one, detail, names) {
  const source = (id) => h("a", { href: `#${placeOf(id)}`, "data-do": "jump", "data-value": placeOf(id), "data-key": id }, sourceName(id) ?? nameOf(names, id));
  const kind = kindText(one.kind);
  return h("li.asked", { "data-key": one.id },
    h("p.asked-question", null, h("span.unseen", null, "You asked: "), one.question),
    one.state === "answered" ? h("div.asked-answer", { "data-key": "answer" },
      kind ? h("p.tag", null, kind) : null,
      h("p.asked-text", null, withNames(one.answer, names)),
      one.sources.length ? h("p.asked-sources", null, h("span", null, "Based on: "), one.sources.map((id, i) => [i ? ", " : null, source(id)])) : null,
      h("p.quiet.asked-when", null, "The case as it stood ", moment(one.case_read_at), ".",
        isOld(one, detail.case.updated_at) ? h("strong", null, " It has changed since.") : null))
      : one.state === "failed" ? h("p.asked-failed", { "data-key": "failed" }, icon("care"), h("span", null, h("strong", null, "No answer. "), problemText(one.problem))) : null);
}

function questionBox(detail, names, { can, busy, ui, worker }) {
  const { asked, case: row } = detail;
  const box = boxState(asked, { allowed: can("ask"), worker, state: row.state });
  const known = new Map(names);
  for (const one of detail.facts?.candidates ?? []) known.set(one.id, describe(one, names));
  const [last, ...earlier] = [...(asked?.questions ?? [])].reverse();
  const item = (one) => questionItem(one, detail, known);
  const closed = !box.ready || busy;
  return section("question", "Ask about this case", { note: "Claude Haiku answers from the data of this case. It can be wrong, and it decides nothing. Only you see your questions here." },
    box.off ? h("p.notice", { "data-key": "off" }, icon("dash"), h("span", null, box.off)) : null,
    // A failed read passes, so the form stays: without it, a half-typed question would be gone.
    box.off && !(asked.error && can("ask")) ? null
      : h("form.asking", { "data-form": "question", "data-key": "form", "data-run": row.run_id, "data-case": row.case_id },
        h("label", { for: "question" }, "Your question"),
        h("textarea", { id: "question", name: "question", rows: 2, "data-change": "question", "aria-describedby": "question-hint", autocomplete: "off" }),
        h("p.quiet", { id: "question-hint" }, "Do not type personal data that the case does not have."),
        h("div.examples", { "data-key": "examples" }, h("span.quiet", null, "For example:"), examples().map((text) =>
          button(text, { "data-do": "example", "data-value": text, "data-key": text }, "chip"))),
        h("div.buttons", { "data-key": "send" },
          h("button.button.primary", { type: "submit", "data-action": "ask-question", disabled: closed || !fits(ui.question) }, "Ask"),
          h("span.quiet", null, ui.question.trim() && !fits(ui.question) ? "This is too long. A question has at most 500 characters." : box.left)),
        box.moving ? h("p.quiet", { "data-key": "moving" }, box.moving) : null),
    h("div.asked-now", { "data-key": "now", "aria-live": "polite" },
      box.waiting ? h("p.asked-waiting", { "data-key": "waiting" }, icon("clock"), h("span", null, box.waiting)) : null,
      last ? h("ol.plain", null, item(last)) : null),
    earlier.length ? h("details.asked-earlier", { "data-key": "earlier" }, h("summary", null, `Your earlier questions (${earlier.length})`), h("ol.plain", null, earlier.map(item))) : null);
}

function recordsSection(detail, names) {
  const { refund_case: refundCase, facts } = detail;
  if (!refundCase) {
    return section("records", "The records", {}, h("p.quiet", null, "This console does not have the records of this case."));
  }
  const rows = recordList(refundCase).map((record) => ({
    "data-key": record.id, id: `record-${record.id}`,
    cells: [
      [h("span", null, record.name), h("code.under", null, record.id)],
      record.amount ?? h("span.quiet", null, "No amount"),
      record.day,
      record.reference_text ? h("span.said", null, record.reference_text) : h("span.quiet", null, "None"),
    ],
  }));
  const differences = Object.entries(facts?.differences ?? {}).filter(([, cents]) => cents !== 0);
  return section("records", "The records", { note: `As they stood on ${recordDay(refundCase.as_of)}.` },
    table("Records", [["Record", "name"], ["Amount", "sum"], ["When"], ["Text on the record"]], rows),
    facts ? [h("h3", null, "What does not add up"),
      differences.length ? pairs(...differences.map(([name, cents]) =>
        [words(DIFFERENCES, name), name === "charged_back" ? money(cents) : `${money(Math.abs(cents))} ${cents > 0 ? "more" : "less"}`]))
        : h("p", null, "Nothing: all amounts agree.")] : null);
}

function jevSection(detail, names) {
  const { system1, facts, thresholds, case: row } = detail;
  const note = "Jev is the quick model (System 1). It picks from the possible corrections, twice: the second time they come in another order.";
  if (!system1) {
    const why = facts?.clear_match ? "Jev was not asked, because the records agree."
      : UNFINISHED.has(row.state) && row.state !== "in_review" ? "Jev has not answered yet." : "There is no answer by Jev.";
    return section("jev", "Jev's first look", { note }, h("p", null, why));
  }
  const { result, choice_a: first, choice_b: second } = system1;
  const share = (value, chosen) => [h("span", null, percent(value)), bar(value, null, chosen ? "chosen" : "")];
  const options = [...(facts?.candidates ?? [])].sort((a, b) => (result.order_a[b.id] ?? 0) - (result.order_a[a.id] ?? 0));
  const questions = [
    ["Is Jev sure of its first pick?", result.confidence_a, thresholds.confidence, true],
    ["Is Jev sure of its second pick?", result.confidence_b, thresholds.confidence, true],
    ["Is the evidence enough?", result.enough_evidence, thresholds.enough_evidence, true],
    ["Does a note contradict the records?", result.notes_contradict, thresholds.notes_contradict, false],
    ["Does a text give orders to the program?", result.suspected_instruction, thresholds.suspected_instruction, false],
  ].map(([question, value, limit, high]) => {
    const good = high ? value >= limit : value <= limit;
    return { "data-key": question, cells: [question, [h("span", null, percent(value)), bar(value, limit, good ? "" : "over")],
      mark(good ? "calm" : "wait", good ? "done" : "care", good ? "Fine" : high ? `Too low, needs ${percent(limit)}` : `Too high, limit is ${percent(limit)}`)] };
  });
  return section("jev", "Jev's first look", { note },
    h("p.verdict", null, `Jev's pick: ${describe(candidateOf(facts, first), names)}. `, first === second ? "It picked the same both times." : `The second time it picked: ${describe(candidateOf(facts, second), names)}.`),
    table("How likely Jev finds each correction", [["Possible correction", "name"], ["First order", "sum"], ["Other order", "sum"]],
      options.map((one) => ({ "data-key": one.id, cells: [
        [h("span", null, capital(describe(one, names))), h("span.under", null, finding(one))],
        share(result.order_a[one.id] ?? 0, one.id === first), share(result.order_b[one.id] ?? 0, one.id === second)] }))),
    h("h3", null, "Jev's other answers"),
    table("Jev's other answers", [["Question", "name"], ["Jev says", "sum"], ["Result"]], questions),
    row.reasons?.length ? [h("h3", null, "Why System 2 was asked as well"), h("ul", null, row.reasons.map((code) => h("li", { "data-key": code }, `${capital(reason(code))}.`)))]
      : h("p", null, "There was no reason to ask System 2."));
}

const FIELDS = {
  amount: "amount", cancellation_fee: "cancellation fee", expected: "confirmed amount", settled: "received amount",
  refund_outstanding: "refund still owed", cancelled_on: "day of cancelling", paid_on: "day of payment", refunded_on: "day of the refund",
  settled_on: "day the money arrived", due_on: "due day", opened_on: "opening day",
};
const field = (name) => words(FIELDS, name.replace(/_cents$/, ""));

function claimText(claim, names) {
  const name = (id) => h("abbr", { title: id }, nameOf(names, id));
  switch (claim.kind) {
    case "record_exists": return [name(claim.record_id), ": this record exists."];
    case "amount_equals": return [name(claim.record_id), `: the ${field(claim.field)} is ${money(claim.cents)}.`];
    case "date_relation": return [name(claim.record_a), `: the ${field(claim.field_a)} is ${{ before: "before", same_day: "the same as", after: "after" }[claim.relation]} the ${field(claim.field_b)} of `, name(claim.record_b), "."];
    case "note_meaning": return [name(claim.note_id), ": ", withNames(claim.statement, names)];
    default: return words({}, claim.kind);
  }
}

function proposalSection(detail, names) {
  const { proposal, check, facts, thresholds, case: row } = detail;
  const note = "System 2 is the slower, reasoning model. Its proposal is checked before anybody acts on it: code tests the facts, and Jev judges what needs reading.";
  if (!proposal) {
    const busy = row.state === "investigating" && row.reasons?.length;
    return section("proposal", "System 2's proposal", { note }, h("p", null,
      busy ? "System 2 is still working on it." : row.reasons?.length ? "System 2 made no proposal." : "System 2 was not asked."));
  }
  const chosen = candidateOf(facts, proposal.candidate_id);
  const scores = check?.claim_scores ?? [];
  const failed = new Set((check?.failed_claims ?? []).map((claim) => JSON.stringify(claim)));
  const claims = proposal.claims.map((claim, i) => {
    const score = scores[i];
    const bad = failed.has(JSON.stringify(claim));
    const known = check !== null && check.status !== "unavailable" && scores.length > 0;
    return { "data-key": `${i}`, cells: [
      claimText(claim, names),
      !known ? h("span.quiet", null, "Not checked") : score === null || score === undefined ? "by code" : [h("span", null, `Jev: ${percent(score)}`), bar(score, thresholds.check, bad ? "over" : "")],
      !known ? mark("off", "dash", "Open") : bad ? mark("bad", "no", "Does not hold") : mark("good", "done", "Holds")] };
  });
  return section("proposal", "System 2's proposal", { note },
    h("p.verdict", null, `${capital(describe(chosen, names))}${chosen ? `, because ${finding(chosen)}` : ""}.`),
    h("h3", null, "Its explanation"), h("blockquote", null, withNames(proposal.explanation, names)),
    h("h3", { id: "check" }, "The check"),
    check === null ? h("p", null, "The proposal has not been checked yet.") : [
      h("p", null, mark({ passed: "good", failed: "bad" }[check.status] ?? "wait", { passed: "done", failed: "no" }[check.status] ?? "care", words(CHECKS, check.status))),
      check.support_score === null ? h("p.quiet", null, "There is no score for this version of the proposal.")
        : h("div.score", null, h("span", null, `Jev is ${percent(check.support_score)} sure that the evidence supports the proposal. At least ${percent(thresholds.check)} is needed.`),
          bar(check.support_score, thresholds.check, check.support_score < thresholds.check ? "over" : "")),
    ],
    claims.length ? table("What the proposal rests on", [["What the proposal rests on", "name"], ["Checked", "sum"], ["Result"]], claims) : h("p.quiet", null, "The proposal names no evidence."));
}

function guardrailSection(detail) {
  const rows = detail.guardrails.map((event, i) => {
    const { rule, result } = guardrail(event);
    const limit = event.detail?.limit;
    return h("li", { "data-key": i }, icon("care"), h("span", null, h("strong", null, rule), `: ${result}`, limit === undefined ? "." : ` (limit: ${limit}).`),
      moment(event.created_at));
  });
  return section("guardrails", "Safety rules that stepped in", { note: "Fixed rules in the code limit what the models can read, ask for and spend." },
    rows.length ? h("ul.plain.rules", null, rows) : h("p", null, "None had to."));
}

function callsSection(detail, living) {
  const lost = new Set(lostCalls(detail, living).map((call) => call.id));
  const workers = workersOf(detail);
  const rows = detail.attempts.map((call) => {
    const gone = lost.has(call.id);
    const status = gone ? mark("bad", "no", "Lost: its worker stopped")
      : call.status === "started" ? mark("work", "work", "Being asked")
        : call.status === "failed" ? mark("bad", "no", CALL_STATES.failed) : mark("good", "done", words(CALL_STATES, call.status));
    const many = [call.attempt_number > 1 ? `try ${call.attempt_number}` : null, call.output_try > 0 ? "after an unusable answer" : null, call.revision > 0 ? "for the revised proposal" : null].filter(Boolean).join(", ");
    return { "data-key": call.id, class: gone ? "lost" : null, cells: [
      [h("span", null, callName(call)), many ? h("span.under", null, capital(many)) : null],
      [h("span", { title: call.model }, modelName(call.served_model ?? call.model)), h("span.under", null, call.mode === "replay" ? "saved answer" : `live, by ${call.served_provider ?? call.provider}`)],
      [h("span", null, call.process_id), workers.length > 1 ? h("span.under", null, `${["first", "second", "third"][workers.indexOf(call.process_id)] ?? "later"} worker`) : null],
      [status, call.error ? h("span.under.problem", null, call.error) : null],
      call.finished_at === null ? h("span.quiet", null, gone ? "Unknown" : "Not yet") : duration(call.finished_at - call.started_at),
      call.input_tokens === null ? h("span.quiet", null, "Unknown") : `${number(call.input_tokens)} in, ${number(call.output_tokens ?? 0)} out`,
      call.cost_nusd === null ? h("span.unknown", null, "Unknown") : dollars(call.cost_nusd),
    ] };
  });
  return section("calls", "Every call to a model", { wide: true, note: "Tokens are the pieces of text that a model reads and writes. A lost call may have cost money, so its cost is unknown and not zero." },
    rows.length ? table("Calls to models", [["What for", "name"], ["Model"], ["Worker process", "sum"], ["Result"], ["Took", "sum"], ["Tokens", "sum"], ["Cost", "sum"]], rows)
      : empty("No model was asked.", detail.facts?.clear_match ? "Code alone saw that the records agree." : null));
}

function decisionsSection(detail, names) {
  const verbs = { approve: "Approved", reject: "Rejected", replace: "Replaced by another correction" };
  const rows = detail.reviews.map((review) => {
    const decision = review.decision;
    const proposed = candidateOf(detail.facts, review.proposed_candidate_id);
    return h("li.review", { "data-key": review.id },
      h("p", null, "Put before a person ", moment(review.created_at), `, because ${cause(review.cause)}.`),
      proposed ? h("p.quiet", null, `Proposal: ${describe(proposed, names)}.`) : null,
      decision ? [
        h("p", null, h("strong", null, `${verbs[decision.kind] ?? capital(decision.kind)} by ${actor(decision.decided_by)}`), " ", moment(decision.decided_at)),
        decision.kind === "replace" ? h("p", null, `Chosen: ${describe(candidateOf(detail.facts, decision.candidate_id), names)}.`) : null,
        h("p.quiet", null, decision.status === "done" ? "The decision was carried out." : decision.status === "void" ? `The decision was not carried out: ${cause(decision.void_reason ?? "workflow_error")}.` : "The decision is being carried out."),
      ] : h("p", null, mark("wait", "person", "No decision yet")));
  });
  const alone = detail.case.closed_without_person ? "The case was closed without a person, which the rules allow when no money moves. You can use it for a spot check." : "No person had to decide.";
  return section("decisions", "Decisions by people", {}, rows.length ? h("ol.plain", null, rows) : h("p", null, UNFINISHED.has(detail.case.state) ? "None so far." : alone));
}

function ledgerSection(detail, names) {
  const { ledger, case: row } = detail;
  const none = row.state === "already_posted" ? "This run made no entry, because the ledger already had one for this case."
    : UNFINISHED.has(row.state) ? "None yet." : "None: no money was moved.";
  return section("ledger", "Ledger entry", {}, ledger ? [
    h("p.verdict", null, `${capital(action({ type: ledger.correction_type, amount_cents: ledger.amount_cents }))}.`),
    pairs(["Entry", `number ${ledger.id}, in book ${ledger.book_id}`], ["Written", moment(ledger.posted_at)],
      ["Decided by", actor(ledger.decided_by)],
      ledger.target_record_id ? ["Moved to", nameOf(names, ledger.target_record_id), " ", h("code", null, ledger.target_record_id)] : null,
      ledger.counterparty ? ["With", `the ${ledger.counterparty}`] : null,
      ledger.candidate_id !== ledger.proposed_candidate_id ? ["Note", "This is not what was proposed: the approver chose it."] : null),
  ] : h("p", null, none));
}

export function casePage({ data, summary, ui, can, busy }) {
  const back = (run) => h("p.back", { "data-key": "back" }, h("a", { href: run ? runLink(run) : "#/" }, icon("back"), "All cases of this run"));
  if (!data) return { head: [back(null), h("h1", { "data-key": "title" }, "Case")], view: loading(8) };
  const { run, case: row } = data;
  const living = summary?.worker.process_id ?? null;
  const names = namesOf(data.refund_case);
  const lost = lostCalls(data, living);
  const workers = workersOf(data);
  const costs = costCell(row);
  return {
    truth: true, model: run.model,
    head: [
      back(run.run_id),
      h("div.case-title", { "data-key": "title" }, h("h1", null, data.refund_case ? aboutCase(data.refund_case).headline : row.case_id), stateMark(row.state),
        can("cancel_case") && CANCELABLE.has(row.state) ? button("Cancel this case", { "data-action": "cancel-case", "data-run": row.run_id, "data-case": row.case_id, disabled: busy }, "small") : null),
      data.refund_case ? h("p.case-id", { "data-key": "id" }, h("code", null, row.case_id)) : null,
      row.state === "in_review" ? null : h("p.lead.story", { "data-key": "story" }, story(row)), // the box below says it
      row.error ? h("p.notice.bad", { "data-key": "error" }, icon("care"), h("span", null, `Problem: ${row.error}`)) : null,
      aboutSection(data, names),
      decisionBox(data, names, can, busy),
      questionBox(data, names, { can, busy, ui, worker: living }),
      h("dl.answers.case-answers", { "data-key": "answers", id: "s-status" },
        [["Was money moved?", moved(row), row.posted_cents === null ? null : "one entry in the ledger"],
          ["Amount at stake", row.amount_at_stake_cents === null ? "Not known yet" : money(row.amount_at_stake_cents), "the largest difference or correction"],
          ["What did it cost?", costs, row.attempts ? costNote(row.mode) : null],
          ["Work", duration(data.active_ms ?? 0), `${count(row.attempts, "call")} to models`],
        ].map(([name, value, under]) => h("div.answer", null, h("dt", null, name), h("dd", null, h("span.answer-main", null, value), under ? h("span.under", null, under) : null)))),
      lost.length || workers.length > 1 ? h("p.notice.crash-note", { "data-key": "crash" }, icon("break"),
        h("span", null, lost.length ? `A worker stopped in the middle of this case, and ${count(lost.length, "call")} got lost. ` : "More than one worker worked on this case. ",
          workers.length > 1 ? "Another worker went on from the last saved step. " : "No other worker has gone on yet. ",
          h("a", { href: "#s-timeline", "data-do": "jump", "data-value": "s-timeline" }, "See the timeline"))) : null,
    ],
    view: h("div.case-columns", { "data-key": "columns" },
      h("div.case-main", null, recordsSection(data, names), jevSection(data, names), proposalSection(data, names)),
      h("div.case-side", null,
        section("timeline", "Timeline", { note: ["Times count from the first step, ", moment(data.timeline[0]?.started_at ?? row.created_at), "."] }, timeline(data, living, ui.steps)),
        decisionsSection(data, names), ledgerSection(data, names), guardrailSection(data)),
      callsSection(data, living),
      h("details.support", { "data-key": "support" }, h("summary", null, "Details for support"),
        pairs(["Run", h("code", null, row.run_id)], ["Trace ID, the same in every recorded step", h("code", null, data.trace_id ?? "none")],
          ["System 2 model", h("code", null, run.model)], ["Started", exactly(row.created_at)], ["Last change", exactly(row.updated_at)]))),
  };
}
