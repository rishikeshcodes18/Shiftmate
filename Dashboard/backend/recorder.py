"""D4: the answer recorder.

Writes one line to ``runs/<run_id>/answers.ndjson`` for every question that ends,
in the order the answers, timeouts and errors arrive. The 60 s timeout itself is
the dispatcher's (``backend.dispatcher.QUESTION_TIMEOUT``). A run that is
abandoned (reset, shutdown, a broken dispatcher) has lines only for the questions
that had ended by then.

Run, architecture, ``question_no``, simulated time and ``round_trip_ms`` are the
dashboard's own. Nothing of the answer object is believed until it has passed
``AnswerObject``. An answer that fails is a wrong answer: its line has ``status``
and ``answer`` null and ``timeout`` false, as for a send error, and every other
field taken from the architecture is null too. Nothing is salvaged from it.

A ``question_no`` in the answer that differs from the one asked does not make the
answer invalid: the answer came back on that question's own request. It is
recorded under the dashboard's number and the difference is noted.

Files in the run folder, all written only when there is something to write, and
none held open between writes:

``answers.ndjson``              exactly the fields of ``ANSWER_FIELDS``
``contexts.ndjson``             ``context_text`` and ``recall_texts`` of each valid answer
``answer_problems.ndjson``      why an answer was invalid, or what was noted about a
                                valid one, with the answer object as returned
                                (timeouts and send errors are in ``send_errors.ndjson``)
``escalation_requests.ndjson``  the question and ``escalation`` object of each valid
                                escalated answer, for D6
``budget_violations.ndjson``    the budgets (D5) each valid answer broke, if any

A write that fails part way is cut off again, so a retry leaves no torn or double
line.

Tokens are counted by ``count_tokens`` (D5, ``backend.tokens``). Without it, or
for a text it fails on, the figure is null: never estimated, never taken from the
architecture. A text that cannot be counted breaks its budget (value null, with
the reason); without a counter, no token budget is flagged.

Counting off the event loop
---------------------------
An answer whose context and recall texts exceed ``OFF_LOOP_CHARS`` characters is
counted in a worker thread, so that it does not hold up sends. Lines are still
written in the order the answers arrived: whatever arrives while one is being
counted waits behind it. ``drain`` returns once every question that ended has been
recorded; the dispatcher awaits it before a run is said to be over, and after a
run is abandoned. Smaller answers, and any given outside an event loop, are
recorded at once.
"""

import asyncio
import json
import logging
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from backend.dispatcher import DispatchObserver, Phase, QuestionOutcome
from backend.tokens import budget_violations

log = logging.getLogger(__name__)

ANSWERS_FILE = "answers.ndjson"
CONTEXTS_FILE = "contexts.ndjson"
PROBLEMS_FILE = "answer_problems.ndjson"
ESCALATIONS_FILE = "escalation_requests.ndjson"
BUDGET_FILE = "budget_violations.ndjson"

ANSWER_FIELDS = (
    "run_id",
    "architecture",
    "question_no",
    "sent_sim_time",
    "received_real_at",
    "status",
    "answer",
    "escalated",
    "last_event_seq",
    "context_tokens",
    "recall_calls",
    "recall_tokens",
    "build_ms",
    "model_ms",
    "round_trip_ms",
    "timeout",
)

# Tokens in one text, by the answering model's tokenizer (D5). Called on the
# event loop, or in a worker thread for a large answer.
TokenCounter = Callable[[str], int]

# Characters of context and recall text in one answer above which it is counted
# off the event loop. Up to this, counting takes about 10 ms on this machine.
OFF_LOOP_CHARS = 50_000

Result = Literal["answer", "invalid", "timeout", "error"]


