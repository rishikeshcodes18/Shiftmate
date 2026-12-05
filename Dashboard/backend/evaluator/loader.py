"""D7: what the evaluator reads: the dataset, the answer key and one run folder.

This is the only module of the dashboard that opens ``answer_key.ndjson`` (golden
rule 2). An error raised about the key names the line or the question number and
never quotes what the key holds: errors end up in logs.
"""

import hashlib
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from backend.clock import SHIFT_END, SHIFT_START
from backend.dispatcher import EVENTS_FILE, QUESTIONS_FILE, read_items
from backend.evaluator.values import has_content

KEY_FILE = "answer_key.ndjson"

# expected_action in the key -> the answer status that takes that action
ACTION_STATUS = {
    "answer": "answered",
    "ask_clarification": "clarify",
    "report_not_found": "not_found",
    "escalate": "escalated",
}
STATUS_ACTION = {status: action for action, status in ACTION_STATUS.items()}

ANSWERS = "answers.ndjson"
SENT = "sent.ndjson"
SEND_ERRORS = "send_errors.ndjson"
PROBLEMS = "answer_problems.ndjson"
BUDGETS = "budget_violations.ndjson"
ESCALATIONS = "escalations.ndjson"
ESCALATION_REQUESTS = "escalation_requests.ndjson"
SETTINGS = "settings.json"
TARGET = "target.json"


class EvaluationError(Exception):
    """The run cannot be evaluated; the message says why."""


@dataclass(frozen=True)
class Question:
    number: int  # question_no: 1-based line number in employee_questions.ndjson
    author: str
    timestamp: str
    time: datetime
    text: str


@dataclass(frozen=True)
class KeyEntry:
    number: int
    type: str
    trap_tags: tuple[str, ...]
    expected_answer: str
    expected_action: str
    superseded_values: tuple[str, ...] | None  # None: the key does not say
    # Optional, for an entry that expects escalate: the values in conflict, which an
    # escalation must write in its competing values. As short as can be: see ``values``.
    conflict_values: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Dataset:
    questions: tuple[Question, ...]
    events: int  # lines in shift_events.ndjson
    key: dict[int, KeyEntry]
    hashes: dict[str, str]  # file name -> sha256


def load_dataset(data_dir: Path) -> Dataset:
    data_dir = Path(data_dir)
    try:
        questions = tuple(
            Question(item.line, item.author, item.timestamp, item.time, item.text)
            for item in read_items(data_dir / QUESTIONS_FILE, "question")
        )
        events = len(read_items(data_dir / EVENTS_FILE, "event"))
        hashes = {
            name: hashlib.sha256((data_dir / name).read_bytes()).hexdigest()
            for name in (EVENTS_FILE, QUESTIONS_FILE, KEY_FILE)
        }
    except FileNotFoundError as error:
        raise EvaluationError(f"the dataset file {error.filename} is missing") from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise EvaluationError(f"the dataset cannot be read: {type(error).__name__}") from None
    if not questions:
        raise EvaluationError("the dataset holds no questions")
    for question in questions:
        if not SHIFT_START <= question.time <= SHIFT_END:
            raise EvaluationError(f"question {question.number} is timed outside the shift")
    return Dataset(questions, events, load_key(data_dir / KEY_FILE, questions), hashes)


