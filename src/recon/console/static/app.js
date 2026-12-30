// The page: who is signed in, which page is open, what the API said last, and every action.

import { api, ApiError, paths } from "./api.js";
import { startChoice } from "./choice.js";
import { h, icon, show } from "./dom.js";
import { action, count, ROLES, stateOf } from "./words.js";
import { button } from "./parts.js";
import { resultsPage, runsPage, waitingPage } from "./results.js";
import { casePage } from "./case.js";
import { AUDIT_FIRST, AUDIT_MORE, auditPage, controlsPage, startPage } from "./controls.js";

const POLL_MS = 2000;
const POLL_HIDDEN_MS = 15_000;
const ACTIVE_MS = 60_000;

const $ = (id) => document.getElementById(id);
const PAGES = { results: resultsPage, run: resultsPage, waiting: waitingPage, runs: runsPage, case: casePage, start: startPage, controls: controlsPage, audit: auditPage };

const freshUi = () => ({
  filter: "all", search: "", steps: false, question: "",
  start: { which: null, cases: [], find: "", model: null, effort: null },
  crash: { case_id: "", name: "", system: "" },
});

const state = { me: null, options: null, summary: null, data: null, missing: null, route: null, busy: false, ui: freshUi(), polled: false };
let turn = 0; // an answer that belongs to an earlier turn is not shown
let timer = null;
let lastActive = 0;
let doneAt = 0;

const can = (name) => state.me?.can.includes(name) ?? false;

// Routes

function readRoute() {
  const [name, ...rest] = location.hash.replace(/^#\/?/, "").split("/").map((one) => {
    try { return decodeURIComponent(one); } catch { return one; }
  });
  if (name === "run" && rest[0]) return { name, run: rest[0] };
  if (name === "case" && rest[1]) return { name, run: rest[0], id: rest[1] };
  if (["waiting", "runs", "start", "controls", "audit"].includes(name)) return { name };
  return { name: "results" };
}

const routeKey = (route) => [route.name, route.run, route.id].filter(Boolean).join("/");

/** What a page shows besides the summary. */
async function read(route, person) {
  const get = (path) => api(path, { person });
  switch (route.name) {
    case "results":
    case "run": {
      const found = await get(route.run ? paths.casesOf(route.run) : paths.cases);
      const here = found.run?.states.in_review ?? 0;
      const others = state.summary && state.summary.waiting > here && route.name === "results"
        ? (await get(paths.waiting)).cases.filter((row) => row.run_id !== found.run?.run_id) : [];
      return { ...found, others };
    }
    case "waiting": return get(paths.waiting);
    case "runs": return get(paths.runs);
    case "case": {
      // What goes wrong with the questions is told in their box, and the case is shown all the same.
      const asked = get(paths.questions(route.run, route.id)).catch((error) => ({ error: error.message, code: error.code }));
      const found = { ...(await get(paths.oneCase(route.run, route.id))), asked: await asked };
      if (found.asked.code === "signed_out") throw new ApiError("signed_out", found.asked.error);
      return found;
    }
    case "audit": {
      if (!can("read_audit")) return null;
      const { entries } = await get(paths.audit(AUDIT_FIRST));
      return { entries, more: entries.length === AUDIT_FIRST };
    }
    default: return null;
  }
}

// Messages

function tellError(error, fromPoll = false) {
  const place = $("error");
  place.dataset.error = error.code ?? "internal";
  const text = error.code ? error.message : "This page ran into a problem of its own. Reload it to go on.";
  if (!error.code) console.error(error);
  show(place, icon("care"), h("span", null, text), button("Close", { "data-do": "close-error" }, "small"));
  place.hidden = false;
  state.polled = fromPoll;
}

function clearError() {
  const place = $("error");
  place.hidden = true;
  place.removeAttribute("data-error");
  place.replaceChildren();
}

function tellDone(text) {
  show($("done"), icon("done"), h("span", null, text), button("Close", { "data-do": "close-done" }, "small"));
  $("done").hidden = false;
  doneAt = Date.now();
}

function clearDone() {
  $("done").hidden = true;
  $("done").replaceChildren();
}

// Drawing

const NAV = [
  ["#/", "Results", ["results", "run", "case"]], ["#/waiting", "Waiting", ["waiting"]], ["#/runs", "All runs", ["runs"]],
  ["#/start", "Start a run", ["start"], "start_run"], ["#/controls", "Worker and ledger", ["controls"]], ["#/audit", "Audit log", ["audit"], "read_audit"],
];

