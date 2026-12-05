"""D7: ``runs/<run_id>/report.json`` and ``report.md``, and the comparison of runs.

Both are written anew by each evaluation. The comparison goes to
``<runs folder>/comparison-<time>.json`` and ``.md``. Whether a run counts as
``scored`` or ``demo`` is not recorded yet (D9), and no report claims either.

Reports are derived from the answer key. They stay on disk: nothing here is sent
to an architecture or served by the API.
"""

import json
import os
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from backend.evaluator import audit
from backend.evaluator.judge import Judged
from backend.evaluator.loader import Dataset, Run
from backend.evaluator.metrics import NA, STAGE_LABELS, compute
from backend.registry import ArchitectureConfig

REPORT_JSON = "report.json"
REPORT_MD = "report.md"


def _identity(run: Run, architectures: Sequence[ArchitectureConfig]) -> dict:
    """Which architecture ran, and whether it was the mock."""
    names = sorted({str(line.get("architecture")) for line in run.answers.values()})
    target = run.target or {}
    name = target.get("architecture") or (names[0] if names else None)
    mock, source = target.get("mock"), "target.json"
    if not isinstance(mock, bool):
        entry = next((a for a in architectures if a.name == name), None)
        mock = entry.mock if entry else None
        source = "config.yaml as it is now" if entry else "not recorded"
    pause = (run.settings or {}).get("pause_on_escalation")
    return {
        "architecture": name or "unknown",
        "architectures_in_answers": names,
        "label": target.get("label"),
        "type": target.get("type"),
        "mock": mock if mock is not None else "unknown",
        "mock_source": source,
        "pause_on_escalation": pause if isinstance(pause, bool) else "not recorded",
    }


def _warnings(identity: dict, found: dict, judge: dict) -> list[str]:
    warnings = []
    if identity["mock"] is True:
        warnings.append("MOCK RUN: backend.mock_arch only echoes. These figures are not a result.")
    elif identity["mock"] == "unknown":
        warnings.append("It is not known whether this run was against the mock.")
    if len(identity["architectures_in_answers"]) > 1:
        warnings.append("answers.ndjson names more than one architecture.")
    completeness = found["completeness"]
    if not completeness["complete"]:
        warnings.append("INCOMPLETE RUN: " + "; ".join(completeness["reasons"]) + ".")
    if completeness["duplicate_answer_lines"]:
        warnings.append(
            "More than one answers line for questions "
            f"{completeness['duplicate_answer_lines']}; only the first counts."
        )
    if completeness["events_not_delivered"]:
        warnings.append(
            f"{len(completeness['events_not_delivered'])} events were not delivered to the "
            "architecture (send_errors.ndjson)."
        )
    if judge["unjudged"]:
        warnings.append(
            f"{len(judge['unjudged'])} answers are NOT JUDGED; they count neither as right nor "
            "as wrong, and the accuracies that cover them are n/a. Evaluate again with: "
            "python -m backend.evaluator <run_id>"
        )
    if too_long := [entry["question_no"] for entry in judge["too_long_to_judge"]]:
        warnings.append(
            f"{len(too_long)} answers were too long to judge and count as wrong "
            f"(questions {too_long})."
        )
    if ahead := [entry["question_no"] for entry in found["lag"]["ahead_of_what_was_sent"]]:
        warnings.append(
            f"{len(ahead)} answers report a last_event_seq ahead of what was sent "
            f"(questions {ahead}); their lag cannot be relied on."
        )
    if not found["superseded"]["trustworthy"]:
        warnings.append("Superseded-fact rate " + found["superseded"]["note"] + ".")
    if note := found["action"]["escalation"].get("note"):
        warnings.append("Escalation " + note + ".")
    if alone := found["action"]["escalation"]["content_graded_by_model_alone"]:
        warnings.append(
            f"Escalation content for questions {alone} is graded by the model alone, which can "
            "credit placeholders that only name a value: their answer key entries have no "
            "conflict_values."
        )
    if identity["pause_on_escalation"] is True:
        warnings.append("pause_on_escalation was on, which changes the score.")
    elif identity["pause_on_escalation"] == "not recorded":
        warnings.append("pause_on_escalation was not recorded for this run (no settings.json).")
    if released := found["escalations"]["clock_released_by_operator"]:
        warnings.append(
            f"The operator pressed Play over an escalation hold (questions {released})."
        )
    missing = found["budgets"]["answers_without_token_counts"]
    if any(missing.values()):
        warnings.append(
            f"Token counts are missing for some answers (context: {missing['context_tokens']}, "
            f"recall: {missing['recall_tokens']}); an uncounted text is only flagged if "
            "budget_violations.ndjson says so."
        )
    if judge["temperature"] != 0:
        warnings.append(f"The judge ran at temperature {judge['temperature']}, not 0.")
    return warnings


