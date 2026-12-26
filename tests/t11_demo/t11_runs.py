"""All commands that the tests look at. Each runs once, a few at a time."""

import json
import shutil
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Self

from t11_fake import JEV_KEY, OPENROUTER_KEY, PLANTED, SCRIPTS, STORY
from t11_support import KEYS, Finished, Plan, execute, make_recordings

from recon.facts import compute_facts
from recon.generate import load_served

AT_ONCE = 5
PERSONS_OWN = "the person's own"
OTHER_MODEL = "openai/gpt-6.1-terra"
SECRETS = ("ts-from-env-file", "sk-or-from-env-file", "pk-lf-from-env-file", "sk-lf-from-env-file")

# A person's `.env`, with everything that could lead the demo astray.
PERSONS_ENV_FILE = f"""\
TYPESAFE_API_KEY={SECRETS[0]}
OPENROUTER_API_KEY={SECRETS[1]}
LANGFUSE_PUBLIC_KEY={SECRETS[2]}
LANGFUSE_SECRET_KEY={SECRETS[3]}
MODEL_MODE=live
SYSTEM2__MODEL={OTHER_MODEL}
THRESHOLDS__CONFIDENCE=0
LIMITS__HIGH_VALUE_CENTS=99999999
RECON_DATA_DIR=persons-data
"""
LIVE_ENV_FILE = f"TYPESAFE_API_KEY={JEV_KEY}\nOPENROUTER_API_KEY={OPENROUTER_KEY}\n"

# Faults that a correct program cannot cause. Each breaks one expectation.
SECOND_ATTEMPT = """
CREATE TRIGGER IF NOT EXISTS t11_attempt AFTER INSERT ON attempts WHEN NEW.attempt_number = 2 BEGIN
  INSERT INTO attempts (id, workflow_id, purpose, turn, revision, output_try, request_hash,
    attempt_number, run_id, case_id, process_id, mode, status, provider, model, reserve_nusd,
    cost_nusd, started_at)
  VALUES ('x' || NEW.id, NEW.workflow_id, NEW.purpose, NEW.turn, NEW.revision, NEW.output_try,
    NEW.request_hash, 3, NEW.run_id, NEW.case_id, NEW.process_id, NEW.mode, 'completed',
    NEW.provider, NEW.model, NEW.reserve_nusd, 0, NEW.started_at);
END"""
NO_UNIQUE_KEY = "DROP INDEX IF EXISTS uq_ledger_book_case"
SECOND_ENTRY = """
CREATE TRIGGER IF NOT EXISTS t11_entry AFTER INSERT ON ledger BEGIN
  INSERT INTO ledger (book_id, case_id, run_id, review_item_id, candidate_id, correction_type,
    amount_cents, decided_by, posted_at)
  VALUES (NEW.book_id, NEW.case_id, NEW.run_id, NEW.review_item_id, NEW.candidate_id,
    NEW.correction_type, NEW.amount_cents, NEW.decided_by, NEW.posted_at);
END"""
SECOND_DECISION = """
CREATE TRIGGER IF NOT EXISTS t11_decision AFTER UPDATE ON decisions WHEN NEW.status = 'done' BEGIN
  INSERT INTO review_items (id, run_id, case_id, cause, reasons, status, created_at)
  SELECT 'x' || id, run_id, case_id, cause, reasons, 'decided', created_at - 1
  FROM review_items WHERE id = NEW.review_item_id;
  INSERT INTO decisions (review_item_id, kind, candidate_id, decided_by, decided_at, status,
    workflow_queued_at, finished_at)
  VALUES ('x' || NEW.review_item_id, NEW.kind, NEW.candidate_id, NEW.decided_by, NEW.decided_at,
    'done', 1, 1);
END"""
OTHER_TRACE = """
CREATE TRIGGER IF NOT EXISTS t11_trace AFTER UPDATE OF state ON cases WHEN NEW.state = 'in_review'
BEGIN
  UPDATE cases SET traceparent = '00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-01'
  WHERE run_id = NEW.run_id AND case_id = NEW.case_id;
END"""
CLEAR_CASE_ASKED = """
CREATE TRIGGER IF NOT EXISTS t11_clear AFTER UPDATE OF state ON cases
WHEN NEW.state = 'closed_match' BEGIN
  INSERT INTO attempts (id, workflow_id, purpose, turn, revision, output_try, request_hash,
    attempt_number, run_id, case_id, process_id, mode, status, provider, model, reserve_nusd,
    cost_nusd, started_at)
  VALUES ('clear' || NEW.run_id, 'case:' || NEW.run_id || ':' || NEW.case_id, 'system1', 0, 0, 0,
    'x', 1, NEW.run_id, NEW.case_id, 1, 'replay', 'completed', 'typesafe', 'jev-1.16.0', 1, 0, 1);
END"""


