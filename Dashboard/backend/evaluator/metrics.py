"""D7: the figures of one run, from its files, the dataset, the key and the verdicts.

Nothing is estimated. A rate with nothing to divide by, and a statistic of no
values, is the string ``"n/a"``, never zero. An accuracy is also ``"n/a"`` while
any answer it covers is unjudged; the range it can still end up in is given.

Definitions
-----------
Accuracy: correct answers over all dataset questions of the group. An answer is
correct if the judge matches it and its status takes the key's
``expected_action``. A line with no status (timeout, send error, invalid answer)
is wrong without asking the judge, and so is an answer too long to judge. An
escalation that does not write every ``conflict_values`` entry of the key in its
competing values is no match, whatever the model said. A
question with no line at all is *missing*: it counts in the total, not as correct,
and the run is incomplete.

Shift stage: the question's own time as a share of the 21:00 to 09:00 shift, in
intervals that do not overlap: 0-10 % (both ends), then over 10 up to 25 %, over
25 up to 50 %, over 50 up to 75 %, over 75 up to 100 %.

Action accuracy: the action the answer's ``status`` takes equals the key's
``expected_action``, over all dataset questions. It needs no judge.

Escalation: precision = escalated and expected / escalated; recall = escalated and
expected / expected; unnecessary-escalation rate = escalated but not expected /
all questions that do not expect escalation.

Superseded-fact rate: judged answers with ``used_superseded`` / judged answers.

Percentiles: linear interpolation between the closest ranks. ``round_trip_ms``
covers every line, timeouts and errors included.

Lag: of the questions with a valid answer, those whose ``last_event_seq`` is lower
than the highest event ``seq`` that ``sent.ndjson`` lists before the question
(injected supervisor replies take a ``seq`` too). No stored event counts as 0.

Ahead of what was sent: answers whose ``last_event_seq`` is higher than every
event ``seq`` sent before the answer arrived, so it cannot be true. An event sent
after the question but before the answer may have been stored, and is allowed.
Without the times to tell, the highest ``seq`` of the whole run is the limit.
"""

import math
from collections.abc import Sequence
from datetime import datetime

from backend.clock import SHIFT_END, SHIFT_START
from backend.evaluator.judge import Judgment
from backend.evaluator.loader import ACTION_STATUS, STATUS_ACTION, Dataset, Question, Run
from backend.tokens import budget_violations

NA = "n/a"

STAGES = (10, 25, 50, 75, 100)  # upper ends, in percent of the shift
STAGE_LABELS = tuple(
    f"{low}-{high}%" for low, high in zip((0, *STAGES[:-1]), STAGES, strict=True)
)
BUDGETS = ("context_tokens", "recall_calls", "recall_tokens", "build_ms")


def rate(part: int, whole: int) -> float | str:
    return round(part / whole, 4) if whole else NA


def stage_of(question: Question) -> str:
    # In whole seconds, so that a boundary is exact.
    elapsed = int((question.time - SHIFT_START).total_seconds())
    shift = int((SHIFT_END - SHIFT_START).total_seconds())
    for upper, label in zip(STAGES, STAGE_LABELS, strict=True):
        if elapsed * 100 <= shift * upper:
            return label
    return STAGE_LABELS[-1]


def percentile(ordered: Sequence[float], share: float) -> float:
    position = (len(ordered) - 1) * share
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def spread(values: Sequence[float | None]) -> dict:
    known = sorted(value for value in values if _is_number(value))
    found = {"n": len(known), "without_a_figure": len(values) - len(known)}
    if not known:
        return {**found, "mean": NA, "p50": NA, "p95": NA}
    return {
        **found,
        "mean": round(sum(known) / len(known), 3),
        "p50": round(percentile(known, 0.50), 3),
        "p95": round(percentile(known, 0.95), 3),
    }