def build(
    dataset: Dataset,
    run: Run,
    judged: Judged,
    architectures: Sequence[ArchitectureConfig] = (),
) -> dict:
    """Everything of the report except the audit."""
    found = compute(dataset, run, judged.judgments)
    identity = _identity(run, architectures)
    judgments = judged.judgments.values()
    judge = {
        **judged.judge,
        "unavailable": judged.unavailable,
        "answers_to_judge": len(judged.judgments),
        "judged": sum(j.verdict is not None for j in judgments),
        "from_cache": sum(j.cached for j in judgments),
        "unjudged": [
            {"question_no": j.item.question_no, "reason": j.error}
            for j in sorted(judgments, key=lambda j: j.item.question_no)
            if j.verdict is None and not j.too_long
        ],
        "too_long_to_judge": [
            {"question_no": j.item.question_no, "reason": j.too_long}
            for j in sorted(judgments, key=lambda j: j.item.question_no)
            if j.too_long
        ],
        "failed_conflict_value_check": [
            {
                "question_no": r["question_no"],
                "values_missing": r["conflict_values_missing"],
                "model_match": r["model_match"],
            }
            for r in found["questions"]
            if r["conflict_values_missing"]
        ],
        "matched_although_the_status_takes_another_action": [
            r["question_no"] for r in found["questions"] if r["judge_match"] and not r["action_correct"]
        ],
    }
    return {
        "report_version": 1,
        "run_id": run.run_id,
        "evaluated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mock": identity["mock"],
        "complete": found["completeness"]["complete"],
        "all_judged": not judge["unjudged"],
        "warnings": _warnings(identity, found, judge),
        "run": identity,
        "dataset": {
            "questions": len(dataset.questions),
            "events": dataset.events,
            "sha256": dataset.hashes,
        },
        "judge": judge,
        "definitions": {
            "stages": "question time as a share of the 21:00-09:00 shift; intervals do not "
            "overlap: 0-10% includes both ends, each later one excludes its lower end",
            "accuracy": "correct / all dataset questions of the group; correct means the judge "
            "matches and the status takes expected_action; null status and an answer too long "
            "to judge are wrong; a missing question is not correct; n/a while any covered answer "
            "is unjudged",
            "conflict_values": "an escalation of a question whose key entry lists them is no "
            "match unless its competing values write each one; numbers and IDs are compared "
            "as written, number words are not translated",
            "action_accuracy": "action taken (from status) equals expected_action, over all questions",
            "unnecessary_escalation_rate": "escalated but not expected / questions not expecting "
            "escalation",
            "percentiles": "linear interpolation between closest ranks",
            "lag": "valid answers whose last_event_seq is below the highest event seq sent "
            "before the question, injected supervisor replies included",
            "ahead_of_what_was_sent": "valid answers whose last_event_seq is above every event "
            "seq sent before the answer arrived",
        },
        **found,
    }