class Escalation(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")

    reason: str
    competing_values: list[Any]
    evidence: list[Any]


class AnswerObject(BaseModel):
    """The answer object of the architecture contract.

    No type is converted: a number sent as a string is invalid. Unknown fields,
    token counts among them, are ignored. ``question_no`` is not read here, and
    ``escalation`` only when the status is ``escalated``.
    """

    model_config = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)

    status: Literal["answered", "clarify", "not_found", "escalated"]
    answer: str | None  # null only when escalated
    escalation: Any = None
    context_text: str
    recall_texts: list[str]
    last_event_seq: int | None = Field(ge=0)  # null: no event stored yet
    build_ms: float = Field(ge=0)
    model_ms: float = Field(ge=0)

    @model_validator(mode="after")
    def _by_status(self) -> "AnswerObject":
        if self.status == "escalated":
            if self.escalation is None:
                raise ValueError("an escalated answer needs an escalation object")
            # It is passed on as it came, so it must be real JSON: no NaN or Infinity.
            try:
                json.dumps(self.escalation, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                raise ValueError("escalation: holds a value that is not valid JSON") from None
            try:
                Escalation.model_validate(self.escalation)
            except ValidationError as error:
                raise ValueError("; ".join(_problems(error, "escalation"))) from None
        elif self.answer is None:
            raise ValueError("answer may be null only when the status is escalated")
        return self


def _problems(error: ValidationError, inside: str = "") -> list[str]:
    """One short line per fault, without the values that were sent."""
    found = []
    for fault in error.errors():
        where = ".".join(str(part) for part in (inside, *fault["loc"]) if part != "")
        message = fault["msg"].removeprefix("Value error, ")
        found.append(f"{where}: {message}" if where else message)
    return found


def validate_answer(body: dict) -> tuple[AnswerObject | None, list[str]]:
    """The answer, or None and what is wrong with it. Never raises."""
    try:
        return AnswerObject.model_validate(body), []
    except ValidationError as error:
        return None, _problems(error)
    except Exception as error:  # such as a body nested too deeply
        return None, [f"the answer could not be checked: {type(error).__name__}"]


def _line(data: dict) -> str:
    # ASCII escapes, so that no text an architecture sends can fail to encode.
    return json.dumps(data, allow_nan=False) + "\n"


@dataclass(frozen=True)
class Recorded:
    """One question as recorded, for whoever shows it."""

    record: dict  # the answers.ndjson line
    result: Result
    error: str | None  # why there is no answer
    notes: tuple[str, ...]  # about a valid answer
    escalation: dict | None  # of a valid escalated answer
    saved: bool  # false while the line is still waiting to be written
    violations: tuple[dict, ...] = ()  # budgets broken: budget, value, limit[, reason]
    author: str = ""  # who asked
    question: str = ""  # what was asked
    # When the answer arrived, which can be well before it is recorded. Simulated
    # time (None without ``sim_now``) and ``time.perf_counter``. Not in the files.
    arrived_sim: datetime | None = None
    arrived_perf: float | None = None


@dataclass(frozen=True, eq=False)
class _Arrived:
    """One question that has ended, checked and waiting to be counted and written."""

    outcome: QuestionOutcome
    result: Result
    error: str | None
    answer: AnswerObject | None
    notes: tuple[str, ...]
    problems: tuple[str, ...]
    sim: datetime | None  # simulated time of arrival
    perf: float

    @property
    def characters(self) -> int:
        if self.answer is None:
            return 0
        return len(self.answer.context_text) + sum(map(len, self.answer.recall_texts))


@dataclass(frozen=True)
class _Counted:
    context: int | None = None
    recall: int | None = None
    notes: tuple[str, ...] = ()
    uncounted: dict | None = None  # budget -> why its text could not be counted


class _Files:
    """Appends to the files of one run folder, holding none open."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)
        self._torn: dict[str, int] = {}  # files still to be cut back, and to what size

    def write(self, name: str, text: str) -> None:
        """Append all of ``text`` or, as far as the file allows, none of it."""
        path = self.run_dir / name
        if name in self._torn:
            _cut_back(path, self._torn[name])  # raises: nothing goes after a torn line
            del self._torn[name]
        size = None
        try:
            # Unbuffered, so that nothing is left to be written after a failure.
            with path.open("ab", buffering=0) as file:
                size = os.fstat(file.fileno()).st_size
                left = memoryview(text.encode("utf-8"))
                while left:
                    left = left[file.write(left) :]
        except BaseException:
            if size is not None:
                try:
                    _cut_back(path, size)
                except OSError:
                    log.exception("could not cut %s back; will try before the next write", name)
                    self._torn[name] = size
            raise


class Recorder(DispatchObserver):
    """Records the answers of one run. Opens nothing until there is a line to write.

    An answers line that cannot be written is kept, and written ahead of the next
    one or when the run ends or fails, so the order of arrival holds; ``unsaved``
    counts those still waiting. ``on_recorded`` is called once for each question,
    and once more, with ``saved`` true, when a line that had to wait is written.

    ``sim_now`` reads the simulated time as each question ends. ``on_escalated``
    is called at that moment for a valid escalated answer, before it is counted,
    with the question's number, its author and that time.
    """

    def __init__(
        self,
        run_id: str,
        architecture: str,
        run_dir: Path,
        count_tokens: TokenCounter | None = None,
        on_recorded: Callable[[Recorded], None] | None = None,
        sim_now: Callable[[], datetime] | None = None,
        on_escalated: Callable[[int, str, datetime | None], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self.architecture = architecture
        self.run_dir = Path(run_dir)
        self.count_tokens = count_tokens
        self.on_recorded = on_recorded
        self.sim_now = sim_now
        self.on_escalated = on_escalated
        self._seen: set[int] = set()
        self._arrived: deque[_Arrived] = deque()  # not yet recorded, oldest first
        self._worker: asyncio.Task | None = None  # counting them off the loop
        self._waiting: list[str] = []
        self._unsaved_told: list[Recorded] = []  # reported while their lines waited
        self._files = _Files(self.run_dir)

    @property
    def unsaved(self) -> int:
        return len(self._waiting)

    def on_outcome(self, outcome: QuestionOutcome) -> None:
        question_no = outcome.send.question_no
        if question_no in self._seen:
            log.error("question %s ended twice; only the first is recorded", question_no)
            return
        self._seen.add(question_no)
        arrived = self._check(outcome)
        self._tell_escalated(arrived)
        if self._worker is None or self._worker.done():
            loop = _running_loop()
            if loop is None or not self._is_large(arrived):
                self._record_waiting()  # anything left behind goes first
                self._record(arrived, self._count(arrived))
                return
            self._arrived.append(arrived)
            self._worker = loop.create_task(self._work())
        else:
            self._arrived.append(arrived)  # behind the one being counted

    async def drain(self) -> None:
        """Until every question that has ended is recorded."""
        while (worker := self._worker) is not None and not worker.done():
            await asyncio.wait([worker])  # which never cancels it
        self._record_waiting()  # for a worker cancelled before it first ran

    def on_phase(self, phase: Phase) -> None:
        if phase in (Phase.ENDED, Phase.FAILED):
            self._record_waiting()
            self._flush()
            if self._waiting:
                log.error("%d answers of run %s were never written", self.unsaved, self.run_id)

    # -- internals -------------------------------------------------------

    def _tell_escalated(self, arrived: _Arrived) -> None:
        if self.on_escalated is None or arrived.answer is None:
            return
        if arrived.answer.status != "escalated":
            return
        send = arrived.outcome.send
        try:
            self.on_escalated(send.question_no, send.author, arrived.sim)
        except Exception:  # must not cost the answer its line
            log.exception("question %s: the escalation could not be announced", send.question_no)

    def _check(self, outcome: QuestionOutcome) -> _Arrived:
        sim, perf = self.sim_now() if self.sim_now else None, time.perf_counter()
        question_no = outcome.send.question_no
        result: Result = outcome.result
        error = outcome.error
        answer: AnswerObject | None = None
        notes: list[str] = []
        problems: list[str] = []
        if result == "answer":
            body = outcome.body or {}
            answer, problems = validate_answer(body)
            if answer is None:
                result, error = "invalid", "; ".join(problems)
                log.warning("question %s: invalid answer: %s", question_no, error)
            returned = body.get("question_no")
            if type(returned) is not int or returned != question_no:
                said = f"question_no {returned}" if type(returned) is int else "no usable question_no"
                notes.append(f"the answer carried {said}; recorded as {question_no}")
        return _Arrived(outcome, result, error, answer, tuple(notes), tuple(problems), sim, perf)

    def _is_large(self, arrived: _Arrived) -> bool:
        return self.count_tokens is not None and arrived.characters > OFF_LOOP_CHARS

    async def _work(self) -> None:
        """Record what has arrived, oldest first, counting large texts in a thread."""
        try:
            while self._arrived:
                head = self._arrived[0]
                if self._is_large(head):
                    counted = await asyncio.to_thread(self._count, head)
                else:
                    counted = self._count(head)
                if self._arrived and self._arrived[0] is head:
                    self._arrived.popleft()
                    self._record_safely(head, counted)
        except asyncio.CancelledError:
            # The loop is closing: finish here and now rather than lose a line.
            self._record_waiting()
            raise

    def _record_waiting(self) -> None:
        while self._arrived:
            head = self._arrived.popleft()
            self._record_safely(head, self._count(head))

    def _record_safely(self, arrived: _Arrived, counted: _Counted) -> None:
        try:
            self._record(arrived, counted)
        except Exception:  # must not cost the lines behind this one
            log.exception("question %s was not recorded", arrived.outcome.send.question_no)

    def _count(self, arrived: _Arrived) -> _Counted:
        """Called on the loop or in a worker thread: changes nothing."""
        answer = arrived.answer
        if answer is None or self.count_tokens is None:
            return _Counted()
        question_no = arrived.outcome.send.question_no
        found: dict[str, int | None] = {}
        notes, uncounted = [], {}
        for what, texts in (("context", [answer.context_text]), ("recall", answer.recall_texts)):
            try:
                found[what] = sum(self.count_tokens(text) for text in texts)
            except Exception as failure:
                log.exception("question %s: %s tokens could not be counted", question_no, what)
                kind = type(failure).__name__
                found[what] = None
                notes.append(f"{what} tokens could not be counted: {kind}")
                said = str(failure).strip().splitlines()
                uncounted[f"{what}_tokens"] = (
                    f"the {what} text could not be counted: {kind}"
                    + (f": {said[0][:200]}" if said else "")
                )
        return _Counted(found["context"], found["recall"], tuple(notes), uncounted)

    def _record(self, arrived: _Arrived, counted: _Counted) -> None:
        outcome, result, answer = arrived.outcome, arrived.result, arrived.answer
        question_no = outcome.send.question_no
        notes = (*arrived.notes, *counted.notes)
        record = {
            "run_id": self.run_id,
            "architecture": self.architecture,
            "question_no": question_no,
            "sent_sim_time": outcome.send.timestamp,
            "received_real_at": outcome.received_real_at,
            "status": answer.status if answer else None,
            "answer": answer.answer if answer else None,
            "escalated": answer is not None and answer.status == "escalated",
            "last_event_seq": answer.last_event_seq if answer else None,
            "context_tokens": counted.context,
            "recall_calls": len(answer.recall_texts) if answer else None,
            "recall_tokens": counted.recall,
            "build_ms": answer.build_ms if answer else None,
            "model_ms": answer.model_ms if answer else None,
            "round_trip_ms": round(outcome.round_trip_ms, 3),
            "timeout": outcome.result == "timeout",
        }
        self._waiting.append(_line(record))
        self._flush()
        saved = not self._waiting

        broken = budget_violations(
            counted.context,
            record["recall_calls"],
            counted.recall,
            record["build_ms"],
            counted.uncounted,
        )
        escalation = answer.escalation if record["escalated"] else None
        key = {"run_id": self.run_id, "question_no": question_no}
        if answer is not None:
            texts = {"context_text": answer.context_text, "recall_texts": answer.recall_texts}
            self._append(CONTEXTS_FILE, {**key, **texts})
        if escalation is not None:
            raised = {
                "author": outcome.send.author,
                "question": outcome.send.text,
                "sent_sim_time": outcome.send.timestamp,
                "received_real_at": outcome.received_real_at,
                "answer": answer.answer,
                "escalation": escalation,
            }
            self._append(ESCALATIONS_FILE, {**key, **raised})
        if broken:
            self._append(BUDGET_FILE, {**key, "violations": broken})
        if result == "invalid" or notes:
            found = {"result": result, "problems": list(arrived.problems), "notes": list(notes)}
            self._append(PROBLEMS_FILE, {**key, **found}, body=outcome.body)

        recorded = Recorded(
            record,
            result,
            arrived.error,
            notes,
            escalation,
            saved,
            tuple(broken),
            outcome.send.author,
            outcome.send.text,
            arrived.sim,
            arrived.perf,
        )
        if not saved:
            self._unsaved_told.append(recorded)
        self._report(recorded)

    def _flush(self) -> None:
        if not self._waiting:
            return
        try:
            self._files.write(ANSWERS_FILE, "".join(self._waiting))
        except OSError:
            log.exception("could not write %s; will try again", ANSWERS_FILE)
        else:
            self._waiting.clear()
            late, self._unsaved_told = self._unsaved_told, []
            for recorded in late:
                self._report(replace(recorded, saved=True))

    def _report(self, recorded: Recorded) -> None:
        if self.on_recorded is None:
            return
        try:
            self.on_recorded(recorded)
        except Exception:  # must not cost the side files of the answer in hand
            log.exception("question %s could not be reported", recorded.record["question_no"])

    def _append(self, name: str, data: dict, **raw: Any) -> None:
        """A line of a side file. A failure here never costs the answers line."""
        try:
            try:
                line = _line({**data, **raw})
            except (ValueError, RecursionError):  # a raw body that is not real JSON
                line = _line({**data, **{key: _as_text(value) for key, value in raw.items()}})
            self._files.write(name, line)
        except Exception:
            log.exception("could not write %s for question %s", name, data["question_no"])


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _cut_back(path: Path, size: int) -> None:
    """Drop whatever follows the first ``size`` bytes. Never lengthens the file."""
    try:
        if path.stat().st_size > size:
            os.truncate(path, size)
    except FileNotFoundError:
        pass  # nothing left to cut


def _as_text(value: Any) -> str:
    try:
        return json.dumps(value)  # keeps NaN and Infinity, inside a string
    except (ValueError, RecursionError):
        return "(could not be written)"
