// Plain words for codes, and amounts and times for people.

// Numbers and times

const euro = new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" });
const whole = new Intl.NumberFormat("en-GB");

export const money = (cents) => euro.format(cents / 100);
export const number = (value) => whole.format(value);
export const percent = (share) => `${Math.round(share * 100)}%`;
export const count = (value, one, more = `${one}s`) => `${number(value)} ${value === 1 ? one : more}`;
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

/** A cost, to a millionth of a dollar; whole cents from ten cents on. */
export function dollars(nusd) {
  const value = nusd / 1e9;
  return `$${value.toFixed(value === 0 || value >= 0.1 ? 2 : 6)}`;
}

/** The known cost, and the calls whose cost is not known. Never one without the other. */
export function cost(row) {
  const unknown = row.unknown_costs;
  if (!unknown) return dollars(row.cost_nusd);
  return `${dollars(row.cost_nusd)} and ${count(unknown, "call")} of unknown cost`;
}

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const exactClock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const dayYear = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

const dayOf = (date) => (date.getFullYear() === new Date().getFullYear() ? day : dayYear).format(date);

export function when(at) {
  const date = new Date(at);
  const today = date.toDateString() === new Date().toDateString();
  return `${today ? "today" : dayOf(date)}, ${clock.format(date)}`;
}

export const exactly = (at) => `${dayYear.format(new Date(at))}, ${exactClock.format(new Date(at))}`;
export const clockTime = (at) => exactClock.format(new Date(at));

/** A day of the records, such as 2026-05-10, which has no time zone. */
export function recordDay(text) {
  const [year, month, date] = text.split("-").map(Number);
  return dayYear.format(new Date(year, month - 1, date));
}