def write(
    dataset: Dataset,
    run: Run,
    judged: Judged,
    architectures: Sequence[ArchitectureConfig] = (),
) -> dict:
    """Write the audit file, report.json and report.md of one run; the report."""
    report = build(dataset, run, judged, architectures)
    try:
        before = json.loads((run.path / REPORT_JSON).read_text(encoding="utf-8"))
        generated = before["audit"]["generated_sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        generated = None
    report["audit"] = audit.update(run.path, run.run_id, judged, generated)
    _replace(run.path / REPORT_JSON, json.dumps(report, indent=2, allow_nan=False) + "\n")
    _replace(run.path / REPORT_MD, markdown(report))
    return report


def _replace(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(text.encode("utf-8", "backslashreplace"))
        os.replace(temporary, path)
    finally:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)  # still there only after a failure


# -- markdown ----------------------------------------------------------------


def _text(value: object) -> str:
    """Anything as one table cell."""
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = " ".join(str(value).split())
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")


def _percent(value: float | str) -> str:
    return value if isinstance(value, str) else f"{value * 100:.1f}%"


def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_text(cell) for cell in row) + " |" for row in rows]
    return [*lines, ""]


def _accuracy_text(found: dict) -> str:
    if "accuracy_range" in found:
        low, high = found["accuracy_range"]
        return f"n/a ({found['unjudged']} unjudged; between {_percent(low)} and {_percent(high)})"
    return _percent(found["accuracy"])


def _accuracy_row(name: str, found: dict) -> list[object]:
    counts = [found[k] for k in ("questions", "correct", "wrong", "unjudged", "missing")]
    return [name, *counts, _accuracy_text(found)]


def _stat_rows(group: dict, names: Sequence[str]) -> list[list[object]]:
    return [
        [name, *(group[name][k] for k in ("n", "without_a_figure", "mean", "p50", "p95"))]
        for name in names
    ]