def _is_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def question_records(dataset: Dataset, run: Run, judgments: dict[int, Judgment]) -> list[dict]:
    """One record per dataset question, in file order."""
    invalid = {p.get("question_no") for p in run.problems if p.get("result") == "invalid"}
    records = []
    for question in dataset.questions:
        entry = dataset.key[question.number]
        line = run.answers.get(question.number)
        status = line.get("status") if line else None
        judgment = judgments.get(question.number)
        verdict = judgment.verdict if judgment else None
        too_long = judgment.too_long if judgment else None
        action = STATUS_ACTION.get(status)
        action_correct = action == entry.expected_action
        cause = None
        if line is None:
            outcome = "missing"
        elif status is None:
            outcome = "wrong"
            if line.get("timeout") is True:
                cause = "timeout"
            else:
                cause = "invalid answer" if question.number in invalid else "send error or invalid"
        elif too_long:
            outcome = "wrong"
        elif verdict is None:
            outcome = "unjudged"
        else:
            outcome = "correct" if verdict.match and action_correct else "wrong"
        records.append(
            {
                "question_no": question.number,
                "sim_time": question.timestamp,
                "stage": stage_of(question),
                "type": entry.type,
                "trap_tags": list(entry.trap_tags),
                "expected_action": entry.expected_action,
                "status": status,
                "action": action,
                "action_correct": action_correct,
                "outcome": outcome,
                "no_answer_because": cause,
                "judge_match": verdict.match if verdict else None,
                "used_superseded": verdict.used_superseded if verdict else None,
                "judge_reason": verdict.reason[:500] if verdict else None,
                "unjudged_because": (
                    (judgment.error if judgment else "not given to the judge")
                    if outcome == "unjudged"
                    else None
                ),
                "too_long_to_judge": too_long,
                "conflict_values_missing": list(judgment.values_missing) if judgment else [],
                "model_match": judgment.model_match if judgment else None,
                "from_cache": bool(judgment and judgment.cached),
            }
        )
    return records


def accuracy_of(records: Sequence[dict]) -> dict:
    counts = {
        name: sum(r["outcome"] == name for r in records)
        for name in ("correct", "wrong", "unjudged", "missing")
    }
    total = len(records)
    found = {"questions": total, **counts}
    if not total:
        return {**found, "accuracy": NA}
    if counts["unjudged"]:
        low = rate(counts["correct"], total)
        high = rate(counts["correct"] + counts["unjudged"], total)
        return {**found, "accuracy": NA, "accuracy_range": [low, high]}
    return {**found, "accuracy": rate(counts["correct"], total)}


def _accuracy(records: list[dict], dataset: Dataset) -> dict:
    types = sorted({entry.type for entry in dataset.key.values()})
    return {
        "overall": accuracy_of(records),
        "by_type": {t: accuracy_of([r for r in records if r["type"] == t]) for t in types},
        "by_stage": {
            label: accuracy_of([r for r in records if r["stage"] == label])
            for label in STAGE_LABELS
        },
    }


def _superseded(records: list[dict], dataset: Dataset) -> dict:
    judged = [r for r in records if r["used_superseded"] is not None]
    unjudged = sum(r["outcome"] == "unjudged" for r in records)
    used = [r["question_no"] for r in judged if r["used_superseded"]]
    without = sum(entry.superseded_values is None for entry in dataset.key.values())
    found = {
        "rate": NA if unjudged else rate(len(used), len(judged)),
        "used_superseded": len(used),
        "judged_answers": len(judged),
        "unjudged_answers": unjudged,
        "question_nos": used,
        "trustworthy": without == 0,
    }
    if without:
        found["note"] = (
            f"not trustworthy yet: {without} of {len(dataset.key)} answer key entries have no "
            "superseded_values, so the judge cannot tell when an old value was used"
        )
    return found


def _action(records: list[dict], dataset: Dataset) -> dict:
    right = sum(r["action_correct"] for r in records)
    table: dict[str, dict[str, int]] = {}
    for record in records:
        got = record["action"] or ("missing" if record["outcome"] == "missing" else "no answer")
        row = table.setdefault(record["expected_action"], {})
        row[got] = row.get(got, 0) + 1
    expected = [r for r in records if r["expected_action"] == "escalate"]
    escalated = [r for r in records if r["status"] == ACTION_STATUS["escalate"]]
    hits = sum(r["expected_action"] == "escalate" for r in escalated)
    others = len(records) - len(expected)
    escalation = {
        "expected": len(expected),
        "escalated": len(escalated),
        "escalated_as_expected": hits,
        "unnecessary": len(escalated) - hits,
        "precision": rate(hits, len(escalated)),
        "recall": rate(hits, len(expected)),
        "unnecessary_rate": rate(len(escalated) - hits, others),
        # Expected escalations whose key entry has no conflict_values
        "content_graded_by_model_alone": sorted(
            entry.number
            for entry in dataset.key.values()
            if entry.expected_action == "escalate" and entry.conflict_values is None
        ),
    }
    if not expected:
        escalation["note"] = (
            "recall is n/a: no question in the answer key expects escalation, so it cannot be "
            "measured"
        )
    return {
        "questions": len(records),
        "correct": right,
        "accuracy": rate(right, len(records)),
        "expected_against_taken": table,
        "escalation": escalation,
    }