function draw() {
  const inside = state.me !== null;
  $("welcome").hidden = inside;
  $("bar").hidden = !inside;
  $("main").hidden = !inside;
  if (!inside) {
    document.title = "Sign in - Refund check";
    return;
  }
  const { route, summary, me } = state;
  show($("nav"), NAV.filter(([, , , needs]) => !needs || can(needs)).map(([href, title, names]) =>
    h("a", { href, "data-key": href, "aria-current": names.includes(route.name) ? "page" : null }, title,
      href === "#/waiting" && summary?.waiting ? h("span.badge", null, summary.waiting, h("span.unseen", null, " cases")) : null)));
  show($("who"), h("span", null, me.user.name, h("span.under", null, ROLES[me.role] ?? me.role)), button("Sign out", { "data-action": "sign-out" }, "small"));

  const mode = summary?.mode ?? state.options?.mode;
  if (mode) {
    $("mode").dataset.mode = mode;
    show($("mode"), h("strong", null, mode === "replay" ? "Replay mode" : "Live mode"),
      mode === "replay" ? " Saved answers are used, and nothing is paid." : " Real models are asked and paid.");
  }

  const page = state.missing
    ? { head: h("h1", { "data-key": "title" }, "Not found"), view: h("div.empty", { "data-key": "missing" }, h("p.empty-title", null, state.missing), h("p", null, h("a", { href: "#/" }, "Back to the results"))) }
    : PAGES[route.name]({ ...state, can });
  const key = routeKey(route);
  show($("head"), h("div.page-head", { "data-key": key }, page.head));
  show($("view"), h("div.page-view", { "data-key": key }, page.view));
  $("truth-note").hidden = !page.truth;
  const usual = state.options?.models.find((one) => one.default)?.id;
  $("model-note").hidden = !page.model || !usual || page.model === usual;
  document.title = `${$("head").querySelector("h1")?.textContent ?? "Results"} - Refund check`;
}

// Reading and polling

function signedOut(error = null) {
  turn += 1;
  clearTimeout(timer);
  const before = state.me;
  state.me = null;
  if ($("ask").open) $("ask").close();
  clearDone();
  if (before && error) tellError(error);
  draw();
  $("username").focus();
}

function failed(error, fromPoll = false) {
  if (error.code === "signed_out") signedOut(error);
  else tellError(error, fromPoll);
}

async function refresh({ person = false, poll = false } = {}) {
  const mine = ++turn;
  const { route } = state;
  clearTimeout(timer);
  try {
    const summary = await api(paths.summary, { person });
    if (mine !== turn) return;
    state.summary = summary;
    const keep = poll && route.name === "audit";
    const data = keep ? state.data : await read(route, person);
    if (mine !== turn) return;
    state.data = data;
    state.missing = null;
    if (state.polled) {
      clearError();
      state.polled = false;
    }
  } catch (error) {
    if (mine !== turn) return;
    if (error.code === "not_found") state.missing = error.message;
    else failed(error, true);
    if (!state.me) return;
  }
  draw();
  plan();
}

function plan() {
  clearTimeout(timer);
  if (state.me) timer = setTimeout(() => refresh({ poll: true }), document.hidden ? POLL_HIDDEN_MS : POLL_MS);
}

function open({ person }) {
  const route = readRoute();
  const same = state.route && routeKey(state.route) === routeKey(route);
  state.route = route;
  if (!same) {
    state.data = null;
    state.missing = null;
    state.ui.filter = "all";
    state.ui.search = "";
    state.ui.steps = false;
    state.ui.question = "";
  }
  if (!state.me) return;
  draw();
  refresh({ person });
}

async function enter(me) {
  state.me = me;
  state.data = null;
  state.ui = freshUi();
  $("head").replaceChildren();
  $("view").replaceChildren();
  open({ person: false });
  try {
    state.options = await api(paths.options);
    draw();
  } catch (error) {
    failed(error);
  }
}

// Actions

/** Ask once more before something that cannot be taken back. */
function sure(title, text, yes) {
  const dialog = $("ask");
  $("ask-title").textContent = title;
  $("ask-text").textContent = text;
  $("ask-yes").textContent = yes;
  dialog.returnValue = "";
  dialog.showModal();
  $("ask-no").focus();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "yes"), { once: true });
  });
}

