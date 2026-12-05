"""D7: the judge audit, ``runs/<run_id>/judge_audit.csv``.

Twenty judgments of the run (all, if fewer), picked at random with the run id as
seed, for a human to mark. ``human_match`` is the human's own verdict on the
answer, ``yes`` or ``no``; ``human_notes`` is free text. Agreement is the share of
marked rows where it equals the judge's ``match`` in the latest evaluation. A mark
on an answer, question or key entry that has changed since is not counted.

Human work is never overwritten. The file is rewritten only while it is byte for
byte what the previous evaluation generated (its hash is kept in report.json) and
holds no mark. Anything else, including a file that cannot be read back, is left
exactly as it is. Delete it to have a new one made.

For an escalated answer, the ``escalation`` column holds what the judge was
given of it: reason, competing values and evidence.

The file quotes the answer key: it stays in the run folder.
"""

import csv
import hashlib
import io
import os
import random
from contextlib import suppress
from pathlib import Path

from backend.evaluator.judge import EscalationContent, Judged, Judgment
from backend.evaluator.metrics import NA, rate

AUDIT_FILE = "judge_audit.csv"
SAMPLE = 20
COLUMNS = (
    "question_no",
    "item_hash",
    "question",
    "expected_action",
    "expected_answer",
    "status",
    "answer",
    "escalation",
    "judge_match",
    "used_superseded",
    "judge_reason",
    "human_match",
    "human_notes",
)

_YES = {"yes", "y", "true", "t", "1", "match"}
_NO = {"no", "n", "false", "f", "0", "mismatch", "no match"}


def item_hash(judgment: Judgment) -> str:
    return "sha-" + judgment.item.digest()[:24]  # a prefix, so no spreadsheet makes it a number


def _cell(text: object) -> str:
    """A cell that a spreadsheet will not run as a formula."""
    text = "" if text is None else str(text)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _escalation(content: EscalationContent | None) -> str:
    if content is None:
        return ""
    lines = [f"reason: {content.reason}", "competing values:"]
    lines += [f"- {value}" for value in content.competing_values]
    lines += ["evidence:", *(f"- {value}" for value in content.evidence)]
    return "\n".join(lines)


def sample(run_id: str, judged: Judged) -> list[Judgment]:
    given = sorted(n for n, judgment in judged.judgments.items() if judgment.verdict)
    picked = random.Random(run_id).sample(given, min(SAMPLE, len(given)))
    return [judged.judgments[number] for number in sorted(picked)]


def render(judgments: list[Judgment]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for judgment in judgments:
        item, verdict = judgment.item, judgment.verdict
        writer.writerow(
            [
                item.question_no,
                item_hash(judgment),
                _cell(item.question),
                _cell(item.expected_action),
                _cell(item.expected_answer),
                _cell(item.status),
                _cell(item.answer),
                _cell(_escalation(item.escalation)),
                "yes" if verdict.match else "no",
                "yes" if verdict.used_superseded else "no",
                _cell(verdict.reason),
                "",
                "",
            ]
        )
    # With a byte order mark, so that Excel reads it as UTF-8.
    return out.getvalue().encode("utf-8-sig", "backslashreplace")


def read_rows(content: bytes) -> list[dict] | None:
    """The rows of an audit file, also one saved again by a spreadsheet; None if unreadable."""
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        if encoding == "utf-16" and not content.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        try:
            text = content.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        return None
    header = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=header.count)
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
        if not {"question_no", "item_hash", "human_match"} <= set(reader.fieldnames or ()):
            return None
        return list(reader)
    except csv.Error:
        return None


def _marked(rows: list[dict]) -> bool:
    return any((row.get(name) or "").strip() for row in rows for name in ("human_match", "human_notes"))


def agreement(rows: list[dict], judged: Judged) -> dict:
    marked = compared = agreed = 0
    invalid, stale, unjudged = [], [], []
    seen = set()
    counted_rows = 0
    for row in rows:
        number = (row.get("question_no") or "").strip()
        if not number and not any((value or "") for value in row.values() if isinstance(value, str)):
            continue  # an empty line a spreadsheet left behind
        counted_rows += 1
        mark = (row.get("human_match") or "").strip().lower()
        if not mark:
            continue
        if mark not in _YES | _NO or not number.isdigit() or number in seen:
            invalid.append(number)
            continue
        seen.add(number)
        marked += 1
        judgment = judged.judgments.get(int(number))
        if judgment is None or (row.get("item_hash") or "").strip() != item_hash(judgment):
            stale.append(int(number))
        elif judgment.verdict is None:
            unjudged.append(int(number))
        else:
            compared += 1
            agreed += (mark in _YES) == judgment.verdict.match
    if not marked:
        state = "not marked yet"
    elif marked < counted_rows:
        state = "partly marked"
    else:
        state = "marked"
    return {
        "state": state,
        "rows": counted_rows,
        "marked": marked,
        "compared": compared,
        "agreed": agreed,
        "agreement_rate": rate(agreed, compared),
        "marks_not_understood": invalid,
        "marks_on_changed_answers": stale,
        "marks_on_unjudged_answers": unjudged,
    }


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def update(run_dir: Path, run_id: str, judged: Judged, generated_before: str | None) -> dict:
    """Write the audit file if that loses nothing, and say what its marks show."""
    path = Path(run_dir) / AUDIT_FILE
    note = None
    generated = generated_before
    try:
        existing = path.read_bytes() if path.exists() else None
        picked = sample(run_id, judged)
        ours = existing is not None and _sha(existing) == generated_before
        untouched = ours and (rows := read_rows(existing)) is not None and not _marked(rows)
        if picked and (existing is None or untouched):
            content = render(picked)
            temporary = path.with_name(path.name + ".tmp")
            try:
                temporary.write_bytes(content)
                if existing is None or path.read_bytes() == existing:  # not saved meanwhile
                    os.replace(temporary, path)
                    existing, generated = content, _sha(content)
            finally:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)  # gone already if it replaced the file
        elif existing is not None and picked:
            note = (
                f"{AUDIT_FILE} was left as it is, since it holds marks or was changed by hand; "
                "delete it to have a new sample made"
            )
    except OSError as error:
        return {
            "file": AUDIT_FILE,
            "state": f"could not be read or written: {type(error).__name__}",
            "agreement_rate": NA,
            "generated_sha256": generated,
        }
    if existing is None:
        found = {"state": "not made: there are no judgments", "agreement_rate": NA}
    elif (rows := read_rows(existing)) is None:
        found = {"state": "the file cannot be read; it was left as it is", "agreement_rate": NA}
    else:
        found = agreement(rows, judged)
    return {"file": AUDIT_FILE, **found, "note": note, "generated_sha256": generated}
