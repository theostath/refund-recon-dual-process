// What a case is about, told from its records alone. It never says who is right, and touches no document.

import { capital, money, recordDay } from "./words.js";

const sum = (list) => list.reduce((total, one) => total + one.amount_cents, 0);
const listed = (parts) => (parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0]);
const amounts = (list, day) => listed(list.map((one) => `${money(one.amount_cents)} on ${recordDay(one[day])}`));
const inTotal = (list) => (list.length > 1 ? `, ${money(sum(list))} in total` : "");

function headline({ paid, refunded, taken, fee, owed, settlement }) {
  const { expected_cents: expected, settled_cents: settled } = settlement;
  const found = [];
  if (refunded === 0 && taken === 0) found.push(`nothing refunded of the ${money(paid)} that the customer paid`);
  else if (refunded !== paid) found.push(`refunded ${money(Math.abs(refunded - paid))} ${refunded > paid ? "more" : "less"} than the customer paid`);
  else if (taken > 0) found.push("refunded in full");
  if (taken > 0) found.push(`the customer took ${money(taken)} back through the bank`);
  if (settled === 0 && expected > 0) found.push(`the airline has not paid us ${money(expected)} yet`);
  else if (settled !== expected) found.push(`the airline paid ${money(Math.abs(expected - settled))} ${settled < expected ? "less" : "more"} than it confirmed`);
  if (!found.length && refunded !== expected) found.push(`refunded ${money(refunded)}, but the airline confirmed ${money(expected)}`);
  if (found.length) return capital(found.join(", and "));
  // The amounts match, but these leave a question open.
  if (fee > 0) return `Refunded in full, although a fee of ${money(fee)} may apply`;
  if (owed > 0) return `The amounts match, but ${money(owed)} is still owed on a linked booking`;
  return `The records agree: ${money(paid)} paid, and ${money(refunded)} refunded`;
}

function refundFact(refunds, paid, fee) {
  if (!refunds.length) return "We have refunded nothing ourselves so far.";
  const missing = paid - sum(refunds);
  const compared = missing === 0 ? "That is all that the customer paid."
    : missing < 0 ? `That is ${money(-missing)} more than the customer paid.`
      : `That is ${money(missing)} less than the customer paid${missing === fee ? ", exactly the fee" : ""}.`;
  return `We refunded ${amounts(refunds, "refunded_on")}${inTotal(refunds)}. ${compared}`;
}

function airlineFact({ expected_cents: expected, settled_cents: settled, due_on: due }, today) {
  if (expected === 0 && settled === 0) return `The airline confirmed ${money(0)}, so it owes us nothing.`;
  if (settled === expected) return `The airline paid us all of the ${money(expected)} that it had confirmed.`;
  if (settled > expected) return `The airline confirmed ${money(expected)} and paid ${money(settled)}. ${money(settled - expected)} is too much.`;
  const time = `It ${due < today ? "was due on" : "has until"} ${recordDay(due)}.`;
  if (settled === 0) return `The airline confirmed ${money(expected)} and has paid nothing yet. ${time}`;
  return `The airline confirmed ${money(expected)} and paid ${money(settled)}. ${money(expected - settled)} is missing. ${time}`;
}

function bankFact(chargebacks, refunds) {
  if (!chargebacks.length) return null;
  const [one] = chargebacks;
  const who = refunds.length ? "The customer also took" : "The customer took";
  return chargebacks.length === 1 ? `${who} ${money(one.amount_cents)} back through the bank on ${recordDay(one.opened_on)}.`
    : `${who} money back through the bank: ${amounts(chargebacks, "opened_on")}${inTotal(chargebacks)}.`;
}

/** Said only where nothing else explains the difference: a refund above the payment is told already. */
function confirmedFact(refunds, paid, expected) {
  const refunded = sum(refunds);
  if (!refunds.length || refunded > paid || refunded === expected) return "";
  return ` It confirmed ${money(Math.abs(expected - refunded))} ${expected < refunded ? "less" : "more"} than we refunded.`;
}

export function aboutCase(refundCase) {
  const { payment, booking, fare_rules: fare, refunds, chargebacks, settlement, linked_bookings: linked } = refundCase;
  const paid = payment.amount_cents;
  const fee = fare.cancellation_fee_cents;
  const owed = linked.reduce((total, one) => total + one.refund_outstanding_cents, 0);
  return {
    headline: headline({ paid, refunded: sum(refunds), taken: sum(chargebacks), fee, owed, settlement }),
    facts: [
      `The customer paid ${money(paid)} on ${recordDay(payment.paid_on)}. The booking was cancelled on ${recordDay(booking.cancelled_on)}.`,
      fee ? `If it was the customer who cancelled, we may keep a fee of ${money(fee)}.` : "The fare rules have no cancellation fee.",
      refundFact(refunds, paid, fee),
      bankFact(chargebacks, refunds),
      airlineFact(settlement, refundCase.as_of) + confirmedFact(refunds, paid, settlement.expected_cents),
      ...linked.map((one) => `Another booking is linked to this one. ${one.refund_outstanding_cents ? `A refund of ${money(one.refund_outstanding_cents)} is still owed` : "No refund is owed"} on it.`),
    ].filter(Boolean),
  };
}