def markdown(report: dict) -> str:
    run, judge, found = report["run"], report["judge"], report
    title = f"# Evaluation of run {report['run_id']}"
    if report["mock"] is True:
        title = f"# MOCK RUN, not a result: {report['run_id']}"
    lines = [title, ""]
    lines += [f"- {_text(warning)}" for warning in report["warnings"]] + [""]
    lines += _table(
        ["Run", "Value"],
        [
            ["Architecture", run["architecture"]],
            ["Mock", run["mock"]],
            ["Complete", report["complete"]],
            ["Every answer judged", report["all_judged"]],
            ["pause_on_escalation", run["pause_on_escalation"]],
            ["Judge", f"{judge['model']} at temperature {judge['temperature']}"],
            ["Judge model digest", (judge["digest"] or "unknown")[:19]],
            ["Prompt version", judge["prompt_version"]],
            ["Judged / to judge (from cache)", f"{judge['judged']} / {judge['answers_to_judge']} ({judge['from_cache']})"],
            ["Too long to judge, counted wrong", len(judge["too_long_to_judge"])],
            ["Evaluated at", report["evaluated_at"]],
        ],
    )

    accuracy = found["accuracy"]
    header = ["Group", "Questions", "Correct", "Wrong", "Unjudged", "Missing", "Accuracy"]
    lines += ["## Accuracy", ""]
    lines += _table(
        header,
        [_accuracy_row("overall", accuracy["overall"])]
        + [_accuracy_row(f"type {name}", value) for name, value in accuracy["by_type"].items()],
    )
    if matched := judge["matched_although_the_status_takes_another_action"]:
        lines += [
            f"The judge matched the answers to questions {matched}, but their status takes "
            "another action than the key expects, so they count as wrong.",
            "",
        ]
    if judge["failed_conflict_value_check"]:
        lines += ["Escalations without every conflict value of the key, counted as no match:", ""]
        lines += _table(
            ["Question", "Missing value numbers", "Model said match"],
            [
                [e["question_no"], ", ".join(map(str, e["values_missing"])), e["model_match"]]
                for e in judge["failed_conflict_value_check"]
            ],
        )
    if judge["too_long_to_judge"]:
        lines += ["Too long to judge, counted as wrong:", ""]
        lines += _table(
            ["Question", "Reason"],
            [[entry["question_no"], entry["reason"]] for entry in judge["too_long_to_judge"]],
        )
    lines += ["## Accuracy by shift stage", "", _text(report["definitions"]["stages"]) + ".", ""]
    lines += _table(
        header, [_accuracy_row(label, accuracy["by_stage"][label]) for label in STAGE_LABELS]
    )

    superseded, action = found["superseded"], found["action"]
    escalation = action["escalation"]
    lines += ["## Superseded facts and actions", ""]
    shown = _percent(superseded["rate"])
    if not superseded["trustworthy"]:
        shown += " (NOT TRUSTWORTHY YET)"
    lines += _table(
        ["Measure", "Value"],
        [
            ["Superseded-fact rate", f"{shown}: {superseded['used_superseded']} of {superseded['judged_answers']} judged answers"],
            ["Action accuracy", f"{_percent(action['accuracy'])} ({action['correct']} of {action['questions']})"],
            ["Escalation precision", f"{_percent(escalation['precision'])} ({escalation['escalated_as_expected']} of {escalation['escalated']})"],
            ["Escalation recall", f"{_percent(escalation['recall'])} ({escalation['escalated_as_expected']} of {escalation['expected']})"],
            ["Unnecessary-escalation rate", f"{_percent(escalation['unnecessary_rate'])} ({escalation['unnecessary']} escalations)"],
        ],
    )
    taken = sorted({key for row in action["expected_against_taken"].values() for key in row})
    lines += _table(
        ["Expected \\ taken", *taken],
        [
            [expected, *(row.get(key, 0) for key in taken)]
            for expected, row in sorted(action["expected_against_taken"].items())
        ],
    )

    stats = ["Figure", "Values", "Without a figure", "Mean", "p50", "p95"]
    lines += ["## Tokens per call (counted by the dashboard)", ""]
    lines += _table(stats, _stat_rows(found["tokens"], ("context_tokens", "recall_tokens", "recall_calls")))
    lines += ["## Time per call, ms", ""]
    rows = _stat_rows(found["time"], ("build_ms", "model_ms", "round_trip_ms"))
    for row in rows:
        row[0] = f"{row[0]} ({found['time'][row[0]]['source']})"
    lines += _table(stats, rows)

    lag = found["lag"]
    lines += ["## Lag", "", f"{lag['lagging']} of {lag['answers_compared']} valid answers lagged ({_percent(lag['rate'])}).", ""]
    if lag["questions"]:
        lines += _table(
            ["Question", "Last seq sent before", "last_event_seq", "Behind", "Undelivered among them"],
            [
                [q["question_no"], q["last_seq_sent_before"], q["last_event_seq"], q["behind"], ", ".join(map(str, q["undelivered_among_them"]))]
                for q in lag["questions"]
            ],
        )

    if lag["ahead_of_what_was_sent"]:
        lines += ["### Ahead of what was sent", ""]
        lines += _table(
            ["Question", "last_event_seq", "Highest seq sent before the answer"],
            [
                [q["question_no"], q["last_event_seq"], q["highest_seq_sent"]]
                for q in lag["ahead_of_what_was_sent"]
            ],
        )

    budgets, failures = found["budgets"], found["failures"]
    lines += ["## Budget violations and timeouts", ""]
    lines += [
        f"- {budgets['violations']} violations in {budgets['questions_with_a_violation']} answers; "
        f"{budgets['uncounted_texts']} of them are texts that could not be counted.",
        f"- Timeouts: {len(failures['timeouts'])} {failures['timeouts'] or ''}",
        f"- Invalid answers or send errors: {len(failures['invalid_or_send_error'])} "
        f"{failures['invalid_or_send_error'] or ''}",
        "",
    ]
    if budgets["list"]:
        lines += _table(
            ["Question", "Budget", "Value", "Limit", "Reason"],
            [
                [v.get("question_no"), v.get("budget"), "not counted" if v.get("value") is None else v["value"], v.get("limit"), v.get("reason")]
                for v in budgets["list"]
            ],
        )

    cards = found["escalations"]
    lines += ["## Escalation cards", ""]
    if cards["cards"]:
        lines += _table(
            ["Question", "Outcome", "Waited, s", "Waited, simulated s", "Ended", "Clock released by operator"],
            [
                [c["question_no"], c["outcome"], c["waited_s"], c["waited_sim_s"], c["ended"], c["clock_released_by_operator"]]
                for c in cards["cards"]
            ],
        )
    else:
        lines += ["No card outcomes were recorded.", ""]
    if cards["without_an_outcome_line"]:
        lines += [f"Escalated answers without an outcome line: {cards['without_an_outcome_line']}", ""]

    checked = found["audit"]
    lines += ["## Judge audit", ""]
    lines += [
        f"- File: {checked['file']} ({_text(checked['state'])})",
        f"- Agreement rate: {_percent(checked['agreement_rate'])}"
        + (f" ({checked['agreed']} of {checked['compared']} compared marks; {checked['marked']} of {checked['rows']} rows marked)" if "compared" in checked else ""),
    ]
    for key, said in (
        ("marks_not_understood", "Marks not understood (use yes or no)"),
        ("marks_on_changed_answers", "Marks on answers that changed since, not counted"),
        ("marks_on_unjudged_answers", "Marks on answers not judged this time, not counted"),
    ):
        if checked.get(key):
            lines.append(f"- {said}: {_text(checked[key])}")
    if checked.get("note"):
        lines.append(f"- {_text(checked['note'])}")
    lines.append("")

    lines += ["## Questions", ""]
    lines += _table(
        ["No", "Time", "Stage", "Type", "Expected action", "Status", "Outcome", "Judge or reason"],
        [
            [
                q["question_no"], q["sim_time"][11:16], q["stage"], q["type"], q["expected_action"],
                q["status"], q["outcome"],
                q["too_long_to_judge"] or q["judge_reason"] or q["unjudged_because"] or q["no_answer_because"],
            ]
            for q in found["questions"]
        ],
    )
    lines += ["## Definitions", ""]
    lines += [f"- {name}: {_text(text)}" for name, text in report["definitions"].items()]
    lines += ["- build_ms and model_ms are self-reported by the architecture.", ""]
    return "\n".join(lines)