def _time(value: object) -> datetime | None:
    """A wall-clock time with its offset, as the dispatcher writes them."""
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else None


def _ahead(run: Run, records: list[dict]) -> list[dict]:
    events = [
        (line["seq"], _time(line.get("real_sent_at")))
        for line in run.sent
        if line.get("kind") == "event" and type(line.get("seq")) is int
    ]
    found = []
    for record in records:
        if record["status"] is None:
            continue
        line = run.answers[record["question_no"]]
        held = line.get("last_event_seq")
        if type(held) is not int:
            continue
        received = _time(line.get("received_real_at"))
        highest = max(
            (seq for seq, sent in events if not (received and sent and sent > received)),
            default=0,
        )
        if held > highest:
            found.append(
                {
                    "question_no": record["question_no"],
                    "last_event_seq": held,
                    "highest_seq_sent": highest,
                }
            )
    return found


def _lag(run: Run, records: list[dict]) -> dict:
    last_before: dict[int, int] = {}
    highest = 0
    for line in run.sent:
        if line.get("kind") == "event" and type(line.get("seq")) is int:
            highest = max(highest, line["seq"])
        elif line.get("kind") == "question":
            last_before.setdefault(line.get("question_no"), highest)
    undelivered = {e.get("seq") for e in run.send_errors if e.get("kind") == "event"}
    compared, lagging, unknown = 0, [], []
    for record in records:
        if record["status"] is None:
            continue
        number = record["question_no"]
        if number not in last_before:
            unknown.append(number)
            continue
        compared += 1
        sent = last_before[number]
        held = run.answers[number].get("last_event_seq")
        held = held if type(held) is int else 0
        if held < sent:
            lagging.append(
                {
                    "question_no": number,
                    "last_seq_sent_before": sent,
                    "last_event_seq": run.answers[number].get("last_event_seq"),
                    "behind": sent - held,
                    "undelivered_among_them": sorted(
                        seq for seq in undelivered if type(seq) is int and held < seq <= sent
                    ),
                }
            )
    return {
        "answers_compared": compared,
        "lagging": len(lagging),
        "rate": rate(len(lagging), compared),
        "questions": lagging,
        "send_order_unknown": unknown,
        "ahead_of_what_was_sent": _ahead(run, records),
    }


def _budgets(run: Run) -> dict:
    """The recorder's file, plus anything the recorded figures show that it lacks."""
    found: dict[tuple[int, str], dict] = {}
    for line in run.budgets:
        listed = line.get("violations")
        for violation in listed if isinstance(listed, list) else []:
            if isinstance(violation, dict) and violation.get("budget") in BUDGETS:
                key = (line.get("question_no"), violation["budget"])
                found[key] = {"question_no": key[0], **violation}
    recomputed = 0
    for number, line in run.answers.items():
        figures = (line.get(name) for name in BUDGETS)
        for violation in budget_violations(*(f if _is_number(f) else None for f in figures)):
            if (number, violation["budget"]) not in found:
                recomputed += 1
                found[(number, violation["budget"])] = {"question_no": number, **violation}
    listed = sorted(found.values(), key=lambda v: (str(v["question_no"]), v["budget"]))
    answered = [line for line in run.answers.values() if line.get("status") is not None]
    return {
        "violations": len(listed),
        "questions_with_a_violation": len({v["question_no"] for v in listed}),
        "by_budget": {name: sum(v["budget"] == name for v in listed) for name in BUDGETS},
        "uncounted_texts": sum(v.get("value") is None for v in listed),
        "found_only_in_answers": recomputed,
        "answers_without_token_counts": {
            name: sum(line.get(name) is None for line in answered)
            for name in ("context_tokens", "recall_tokens")
        },
        "list": listed,
    }