/** Send a change, say what came of it, and read everything again. */
async function change(path, body, done) {
  if (state.busy) return null;
  state.busy = true;
  clearError();
  clearDone();
  draw();
  let answer = null;
  try {
    answer = await api(path, { body });
    lastActive = Date.now();
    const text = done(answer);
    if (text) tellDone(text);
  } catch (error) {
    failed(error);
  }
  state.busy = false;
  if (state.me) await refresh({ person: true });
  return answer;
}

const CHANGES = {
  "sign-out": async () => {
    try {
      await api(paths.signOut, { body: {} });
    } catch (error) {
      if (error.code !== "signed_out") return tellError(error);
    }
    clearError();
    state.summary = null;
    state.options = null;
    return signedOut();
  },
  "start-run": async () => {
    const { request } = startChoice(state.options, state.ui.start);
    const answer = await change(paths.runs, request, ({ queued, skipped }) => {
      const left = Object.entries(skipped);
      const shown = left.slice(0, 3).map(([id, code]) => `${id} (${stateOf(code).name.toLowerCase()})`).join(", ");
      const rest = left.length > 3 ? ` and ${left.length - 3} more` : "";
      return `${queued.length ? `The run has started with ${count(queued.length, "case")}.` : "No case was started."}${left.length ? ` Left out, because this book already has them: ${shown}${rest}.` : ""}`;
    });
    if (answer?.queued.length) location.hash = `#/run/${encodeURIComponent(answer.run_id)}`;
  },
  approve: (node) => change(paths.decision(node.dataset.item), { kind: "approve", candidate_id: null }, () => "Approved. The worker now carries it out."),
  reject: async (node) => {
    if (await sure("Reject this proposal?", "The case is then closed and nothing is corrected. This cannot be undone.", "Reject the proposal")) {
      await change(paths.decision(node.dataset.item), { kind: "reject", candidate_id: null }, () => "Rejected. Nothing will be corrected.");
    }
  },
  replace: (form) => {
    const id = new FormData(form).get("candidate");
    const chosen = state.data?.facts?.candidates.find((one) => one.id === id);
    return change(paths.decision(form.dataset.item), { kind: "replace", candidate_id: id }, () => `Your choice was taken: ${chosen ? action(chosen) : "another correction"}. The worker now carries it out.`);
  },
  "ask-question": async (form) => {
    const field = form.elements.question;
    const asked = routeKey(state.route);
    const answer = await change(paths.questions(form.dataset.run, form.dataset.case), { question: field.value }, () => null);
    if (!answer || routeKey(state.route) !== asked) return; // another case may be open by now
    field.value = ""; // only now: a refused question can be changed and sent again
    state.ui.question = "";
    draw();
  },
  "cancel-case": async (node) => {
    if (await sure("Cancel this case?", "The work on it stops for good in this run, and nothing is corrected.", "Cancel the case")) {
      await change(paths.cancel(node.dataset.run, node.dataset.case), {}, () => "The case is cancelled.");
    }
  },
  "open-book": async () => {
    if (await sure("Open a new ledger book?", "New runs then write to the new book, and every case can be corrected once more there. The old book stays as it is.", "Open a new book")) {
      await change(paths.books, {}, ({ book_id: id }) => `Book ${id} is open.`);
    }
  },
  "arm-crash-point": async () => {
    const { case_id: id, name, system } = state.ui.crash;
    const point = state.options.crash_points.find((one) => one.name === name);
    const answer = await change(paths.crashPoints, { name, case_id: id.trim(), system: point?.systems.length ? system : null }, () => "The test crash is set. The worker will die there once.");
    if (answer) {
      state.ui.crash = freshUi().crash;
      const form = document.querySelector('[data-form="crash"]');
      form?.reset();
      for (const field of form?.elements ?? []) if ("value" in field && field.type !== "submit") field.value = "";
      draw();
    }
  },
  "kill-worker": async () => {
    if (await sure("Kill the worker?", "It ends at once, in the middle of whatever it does. Nothing that is saved gets lost, but a call to a model may be paid twice. The cases wait until a worker is started.", "Kill the worker")) {
      await change(paths.kill, {}, ({ process_id: id }) => `The worker, process ${id}, has been killed.`);
    }
  },
  "restart-worker": () => change(paths.restart, {}, ({ process_id: id, started }) => started ? `A worker has started as process ${id}.` : `A worker was running already, as process ${id}.`),
};