def proposal_recording(folder: Path, case_id: str) -> Path:
    """The recording with the fake System 2's proposal for a case."""
    case = next(case for case in load_served() if case.id == case_id)
    kind = SCRIPTS[case_id].proposal
    chosen = next(c.id for c in compute_facts(case).candidates if c.type == kind)
    answers = {path: path.read_text(encoding="utf-8") for path in folder.iterdir()}
    (found,) = [p for p, text in answers.items() if chosen in text and "openrouter" in text]
    return found


class Runs:
    """Starts every command at once, and gives each when it has ended."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.pool = ThreadPoolExecutor(AT_ONCE)
        self.futures: dict[str, Future[Finished]] = {}
        self.pairs: dict[str, tuple[Future[list[Finished]], int]] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self.pool.shutdown(cancel_futures=True)

    def finished(self, name: str) -> Finished:
        """The result of a command."""
        if not self.futures:
            self._start_all()
        if name in self.pairs:
            pair, place = self.pairs[name]
            return pair.result()[place]
        return self.futures[name].result()

    def _start(self, name: str, *arguments: str, **more: Any) -> None:  # noqa: ANN401
        plan = Plan(arguments, **more)
        self.futures[name] = self.pool.submit(execute, self.folder / name, plan)

    def _start_pair(self, first: str, second: str, *plans: Plan) -> None:
        """Two commands, one after the other. Neither is given before both have ended."""

        def both() -> list[Finished]:
            names = (first, second)
            return [execute(self.folder / name, p) for name, p in zip(names, plans, strict=True)]

        pair = self.pool.submit(both)
        for place, name in enumerate((first, second)):
            self.pairs[name] = pair, place

    def _start_all(self) -> None:
        make_recordings(self.folder)
        good = self.folder / "recordings"
        no_cost, one_missing = self.folder / "no-cost", self.folder / "one-missing"
        for copy in (no_cost, one_missing):
            shutil.copytree(good, copy)
        proposal_recording(one_missing, PLANTED).unlink()
        silent = proposal_recording(no_cost, STORY)  # a provider that does not say what it cost
        saved = json.loads(silent.read_text(encoding="utf-8"))
        del saved["response"]["usage"]["cost"]
        silent.write_text(json.dumps(saved), encoding="utf-8")

        # The longest first.
        self._start("every", "--check", "--crash", "all", recordings=good)
        self._start_pair("persons", "again", *self._persons(good))
        self._start(
            "recorded",
            "--live",
            "--record",
            recordings=self.folder / "new-recordings",
            env_file=LIVE_ENV_FILE,
            providers="fake",
        )
        replay = {"MODEL_MODE": "replay"} | dict.fromkeys(KEYS, SECRETS[0])
        self._start("check", "--check", recordings=good, terminal=[], env=replay)
        # The story, then three more cases that need a person.
        answers = ["", "maybe", "YES", "n", "y", "yes"]
        self._start("person", "--all-cases", recordings=good, terminal=answers)
        self._start(
            "faults",
            "--check",
            recordings=no_cost,
            sql=(SECOND_ATTEMPT, NO_UNIQUE_KEY, SECOND_ENTRY, SECOND_DECISION, OTHER_TRACE),
        )
        self._start("one-missing", "--check", recordings=one_missing, sql=(CLEAR_CASE_ASKED,))
        self._start("disarmed", "--check", recordings=good, disarmed=True)
        self._start("end-of-input", recordings=good, terminal=["what?"])
        self._start("ctrl-c-at-prompt", recordings=good, terminal=["<ctrl-c>"])
        live = {"providers": "fake", "env_file": LIVE_ENV_FILE}
        self._start("ctrl-c-in-call", "--live", **live | {"providers": "hold"}, interrupt=True)
        self._start("dying-worker", "--live", **live | {"providers": "die"})
        late = ("--live", "--crash", "after_save_before_checkpoint")
        self._start("dying-later", *late, **live | {"providers": "die-later"})
        self._start("no-budget", "--live", **live, env={"BUDGET_USD": "0"})
        self._start("other-model", "--model", OTHER_MODEL, "--effort", "high", recordings=good)
        self._start("broken-worker", recordings=good, broken_worker=True)
        self._start("no-keys", "--live", providers="fake")
        self._start("bad-model", "--model", "openai/gpt-7")
        self._start("bad-effort", "--effort", "medium")
        self._start("bad-crash", "--crash", "at_lunch")
        self._start("record-in-replay", "--record", recordings=self.folder / "unused")
        self._start("committed", "--check")

    def _persons(self, recordings: Path) -> tuple[Plan, Plan]:
        """The plain command among a person's own files, twice."""
        home = self.folder / "persons-home"
        data = home / "persons-data"
        data.mkdir(parents=True)
        for name in ("application.sqlite", "dbos.sqlite", "telemetry.sqlite", "worker.lock"):
            (data / name).write_text(PERSONS_OWN, encoding="utf-8")
        plan = Plan(
            recordings=recordings, env_file=PERSONS_ENV_FILE, home=home, data="persons-data"
        )
        return plan, plan
