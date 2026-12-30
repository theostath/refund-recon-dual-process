// What the box for questions about a case says. Nothing here touches the page.

const MOST = 500;

export const examples = () => [
  "Why did this case go to a person?",
  "Which records show the difference?",
  "What speaks for the proposal, and what against it?",
];

/** Whether the console takes a text of this length. Like the console, it counts characters. */
export const fits = (text) => {
  const { length } = [...text.trim()];
  return length > 0 && length <= MOST;
};

const PROBLEMS = {
  detector: "Names could not be hidden, so the question was not sent.",
  not_shown_to_models: "This run is from before names were hidden, so no model may see its cases.",
  input_limit: "The notes of this case are too many or too long for the models.",
  unknown_case: "The worker does not have the records of this case.",
  too_large: "This case has too much text for one question.",
  no_key: "The worker has no key for the model that answers.",
  budget: "The money set aside for questions, or for all models, is used up.",
  replay: "The worker uses saved answers, so it cannot answer new questions.",
  provider: "The service of the model did not answer. Try again in a few minutes.",
  no_reliable_answer: "The model twice gave an answer that did not match the records, so it is not shown. Try to ask in another way.",
  expired: "Nobody answered within 10 minutes. You can ask again.",
  internal: "Something went wrong while this was answered. You can ask again.",
};
export const problemText = (code) => PROBLEMS[code] ?? PROBLEMS.internal;

const KINDS = {
  not_in_records: "Not in the records",
  no_advice: "No advice: this is for a person to decide",
  off_topic: "Not about this case",
};
export const kindText = (kind) => KINDS[kind] ?? null;

function whyOff(asked, allowed) {
  if (asked.error) return `Your questions cannot be read at the moment. ${asked.error}`;
  if (asked.off_reason) return "This console replays saved answers, so it cannot answer new questions. Start it with live models to ask.";
  if (!allowed) return "Your role cannot ask questions.";
  if (asked.left_case === 0) return "You have asked as many questions about this case as you can.";
  if (asked.left_today === 0) return "You have asked as many questions as you can today. New ones are possible after midnight UTC.";
  return null;
}

/**
 * What the box says and whether it takes a question. `asked` is the console's answer, `{error}` if it
 * could not be read, or null before the first one. `worker` is the worker's process ID or null.
 */
export function boxState(asked, { allowed, worker, state }) {
  if (!asked) return { off: null, waiting: null, moving: null, left: null, ready: false };
  const open = (asked.questions ?? []).some((one) => one.state === "queued");
  const off = whyOff(asked, allowed);
  const { left_case: here, left_today: today } = asked;
  return {
    off,
    waiting: !open ? null : worker === null
      ? "No worker is running, so nobody can answer yet. A question ends after 10 minutes without an answer."
      : "Working on the answer. This usually takes a few seconds.",
    moving: ["queued", "investigating"].includes(state)
      ? "This case is still being worked on. An answer describes it as it is at that moment." : null,
    left: off ? null : today <= here ? `You can ask ${today} more today.` : `You can ask ${here} more about this case, and ${today} more today.`,
    ready: !off && !open,
  };
}

const PLACES = {
  status: ["s-status", "Status of the case"],
  decisions: ["s-decisions", "Decisions by people"],
  system1: ["s-jev", "Jev's first look"],
  system2: ["s-proposal", "System 2's proposal"],
  check: ["check", "The check"],
  safety_rules: ["s-guardrails", "Safety rules"],
  facts: ["s-records", "Sums from the records"],
};
export const placeOf = (source) => PLACES[source]?.[0] ?? `record-${source}`;
export const sourceName = (source) => PLACES[source]?.[1] ?? null;

/** Whether the case has changed since a question about it was answered. */
export const isOld = (question, updatedAt) => question.case_read_at !== null && updatedAt > question.case_read_at;
