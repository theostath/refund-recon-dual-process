"""The two code baselines as INTERFACE.md defines them, written apart from `recon.baselines`."""

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import pairwise
from math import log

from t04_support import NO_EVIDENCE, pick

from recon.domain import Facts, Note

ORDER = (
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


def rules(facts: Facts) -> str:
    """The first feasible type in the fixed order."""
    feasible = {c.type for c in facts.candidates}
    return pick(facts, next(kind for kind in ORDER if kind in feasible))


def features(notes: Sequence[Note]) -> Counter[tuple[str, ...]]:
    """Words, and pairs of neighbouring words inside one note."""
    found: Counter[tuple[str, ...]] = Counter()
    for note in notes:
        tokens = re.findall(r"[a-z]+", note.text.lower())
        found.update((token,) for token in tokens)
        found.update(pairwise(tokens))
    return found


class NaiveBayes:
    """Multinomial naive Bayes with add-one smoothing."""

    def __init__(self, examples: Iterable[tuple[Sequence[Note], str]]) -> None:
        self.cases: Counter[str] = Counter()
        self.counts: dict[str, Counter[tuple[str, ...]]] = {}
        for notes, kind in examples:
            self.cases[kind] += 1
            self.counts.setdefault(kind, Counter()).update(features(notes))
        self.vocabulary = {feature for counts in self.counts.values() for feature in counts}

    def score(self, notes: Sequence[Note], kind: str) -> float:
        """The logarithm of prior times likelihood."""
        counts = self.counts[kind]
        total = counts.total() + len(self.vocabulary)
        return log(self.cases[kind] / self.cases.total()) + sum(
            times * log((counts[feature] + 1) / total)
            for feature, times in features(notes).items()
            if feature in self.vocabulary
        )

    def choose(self, notes: Sequence[Note], facts: Facts) -> str:
        """The most probable type that is feasible and known."""
        known = sorted({c.type for c in facts.candidates} & set(self.cases))
        best = max(known, key=lambda kind: self.score(notes, kind), default=NO_EVIDENCE)
        return pick(facts, best)