export function duration(ms) {
  if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const minutes = Math.round(ms / 60_000);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ${minutes % 60} min`;
  return count(Math.round(hours / 24), "day");
}

// Codes

/** The words for a code. A code without words is shown as it is, without its underscores. */
export const words = (table, code) => table[code] ?? String(code).replaceAll("_", " ");

export const STATES = {
  queued: { name: "In line", icon: "clock", tone: "work", end: "it waits for its turn" },
  investigating: { name: "Being looked at", icon: "work", tone: "work", end: "the models are looking at it" },
  in_review: { name: "Waits for a person", icon: "person", tone: "wait", end: "a person has to decide" },
  decision_queued: { name: "Decided, being carried out", icon: "work", tone: "work", end: "a person has decided" },
  posted: { name: "Corrected", icon: "done", tone: "good", end: "the correction is in the ledger" },
  already_posted: { name: "Corrected earlier", icon: "same", tone: "calm", end: "the ledger already had a correction for it" },
  closed_match: { name: "Records agree", icon: "same", tone: "calm", end: "the records agree, so there is nothing to correct" },
  closed_no_correction: { name: "No correction needed", icon: "dash", tone: "calm", end: "no money has to move" },
  closed_rejected: { name: "Proposal rejected", icon: "no", tone: "bad", end: "the proposal was rejected, so nothing is corrected" },
  cancelled: { name: "Cancelled", icon: "stop", tone: "off", end: "the case was cancelled" },
};
export const stateOf = (code) =>
  STATES[code] ?? { name: words({}, code), icon: "dash", tone: "calm", end: words({}, code) };
/** The state after a number of cases: "1 waits for a person", "2 wait for a person". */
export const tally = (code, many) =>
  code === "in_review" && many !== 1 ? "wait for a person" : stateOf(code).name.toLowerCase();
export const ORDER = Object.keys(STATES);
export const UNFINISHED = new Set(["queued", "investigating", "in_review", "decision_queued"]);
export const CANCELABLE = new Set(["queued", "investigating", "in_review"]);

const FINDINGS = {
  settlement_pending: "the airline still has time to pay",
  fee_retained_correctly: "the cancellation fee explains the difference",
  duplicate_refund: "the same refund was paid twice",
  refund_too_low: "the customer got too little back",
  refund_too_high: "the customer got too much back",
  airline_short_settlement: "the airline paid less than it confirmed",
  posted_to_wrong_booking: "a refund was entered on the wrong booking",
  chargeback_and_refund: "the customer got money back both from us and through the bank",
  insufficient_evidence: "the records and notes do not settle what went wrong",
};
const ACTIONS = {
  settlement_pending: () => "move no money yet",
  fee_retained_correctly: () => "move no money",
  duplicate_refund: (amount) => `claim ${amount} back from the customer`,
  refund_too_low: (amount) => `pay the customer ${amount} more`,
  refund_too_high: (amount) => `claim ${amount} back from the customer`,
  airline_short_settlement: (amount) => `claim ${amount} from the airline`,
  posted_to_wrong_booking: (amount) => `move ${amount} to the linked booking`,
  chargeback_and_refund: (amount) => `claim ${amount} back from the bank`,
  insufficient_evidence: () => "move no money",
};
/** What a correction does, and what went wrong. */
export const action = (candidate) =>
  (ACTIONS[candidate.type] ?? (() => words({}, candidate.type)))(money(candidate.amount_cents));
export const finding = (candidate) => words(FINDINGS, candidate.type);

const REASONS = {
  low_confidence: "Jev was not sure enough",
  order_sensitive: "Jev chose differently when the options came in another order",
  notes_contradict: "a note seems to contradict the records",
  suspected_instruction: "a text in the case seems to give orders to the program",
  not_enough_evidence: "the evidence may not be enough",
  high_value: "a large amount is at stake",
  s1_unavailable: "Jev gave no answer",
};
export const reason = (code) => words(REASONS, code);

const CAUSES = {
  approval: "it needs an approval",
  input_limit: "its notes are too many or too long for a model",
  invalid_output: "System 2's answer could not be used",
  tool_violations: "System 2 asked for things that it may not have",
  time_limit: "the time for one case is used up",
  case_cost: "the money for one case is used up",
  check_failed: "the proposal did not pass its check",
  budget: "the budget is used up",
  system2_unavailable: "System 2 gave no answer",
  check_unavailable: "the proposal could not be checked",
  book_limit: "the ledger's limit would be passed",
  workflow_error: "something unexpected went wrong",
};
export const cause = (code) => words(CAUSES, code);

export const MOMENTS = {
  mid_model_call: "While a model is being asked",
  after_response_before_save: "After the model answered, before the answer is saved",
  after_save_before_checkpoint: "Right after the model's answer is saved",
  after_ledger_commit_before_checkpoint: "Right after the ledger entry is saved",
};
export const SYSTEMS = { system1: "Jev (System 1)", system2: "System 2", posting: "the ledger" };

export const CHECKS = {
  passed: "The proposal passed its check",
  failed: "The proposal did not pass its check",
  unavailable: "The proposal could not be checked",
};

export const CALL_STATES = {
  started: "No answer saved",
  completed: "Answered",
  failed: "Failed",
};

export function callName(call) {
  if (call.purpose === "system2") return `Question ${call.turn + 1} to System 2`;
  if (call.purpose === "system1") return "Jev's first look";
  if (call.purpose === "check") return "Jev's check of the proposal";
  if (call.purpose === "screen") return "Jev's look for orders hidden in a text";
  return capital(words({}, call.purpose));
}

const STEPS = {
  begin: "Took the case up",
  hand_over: "Something went wrong, so a person gets the case",
  examine: "Compared the records",
  system1: "Asked Jev",
  ask: "Asked System 2",
  tool: "Looked up a record for System 2",
  screen: "Had Jev look at a text",
  check: "Had Jev check the proposal",
  close: "Closed the case",
  review: "Put the case before a person",
  post: "Carried out the decision",
  give_back: "Gave the case back to a person",
};
export function stepName(code) {
  if (STEPS[code]) return STEPS[code];
  if (code.startsWith("save_")) return "Saved the progress";
  if (code.startsWith("score_")) return "Recorded a score for the statistics";
  if (/sleep/i.test(code)) return "Waited before trying again";
  return capital(words({}, code));
}
/** Steps that only keep the books, and are shown when asked for. */
export const isBookkeeping = (code) => code === "begin" || /^(save_|score_)/.test(code);

const RULES = {
  control_characters: "Hidden characters in a text",
  max_notes: "Too many notes",
  max_note_chars: "Notes too long",
  tool_calls_per_turn: "Too many look-ups at once",
  tool_calls_per_case: "Too many look-ups for one case",
  tool_timeout: "A look-up took too long",
  tool_result_chars: "A record was too long",
  repeated_call: "The same look-up again",
  tool_turns: "No more look-ups allowed",
  violations: "Too many forbidden requests",
  suspected_instruction: "A record's text seems to give orders to the program",
  screen_failed: "A record's text could not be checked for hidden orders",
  output_retries: "Unusable answers from System 2",
  revisions: "No further revision allowed",
  case_active_seconds: "Time for one case used up",
  call_timeout_seconds: "A model took too long to answer",
  provider_failures: "A model's provider failed again and again",
  case_cost: "Money for one case used up",
  budget: "Budget used up",
};
const RESULTS = {
  removed: "taken out",
  stopped: "stopped there",
  withheld: "the text was kept from System 2",
  refused: "refused",
  told: "System 2 was told so",
  earlier_result: "it got the earlier result",
  paused: "paused for a while",
  cut: "cut short",
};
export const guardrail = (event) => ({ rule: words(RULES, event.rule), result: words(RESULTS, event.action) });

const DIARY = {
  "user.create": "Made an account",
  "user.disable": "Disabled an account",
  "user.role": "Changed an account's role",
  "session.sign_in": "Signed in",
  "session.sign_out": "Signed out",
  "session.refused": "Refused a sign-in",
  "client.create": "Made a client",
  "token.issue": "Gave a client a token",
  "token.revoke": "Took a token back",
  "run.start": "Started a run",
  "book.open": "Opened a ledger book",
  "decision.void": "Could not carry out a decision",
  "crash_point.arm": "Set a test crash",
  "worker.kill": "Killed the worker",
  "worker.restart": "Started a worker",
};
export function diary(code) {
  if (code.startsWith("case.")) return `Case: ${stateOf(code.slice(5)).name.toLowerCase()}`;
  return DIARY[code] ?? capital(words({}, code.replace(".", ": ")));
}

const ACTORS = { "cli:local": "the command line", "system:worker": "the worker" };
export const actor = (who) => {
  if (who === null) return "nobody";
  if (who.name !== null) return who.name;
  return ACTORS[who.id] ?? (who.id.startsWith("system:") ? "the program" : who.id);
};

export const ROLES = {
  viewer: "Viewer",
  operator: "Operator",
  approver: "Approver",
  senior_approver: "Senior approver",
  admin: "Administrator",
};
export const KINDS = { full: "Run", evaluation: "Evaluation run", outside: "Run asked for by another program" };
export const modelName = (id) => id.split("/").at(-1);

export const DIFFERENCES = {
  refund_minus_payment: ["Refunded, compared with what the customer paid"],
  refund_minus_due_after_fee: ["Refunded, compared with the payment less the fee"],
  charged_back: ["Taken back through the bank"],
  settled_minus_expected: ["Received from the airline, compared with what it confirmed"],
  refund_minus_expected_settlement: ["Refunded, compared with what the airline confirmed"],
};