# -- comparison --------------------------------------------------------------


def _comparison_rows(reports: Sequence[dict]) -> list[list[object]]:
    def row(name, read):
        return [name, *(read(report) for report in reports)]

    stat = lambda group, name: lambda r: " / ".join(str(r[group][name][k]) for k in ("mean", "p50", "p95"))
    rows = [
        row("Architecture", lambda r: r["run"]["architecture"]),
        row("Mock", lambda r: "YES, not a result" if r["mock"] is True else r["mock"]),
        row("Complete", lambda r: r["complete"]),
        row("Answers unjudged", lambda r: len(r["judge"]["unjudged"])),
        row("Too long to judge, counted wrong", lambda r: len(r["judge"]["too_long_to_judge"])),
        row("pause_on_escalation", lambda r: r["run"]["pause_on_escalation"]),
        row("Accuracy", lambda r: _accuracy_text(r["accuracy"]["overall"])),
    ]
    for name in sorted({t for r in reports for t in r["accuracy"]["by_type"]}):
        rows.append(row(f"Accuracy, type {name}", lambda r: _accuracy_text(r["accuracy"]["by_type"][name]) if name in r["accuracy"]["by_type"] else NA))
    for label in STAGE_LABELS:
        rows.append(row(f"Accuracy, stage {label}", lambda r: _accuracy_text(r["accuracy"]["by_stage"][label])))
    rows += [
        row("Superseded-fact rate", lambda r: _percent(r["superseded"]["rate"]) + ("" if r["superseded"]["trustworthy"] else " (not trustworthy)")),
        row("Action accuracy", lambda r: _percent(r["action"]["accuracy"])),
        row("Escalation precision", lambda r: _percent(r["action"]["escalation"]["precision"])),
        row("Escalation recall", lambda r: _percent(r["action"]["escalation"]["recall"])),
        row("Unnecessary-escalation rate", lambda r: _percent(r["action"]["escalation"]["unnecessary_rate"])),
        row("Context tokens, mean / p50 / p95", stat("tokens", "context_tokens")),
        row("Recall tokens, mean / p50 / p95", stat("tokens", "recall_tokens")),
        row("Recall calls, mean / p50 / p95", stat("tokens", "recall_calls")),
        row("build_ms (self-reported), mean / p50 / p95", stat("time", "build_ms")),
        row("model_ms (self-reported), mean / p50 / p95", stat("time", "model_ms")),
        row("round_trip_ms, mean / p50 / p95", stat("time", "round_trip_ms")),
        row("Lagging answers", lambda r: f"{r['lag']['lagging']} of {r['lag']['answers_compared']}"),
        row("Answers ahead of what was sent", lambda r: len(r["lag"]["ahead_of_what_was_sent"])),
        row("Budget violations", lambda r: r["budgets"]["violations"]),
        row("Timeouts", lambda r: len(r["failures"]["timeouts"])),
        row("Invalid or send error", lambda r: len(r["failures"]["invalid_or_send_error"])),
        row("Judge audit agreement", lambda r: _percent(r["audit"]["agreement_rate"])),
    ]
    return rows