def load_key(path: Path, questions: Iterable[Question]) -> dict[int, KeyEntry]:
    """The key, one entry for each question and no other."""
    asked = {question.number: question for question in questions}
    key: dict[int, KeyEntry] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise EvaluationError(f"the answer key cannot be read: {type(error).__name__}") from None
    for line_no, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        where = f"answer key line {line_no}"
        try:
            data = json.loads(line)
            number = data["question_no"]
            kind, expected, action = data["type"], data["expected_answer"], data["expected_action"]
            tags = data.get("trap_tags") or []
            old = data.get("superseded_values")
            conflict = data.get("conflict_values")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise EvaluationError(f"{where} is not a usable entry") from None
        if type(number) is not int or number not in asked:
            raise EvaluationError(f"{where}: question_no does not match a question")
        if number in key:
            raise EvaluationError(f"{where}: question {number} has two entries")
        if not (isinstance(kind, str) and isinstance(expected, str) and expected):
            raise EvaluationError(f"{where}: type or expected_answer is not text")
        if action not in ACTION_STATUS:
            raise EvaluationError(
                f"{where}: expected_action must be one of {', '.join(ACTION_STATUS)}"
            )
        if not isinstance(tags, list) or not (old is None or isinstance(old, list)):
            raise EvaluationError(f"{where}: trap_tags and superseded_values must be lists")
        if action != "escalate":
            conflict = None  # means nothing there
        elif conflict is not None and not (
            isinstance(conflict, list) and conflict and all(map(_usable_value, conflict))
        ):
            raise EvaluationError(
                f"{where}: conflict_values must be a list of one or more texts or numbers"
            )
        for name in ("author", "timestamp"):  # a guard against a shifted line number
            if name in data and data[name] != getattr(asked[number], name):
                raise EvaluationError(f"{where}: its {name} is not that of question {number}")
        key[number] = KeyEntry(
            number,
            kind,
            tuple(map(str, tags)),
            expected,
            action,
            None if old is None else tuple(map(str, old)),
            None if conflict is None else tuple(map(str, conflict)),
        )
    if missing := sorted(set(asked) - set(key)):
        raise EvaluationError(f"the answer key has no entry for questions {missing}")
    return key


def _usable_value(value: object) -> bool:
    if type(value) is float:
        return math.isfinite(value)
    return type(value) is int or (isinstance(value, str) and has_content(value))


@dataclass(frozen=True)
class Run:
    """The files of one run folder, as far as they can be read."""

    run_id: str
    path: Path
    answers: dict[int, dict]  # question_no -> its answers.ndjson line
    sent: list[dict]  # in send order
    send_errors: list[dict]
    problems: list[dict]
    budgets: list[dict]
    escalations: list[dict]  # in the order written
    escalation_requests: list[dict]
    settings: dict | None
    target: dict | None
    unreadable: dict[str, int] = field(default_factory=dict)  # file -> lines skipped
    duplicates: tuple[int, ...] = ()  # questions with more than one answers line


def _lines(path: Path, unreadable: dict[str, int]) -> list[dict]:
    """The JSON objects of an ndjson file; none if there is no file."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError as error:
        raise EvaluationError(f"{path} cannot be read: {type(error).__name__}") from error
    found = []
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            data = json.loads(line.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError):
            unreadable[path.name] = unreadable.get(path.name, 0) + 1
        else:
            found.append(data)
    return found


def _object(path: Path, unreadable: dict[str, int]) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        unreadable[path.name] = 1
        return None
    return data


def load_run(run_dir: Path, dataset: Dataset) -> Run:
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise EvaluationError(f"there is no run folder {run_dir}")
    if not (run_dir / ANSWERS).exists() and not (run_dir / SENT).exists():
        raise EvaluationError(f"{run_dir} holds neither {ANSWERS} nor {SENT}: not a run")
    unreadable: dict[str, int] = {}
    asked = {question.number: question for question in dataset.questions}
    answers: dict[int, dict] = {}
    duplicates = []
    for line in _lines(run_dir / ANSWERS, unreadable):
        number = line.get("question_no")
        if type(number) is not int or number not in asked:
            raise EvaluationError(f"{ANSWERS} has a line for a question that is not in the dataset")
        if "status" not in line or line["status"] not in (None, *STATUS_ACTION):
            raise EvaluationError(f"{ANSWERS}: question {number} has no usable status")
        if line.get("answer") is not None and not isinstance(line["answer"], str):
            raise EvaluationError(f"{ANSWERS}: the answer of question {number} is not text")
        if line.get("sent_sim_time") not in (None, asked[number].timestamp):
            raise EvaluationError(
                f"{ANSWERS}: question {number} was sent at another time than the dataset's; "
                "this run was made with a different dataset"
            )
        if number in answers:
            duplicates.append(number)
        else:
            answers[number] = line
    return Run(
        run_dir.name,
        run_dir,
        answers,
        _lines(run_dir / SENT, unreadable),
        _lines(run_dir / SEND_ERRORS, unreadable),
        _lines(run_dir / PROBLEMS, unreadable),
        _lines(run_dir / BUDGETS, unreadable),
        _lines(run_dir / ESCALATIONS, unreadable),
        _lines(run_dir / ESCALATION_REQUESTS, unreadable),
        _object(run_dir / SETTINGS, unreadable),
        _object(run_dir / TARGET, unreadable),
        unreadable,
        tuple(duplicates),
    )