const LOCAL = {
  filter: (node) => { state.ui.filter = node.dataset.value; if (node.dataset.value === "all" && !node.classList.contains("chip")) clearSearch(); draw(); },
  steps: () => { state.ui.steps = !state.ui.steps; draw(); },
  "close-error": clearError,
  "close-done": clearDone,
  example: (node) => {
    const field = $("question");
    field.value = node.dataset.value;
    state.ui.question = field.value;
    draw();
    field.focus();
  },
  skip: () => $("main").focus(),
  jump: (node) => $(node.dataset.value)?.scrollIntoView({ block: "start" }),
  "audit-less": () => { state.data = { entries: state.data.entries.slice(0, AUDIT_FIRST), more: true }; draw(); },
  "audit-more": async () => {
    try {
      const before = state.data.entries;
      const { entries } = await api(paths.audit(AUDIT_MORE, before.at(-1).id), { person: true });
      if (state.route.name !== "audit" || state.data.entries !== before) return;
      state.data = { entries: [...before, ...entries], more: entries.length === AUDIT_MORE };
      draw();
    } catch (error) {
      failed(error);
    }
  },
};

function clearSearch() {
  state.ui.search = "";
  const field = document.querySelector('input[name="search"]');
  if (field) field.value = "";
}

const TYPED = {
  search: (node) => { state.ui.search = node.value; },
  question: (node) => { state.ui.question = node.value; },
  start: (node) => {
    const form = state.ui.start;
    if (node.type === "checkbox") form.cases = node.checked ? [...form.cases, node.value] : form.cases.filter((id) => id !== node.value);
    else form[node.name] = node.value;
  },
  crash: (node) => { state.ui.crash[node.name] = node.value; },
};

document.addEventListener("click", (event) => {
  const node = event.target.closest("[data-action], [data-do]");
  if (!node || node.disabled) return;
  if (node.dataset.do) {
    if (node.tagName === "A") event.preventDefault();
    LOCAL[node.dataset.do]?.(node);
  } else if (node.type !== "submit") {
    CHANGES[node.dataset.action]?.(node);
  }
});

document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  if (form.id === "sign-in") {
    const { username, password } = Object.fromEntries(new FormData(form));
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      const me = await api(paths.signIn, { body: { username, password } });
      clearError();
      form.reset();
      await enter(me);
      $("main").focus();
    } catch (error) {
      tellError(error);
      form.elements.password.value = "";
      form.elements.password.focus();
    } finally {
      submit.disabled = false;
    }
  } else if (form.dataset.form === "start") CHANGES["start-run"]();
  else if (form.dataset.form === "crash") CHANGES["arm-crash-point"]();
  else if (form.dataset.form === "replace") CHANGES.replace(form);
  else if (form.dataset.form === "question") CHANGES["ask-question"](form);
});

document.addEventListener("input", (event) => {
  const kind = event.target.dataset?.change;
  if (!kind) return;
  TYPED[kind](event.target);
  draw();
});

// Enter sends a question, and Shift and Enter begin a new line.
document.addEventListener("keydown", (event) => {
  if (event.target.id !== "question" || event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  const send = event.target.form.querySelector("[type=submit]");
  if (!send.disabled) event.target.form.requestSubmit(send);
});

$("ask-yes").addEventListener("click", () => $("ask").close("yes"));
$("ask-no").addEventListener("click", () => $("ask").close("no"));
$("ask").addEventListener("keydown", (event) => {
  if (event.key !== "Tab") return;
  event.preventDefault();
  (document.activeElement === $("ask-no") ? $("ask-yes") : $("ask-no")).focus();
});

/** Reading a page without opening another one is activity too, and is told once a minute. */
function active() {
  if (!state.me || Date.now() - lastActive < ACTIVE_MS) return;
  lastActive = Date.now();
  api(paths.me, { person: true }).catch((error) => { if (error.code === "signed_out") signedOut(error); });
}
document.addEventListener("pointerdown", active);
document.addEventListener("keydown", active);

document.addEventListener("visibilitychange", () => { if (!document.hidden && state.me) refresh({ poll: true }); });
window.addEventListener("hashchange", () => {
  if (location.hash && !location.hash.startsWith("#/")) return;
  clearError();
  if (Date.now() - doneAt > 3000) clearDone(); // a message about the click that led here stays
  open({ person: true });
  window.scrollTo(0, 0);
  if (state.me) $("main").focus({ preventScroll: true });
});

state.route = readRoute();
try {
  await enter(await api(paths.me));
} catch (error) {
  if (error.code !== "signed_out") tellError(error);
  signedOut();
}
