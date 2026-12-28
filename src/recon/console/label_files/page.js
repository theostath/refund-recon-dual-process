// Shows one sentence with its evidence, and sends the answer. All text goes in as text, never as HTML.

const token = location.hash.slice(1);
const by = (id) => document.getElementById(id);
const radios = [...document.querySelectorAll("input[name=label]")];
let place = null;
let busy = false;

const WORDS = {
  as_of: "Date of this look at the case",
  booking: "Booking", payment: "Payment", fare_rules: "Fare rules", refunds: "Refund",
  settlement: "Money from the airline", chargebacks: "Chargeback through the bank",
  linked_bookings: "Linked booking",
  cancelled_on: "Cancelled on", paid_on: "Paid on", refunded_on: "Refunded on",
  settled_on: "Received on", due_on: "Due on", opened_on: "Opened on",
  amount: "Amount", cancellation_fee: "Cancellation fee", expected: "Expected", settled: "Received",
  refund_outstanding: "Still owed to its customer", position: "Number", id: "ID",
  refund_minus_payment: "Refunded minus paid",
  refund_minus_due_after_fee: "Refunded minus what was due after the fee",
  charged_back: "Charged back",
  settled_minus_expected: "Received from the airline minus expected",
  refund_minus_expected_settlement: "Refunded minus expected from the airline",
  as_of_to_settlement_due: "From the date of this look until the airline's money is due",
  counterparty: "Other party", record_ids: "Records", target_record_id: "Goes to",
};

const named = (key) => {
  if (Object.hasOwn(WORDS, key)) return WORDS[key];
  const text = key.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

function make(tag, content = "", className = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...(Array.isArray(content) ? content : [content]));
  return node;
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const isEmpty = (value) => value === null || value === "" || (typeof value === "object" && Object.keys(value).length === 0);
const shown = (value) => (isEmpty(value) ? "none" : Array.isArray(value) ? value.join(", ") : String(value));

// A heading row, and then a row for each field. The raw name stays, as a sentence can use it.
function rows(title, record, raw = false) {
  const head = make("th", title);
  head.colSpan = 2;
  const line = make("tr", [head], "head");
  return [line, ...Object.entries(record).map(([key, value]) => {
    const name = make("th", raw ? [named(key), " ", make("code", key)] : named(key));
    name.scope = "row";
    return make("tr", [name, make("td", shown(value))]);
  })];
}

const table = (lines) => make("table", [make("tbody", lines)]);

function recordRows(records) {
  const lines = [];
  const single = Object.entries(records).filter(([, value]) => !isObject(value) && !Array.isArray(value));
  if (single.length) lines.push(...rows("Case", Object.fromEntries(single)));
  for (const [key, value] of Object.entries(records)) {
    if (isObject(value)) lines.push(...rows(named(key), value));
    else if (Array.isArray(value) && value.length === 0) lines.push(...rows(named(key), { records: null }));
    else if (Array.isArray(value)) value.forEach((one, n) => lines.push(...rows(`${named(key)} ${n + 1}`, isObject(one) ? one : { value: one })));
  }
  return table(lines);
}

function textCards(texts) {
  if (!texts.length) return [make("p", "None.", "hint")];
  return texts.map((one) => make("div", [make("p", one.text || "(empty)"), make("code", one.id)], "note"));
}

function candidateCards(candidates) {
  return candidates.map(({ type, meaning, ...rest }) => {
    const card = make("div", [make("p", [make("b", named(type)), " ", make("code", type)]), make("p", meaning)], "note");
    card.append(table(Object.entries(rest).map(([key, value]) => {
      const name = make("th", named(key));
      name.scope = "row";
      return make("tr", [name, make("td", shown(value))]);
    })));
    return card;
  });
}

function showEvidence(evidence) {
  const { untrusted_notes: notes, untrusted_reference_texts: texts, records, facts, candidates, ...others } = evidence;
  const parts = [];
  const section = (title, content) => parts.push(make("h2", title), ...content);
  if (notes) section("Notes in the case", textCards(notes));
  if (texts?.length) section("Texts of records that the assistant opened", textCards(texts));
  if (records) section("Records", [recordRows(records)]);
  if (facts) section("Worked out by the program", [table(Object.entries(facts).flatMap(([key, value]) => rows(named(key), value, true)))]);
  if (candidates) section("Possible corrections the assistant could choose from", candidateCards(candidates));
  // Nothing that the assistant's checker sees may be missing here.
  for (const [key, value] of Object.entries(others)) section(named(key), [make("pre", JSON.stringify(value, null, 2))]);
  by("evidence").replaceChildren(...parts);
}

function fail(message) {
  by("problem").textContent = message;
  by("problem").hidden = false;
}

async function ask(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { ...options, headers: { "X-Label-Token": token } });
  } catch {
    throw new Error("The program in the terminal does not answer. Is it still running?");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok && response.status !== 409) throw new Error(body.message ?? "Something went wrong.");
  return body;
}

async function load() {
  const found = await ask("/next");
  place = found.place;
  by("count").textContent = `${found.labelled} of ${found.size} answered`;
  by("progress").max = found.size;
  by("progress").value = found.labelled;
  by("work").hidden = place === null;
  by("end").hidden = place !== null;
  if (place === null) return;
  radios.forEach((radio) => { radio.checked = false; });
  by("save").disabled = true;
  by("sentence").textContent = found.text;
  showEvidence(found.evidence);
  scrollTo(0, 0);
  by("sentence").focus({ preventScroll: true });
}

async function save() {
  const chosen = radios.find((radio) => radio.checked);
  if (!chosen || busy || place === null) return;
  busy = true;
  by("save").disabled = true;
  by("problem").hidden = true;
  try {
    await ask("/label", { method: "POST", body: JSON.stringify({ place, label: chosen.value }) });
    await load();
  } catch (error) {
    fail(error.message);
    by("save").disabled = false;
  } finally {
    busy = false;
  }
}

radios.forEach((radio) => radio.addEventListener("change", () => { by("save").disabled = busy; }));
by("save").addEventListener("click", save);
document.addEventListener("keydown", (event) => {
  if (event.repeat || event.ctrlKey || event.altKey || event.metaKey || place === null || busy) return;
  const radio = radios[["1", "2", "3"].indexOf(event.key)];
  if (radio) {
    radio.checked = true;
    by("save").disabled = false;
    radio.focus({ preventScroll: true });
  } else if (event.key === "Enter" && event.target !== by("save")) {
    event.preventDefault();
    save();
  }
});

load().catch((error) => fail(error.message));
