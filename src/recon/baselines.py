"""Two baselines without a model: rules on the facts, and a bag of words on the notes."""

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise
from math import log
from pathlib import Path

from recon.domain import CorrectionType, Facts, Note
from recon.facts import compute_facts
from recon.generate import DATA_DIR, load_cases, load_truth

# Specific explanations first, and an innocent one before a claim.
RULE_ORDER: tuple[CorrectionType, ...] = (
    "chargeback_and_refund",
    "posted_to_wrong_booking",
    "duplicate_refund",
    "settlement_pending",
    "fee_retained_correctly",
    "airline_short_settlement",
    "refund_too_high",
    "refund_too_low",
    "insufficient_evidence",
)

# A word, or two neighbouring words of one note.
_Feature = tuple[str, ...]


def rules_only(facts: Facts) -> str:
    """The candidate of the first feasible type in `RULE_ORDER`."""
    feasible = {c.type for c in facts.candidates}
    return _of_type(facts, next(kind for kind in RULE_ORDER if kind in feasible))


class BagOfWords:
    """Multinomial naive Bayes over words and pairs of words, with add-one smoothing."""

    def __init__(
        self, examples: Counter[CorrectionType], counts: Mapping[CorrectionType, Counter[_Feature]]
    ) -> None:
        """Take how many examples each type had, and how often each feature occurred in them."""
        self._examples = examples
        self._counts = counts
        self._vocabulary = {feature for found in counts.values() for feature in found}
        self._totals = {kind: found.total() for kind, found in counts.items()}

    def choose(self, notes: Sequence[Note], facts: Facts) -> str:
        """The candidate of the most probable type that is feasible and was seen in training."""
        features = _features(notes)
        known = sorted({c.type for c in facts.candidates} & self._examples.keys())
        if not known:
            return _of_type(facts, "insufficient_evidence")
        # `max` keeps the first of equals, which is the first name in the alphabet.
        return _of_type(facts, max(known, key=lambda kind: self._score(features, kind)))

    def _score(self, features: Counter[_Feature], kind: CorrectionType) -> float:
        """The logarithm of prior times likelihood."""
        counts = self._counts[kind]
        total = self._totals[kind] + len(self._vocabulary)
        prior = log(self._examples[kind] / self._examples.total())
        return prior + sum(
            times * log((counts[feature] + 1) / total)
            for feature, times in features.items()
            if feature in self._vocabulary
        )


def train_bag_of_words(
    examples: Iterable[tuple[Sequence[Note], CorrectionType]],
) -> BagOfWords:
    """Count the words of the notes for each true type."""
    seen: Counter[CorrectionType] = Counter()
    counts: dict[CorrectionType, Counter[_Feature]] = {}
    for notes, kind in examples:
        seen[kind] += 1
        counts.setdefault(kind, Counter()).update(_features(notes))
    return BagOfWords(seen, counts)


def baseline_scores(data_dir: Path = DATA_DIR) -> dict[str, int]:
    """How many of the 50 test cases each baseline gets right, after training on development."""
    truth = load_truth(data_dir)
    model = train_bag_of_words(
        (case.notes, truth[case.id].type) for case in load_cases("development", data_dir)
    )
    scores = {"rules_only": 0, "bag_of_words": 0}
    for case in load_cases("test", data_dir):
        facts = compute_facts(case)
        true = truth[case.id].candidate_id
        scores["rules_only"] += rules_only(facts) == true
        scores["bag_of_words"] += model.choose(case.notes, facts) == true
    return scores


def _features(notes: Sequence[Note]) -> Counter[_Feature]:
    """Every word, and every pair of neighbouring words inside one note."""
    found: Counter[_Feature] = Counter()
    for note in notes:
        words = re.findall(r"[a-z]+", note.text.lower())
        found.update((word,) for word in words)
        found.update(pairwise(words))
    return found


def _of_type(facts: Facts, kind: CorrectionType) -> str:
    """The candidate of a type with the largest amount, then the smallest ID."""
    candidates = [c for c in facts.candidates if c.type == kind]
    return min(candidates, key=lambda c: (-c.amount_cents, c.id)).id