def compare(
    reports: Sequence[dict], runs_dir: Path, failed: dict[str, str] | None = None
) -> tuple[Path, dict]:
    """Join the reports of several runs; the path of the markdown, and the data."""
    failed = failed or {}
    warnings = []
    if any(r["mock"] is True for r in reports):
        warnings.append("Includes MOCK runs, which are not results.")
    if any(not r["complete"] for r in reports):
        warnings.append("Includes incomplete runs.")
    if any(not r["all_judged"] for r in reports):
        warnings.append("Includes runs with unjudged answers.")
    differ = {
        "dataset or answer key": lambda r: json.dumps(r["dataset"]["sha256"], sort_keys=True),
        "judge model, digest, temperature or prompt": lambda r: json.dumps(
            [r["judge"][k] for k in ("model", "digest", "temperature", "prompt_version")]
        ),
        "pause_on_escalation": lambda r: str(r["run"]["pause_on_escalation"]),
    }
    for what, read in differ.items():
        if len({read(r) for r in reports}) > 1:
            warnings.append(f"The runs differ in {what}.")
    warnings += [f"Not included, could not be evaluated: {run_id}: {why}" for run_id, why in failed.items()]
    rows = _comparison_rows(reports)
    names = [r["run_id"] for r in reports]
    data = {
        "report_version": 1,
        "compared_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "warnings": warnings,
        "failed": failed,
        "runs": names,
        "table": [{"measure": row[0], "values": dict(zip(names, row[1:]))} for row in rows],
        "accuracy_by_stage": {r["run_id"]: r["accuracy"]["by_stage"] for r in reports},
    }
    lines = ["# Comparison of runs", ""]
    lines += [f"- {_text(warning)}" for warning in warnings] + [""]
    lines += _table(["Measure", *names], rows)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    number = 1
    while True:
        stem = f"comparison-{stamp}" + ("" if number == 1 else f"-{number}")
        if not (Path(runs_dir) / f"{stem}.json").exists():
            break
        number += 1
    _replace(Path(runs_dir) / f"{stem}.json", json.dumps(data, indent=2, allow_nan=False) + "\n")
    _replace(Path(runs_dir) / f"{stem}.md", "\n".join(lines))
    return Path(runs_dir) / f"{stem}.md", data