def _escalation_cards(run: Run) -> dict:
    outcome: dict[int, dict] = {}
    released = set()
    for line in run.escalations:
        outcome[line.get("question_no")] = line  # the last line of a question wins
        if line.get("clock_released_by_operator") is True:
            released.add(line.get("question_no"))
    cards = []
    for number, line in sorted(outcome.items(), key=lambda item: str(item[0])):
        if line.get("delivered") is True:
            ended = "replied"
        elif line.get("unanswered") is True:
            ended = "unanswered"
        elif line.get("delivered") is False:
            ended = "reply not delivered"
        else:
            ended = "delivery unknown"
        cards.append(
            {
                "question_no": number,
                "outcome": ended,
                "seq": line.get("seq"),
                "waited_s": line.get("waited_s"),
                "waited_sim_s": line.get("waited_sim_s"),
                "ended": line.get("ended"),
                "clock_released_by_operator": number in released,
            }
        )
    asked = {line.get("question_no") for line in run.escalation_requests}
    return {
        "cards": cards,
        "replied": sum(c["outcome"] == "replied" for c in cards),
        "unanswered": sum(c["outcome"] == "unanswered" for c in cards),
        "without_an_outcome_line": sorted(asked - set(outcome), key=str),
        "clock_released_by_operator": sorted(released, key=str),
    }


def _completeness(dataset: Dataset, run: Run, records: list[dict]) -> dict:
    injected = {line.get("seq") for line in run.escalations if line.get("seq") is not None}
    events = [line for line in run.sent if line.get("kind") == "event"]
    from_dataset = sum(line.get("seq") not in injected for line in events)
    asked = {line.get("question_no") for line in run.sent if line.get("kind") == "question"}
    missing = [r["question_no"] for r in records if r["outcome"] == "missing"]
    unsent = [r["question_no"] for r in records if r["question_no"] not in asked]
    reasons = []
    if missing:
        reasons.append(f"no answers line for questions {missing}")
    if unsent:
        reasons.append(f"sent.ndjson does not list questions {unsent}")
    if from_dataset < dataset.events:
        reasons.append(f"only {from_dataset} of {dataset.events} dataset events were sent")
    for name, count in sorted(run.unreadable.items()):
        reasons.append(f"{count} unreadable lines in {name}")
    return {
        "complete": not reasons,
        "reasons": reasons,
        "missing_questions": missing,
        "dataset_events_sent": from_dataset,
        "dataset_events": dataset.events,
        "injected_events_sent": len(events) - from_dataset,
        "events_not_delivered": sorted(
            (e.get("seq") for e in run.send_errors if e.get("kind") == "event"), key=str
        ),
        "duplicate_answer_lines": list(run.duplicates),
    }


def compute(dataset: Dataset, run: Run, judgments: dict[int, Judgment]) -> dict:
    records = question_records(dataset, run, judgments)
    lines = list(run.answers.values())

    def figures(name: str) -> dict:
        return spread([line.get(name) for line in lines])

    return {
        "completeness": _completeness(dataset, run, records),
        "accuracy": _accuracy(records, dataset),
        "superseded": _superseded(records, dataset),
        "action": _action(records, dataset),
        "tokens": {n: figures(n) for n in ("context_tokens", "recall_tokens", "recall_calls")},
        "time": {
            "build_ms": {**figures("build_ms"), "source": "self-reported by the architecture"},
            "model_ms": {**figures("model_ms"), "source": "self-reported by the architecture"},
            "round_trip_ms": {**figures("round_trip_ms"), "source": "measured by the dashboard"},
        },
        "lag": _lag(run, records),
        "budgets": _budgets(run),
        "failures": {
            "timeouts": [r["question_no"] for r in records if r["no_answer_because"] == "timeout"],
            "invalid_or_send_error": [
                r["question_no"]
                for r in records
                if r["no_answer_because"] not in (None, "timeout")
            ],
        },
        "escalations": _escalation_cards(run),
        "questions": records,
    }
