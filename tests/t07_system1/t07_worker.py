"""Prints the body of one System 1 request. Run in separate processes to compare the bytes."""

import sys

from t07_fake import FakeModels, make_call
from t07_support import refunded_while_pending

from recon.facts import compute_facts
from recon.system1 import assess


def request_body() -> str:
    """The body for a fixed case with several candidates and a Greek note."""
    models = FakeModels()
    case = refunded_while_pending(2, "Δεύτερη επιστροφή είναι λάθος.", "Second note.")
    assess(models, make_call(), case=case, facts=compute_facts(case))
    return models.only_request.body


if __name__ == "__main__":
    sys.stdout.buffer.write(request_body().encode())
