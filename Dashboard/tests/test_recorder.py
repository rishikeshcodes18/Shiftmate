"""Tests for D4, the answer recorder: on its own, and over real HTTP."""

import asyncio
import json
import math
import os
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from backend.api import create_app
from backend.clock import MAX_SPEED, SimClock
from backend.dispatcher import (
    Dispatcher,
    DispatchObserver,
    Phase,
    QuestionOutcome,
    Send,
    load_timeline,
)
from backend.recorder import ANSWER_FIELDS, Recorder, validate_answer
from tests.test_dispatcher import DATA, log_lines, serve, until
from tests.test_run_api import MockRegistry, dashboard, following, post

SENT_AT = "2026-12-03T22:00:00"
RECEIVED = "2026-12-05T10:00:00.000000+05:30"


def answer(**changes) -> dict:
    body = {
        "question_no": 7,
        "status": "answered",
        "answer": "No. ORD404 is cancelled.",
        "escalation": None,
        "context_text": "the context",
        "recall_texts": ["first recall", "second"],
        "last_event_seq": 63,
        "build_ms": 41.2,
        "model_ms": 812.5,
    }
    return {**body, **changes}


ESCALATION = {"reason": "two dock numbers", "competing_values": ["D2", "D4"], "evidence": ["seq 3"]}


def outcome(body=None, result="answer", question_no=7, error=None) -> QuestionOutcome:
    send = Send("question", None, question_no, "Asha", SENT_AT, "Is ORD404 on?", RECEIVED, 0.0)
    return QuestionOutcome(send, result, body, error, RECEIVED, 1234.5678)


def record(tmp_path, *outcomes, **options):
    seen = []
    recorder = Recorder("run-1", "A", tmp_path, on_recorded=seen.append, **options)
    for one in outcomes:
        recorder.on_outcome(one)
    return recorder, seen


def lines(tmp_path, name="answers.ndjson"):
    return log_lines(tmp_path, name) if (tmp_path / name).exists() else []


def test_a_recorder_creates_nothing_until_a_question_ends(tmp_path):
    recorder = Recorder("run-1", "A", tmp_path)
    recorder.on_phase(Phase.ENDED)
    assert not list(tmp_path.iterdir())


def test_a_valid_answer_is_one_line_with_exactly_the_fields(tmp_path):
    _, [seen] = record(tmp_path, outcome(answer(context_tokens=5, recall_tokens=6, extra="x")))
    [line] = lines(tmp_path)
    assert tuple(line) == ANSWER_FIELDS
    assert line == {
        "run_id": "run-1",
        "architecture": "A",
        "question_no": 7,
        "sent_sim_time": SENT_AT,
        "received_real_at": RECEIVED,
        "status": "answered",
        "answer": "No. ORD404 is cancelled.",
        "escalated": False,
        "last_event_seq": 63,
        "context_tokens": None,  # D5's, never the architecture's
        "recall_calls": 2,
        "recall_tokens": None,
        "build_ms": 41.2,
        "model_ms": 812.5,
        "round_trip_ms": 1234.568,
        "timeout": False,
    }
    assert lines(tmp_path, "contexts.ndjson") == [
        {
            "run_id": "run-1",
            "question_no": 7,
            "context_text": "the context",
            "recall_texts": ["first recall", "second"],
        }
    ]
    assert (seen.result, seen.error, seen.notes, seen.saved) == ("answer", None, (), True)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["answers.ndjson", "contexts.ndjson"]


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "not_found", "answer": "", "context_text": "", "recall_texts": []},
        {"status": "clarify", "answer": "Which dock?"},
        {"last_event_seq": None},
        {"last_event_seq": 0, "build_ms": 3, "model_ms": 0},
        {"status": "answered", "escalation": {"anything": 1}},
    ],
)
def test_accepted_answers(tmp_path, changes):
    _, [seen] = record(tmp_path, outcome(answer(**changes)))
    [line] = lines(tmp_path)
    assert seen.result == "answer" and line["status"] == changes.get("status", "answered")
    assert line["escalated"] is False and seen.escalation is None
    assert not lines(tmp_path, "escalation_requests.ndjson")


@pytest.mark.parametrize("said", ["Not sure", None])
def test_an_escalation_is_kept_for_d6(tmp_path, said):
    escalation = {**ESCALATION, "more": "kept as sent"}
    _, [seen] = record(
        tmp_path, outcome(answer(status="escalated", answer=said, escalation=escalation))
    )
    [line] = lines(tmp_path)
    assert (line["status"], line["escalated"], line["answer"]) == ("escalated", True, said)
    [raised] = lines(tmp_path, "escalation_requests.ndjson")
    assert raised["escalation"] == escalation == seen.escalation
    assert (raised["question_no"], raised["author"], raised["question"]) == (7, "Asha", "Is ORD404 on?")


def without(key):
    body = answer()
    del body[key]
    return body


@pytest.mark.parametrize(
    "body, fault",
    [
        ({}, "status"),
        (answer(status="done"), "status"),
        (answer(answer=None), "answer may be null only"),
        (answer(answer=12), "answer"),
        (without("context_text"), "context_text"),
        (answer(recall_texts="one"), "recall_texts"),
        (answer(recall_texts=[1]), "recall_texts.0"),
        (without("last_event_seq"), "last_event_seq"),
        (answer(last_event_seq="63"), "last_event_seq"),
        (answer(last_event_seq=-1), "last_event_seq"),
        (answer(build_ms="41"), "build_ms"),
        (answer(build_ms=True), "build_ms"),
        (answer(build_ms=math.nan), "build_ms"),
        (answer(model_ms=math.inf), "model_ms"),
        (answer(model_ms=-1), "model_ms"),
        (answer(status="escalated"), "needs an escalation object"),
        (answer(status="escalated", escalation="help"), "escalation"),
        (answer(status="escalated", escalation={"reason": "x"}), "escalation.competing_values"),
        (answer(status="escalated", escalation={**ESCALATION, "evidence": [math.nan]}), "not valid JSON"),
    ],
)
def test_an_invalid_answer_is_a_line_with_nothing_from_the_architecture(tmp_path, body, fault):
    _, [seen] = record(tmp_path, outcome(body))
    [line] = lines(tmp_path)
    assert tuple(line) == ANSWER_FIELDS
    taken = ("status", "answer", "last_event_seq", "recall_calls", "build_ms", "model_ms")
    assert all(line[field] is None for field in taken)
    assert line["escalated"] is False and line["timeout"] is False
    assert line["question_no"] == 7 and line["round_trip_ms"] == 1234.568
    assert seen.result == "invalid" and fault in seen.error
    [problem] = lines(tmp_path, "answer_problems.ndjson")
    assert problem["result"] == "invalid" and any(fault in p for p in problem["problems"])
    assert "body" in problem
    assert not lines(tmp_path, "contexts.ndjson")


@pytest.mark.parametrize("returned", [3, "7", 7.0, True, None])
def test_the_question_number_is_the_dashboards(tmp_path, returned):
    _, [seen] = record(tmp_path, outcome(answer(question_no=returned)))
    [line] = lines(tmp_path)
    assert line["question_no"] == 7 and line["status"] == "answered"
    assert seen.result == "answer" and "recorded as 7" in seen.notes[0]
    [problem] = lines(tmp_path, "answer_problems.ndjson")
    assert problem["body"]["question_no"] == returned


@pytest.mark.parametrize("result", ["timeout", "error"])
def test_timeouts_and_errors_are_lines(tmp_path, result):
    record(tmp_path, outcome(result=result, error="why"))
    [line] = lines(tmp_path)
    assert tuple(line) == ANSWER_FIELDS
    assert line["timeout"] is (result == "timeout")
    assert line["status"] is None and line["answer"] is None and line["recall_calls"] is None
    assert line["round_trip_ms"] == 1234.568
    assert [p.name for p in tmp_path.iterdir()] == ["answers.ndjson"]


def test_lines_are_in_the_order_the_answers_arrive(tmp_path):
    record(tmp_path, *(outcome(answer(question_no=n), question_no=n) for n in (3, 1, 2)))
    assert [line["question_no"] for line in lines(tmp_path)] == [3, 1, 2]


def test_a_question_that_ends_twice_has_one_line(tmp_path):
    _, seen = record(tmp_path, outcome(answer()), outcome(result="error", error="again"))
    assert len(lines(tmp_path)) == len(seen) == 1


def test_text_that_cannot_be_encoded_is_still_recorded(tmp_path):
    record(tmp_path, outcome(answer(answer="bad \ud800 text", context_text="नमस्ते\n ")))
    assert len(lines(tmp_path)) == 1
    [context] = lines(tmp_path, "contexts.ndjson")
    assert context["context_text"] == "नमस्ते\n "


def test_the_token_hook(tmp_path):
    record(tmp_path, outcome(answer()), outcome(result="timeout", question_no=8), count_tokens=len)
    first, second = lines(tmp_path)
    assert first["context_tokens"] == len("the context")
    assert first["recall_tokens"] == len("first recall") + len("second")
    assert second["context_tokens"] is None and second["recall_tokens"] is None


def test_a_token_counter_that_breaks_costs_only_the_counts(tmp_path):
    def broken(text):
        raise RuntimeError("no tokenizer")

    _, [seen] = record(tmp_path, outcome(answer()), count_tokens=broken)
    [line] = lines(tmp_path)
    assert line["status"] == "answered" and line["context_tokens"] is None
    assert "context tokens could not be counted" in seen.notes[0]
    assert line["recall_tokens"] is None and "recall tokens" in seen.notes[1]


def test_a_line_that_cannot_be_written_is_written_later_in_order(tmp_path):
    blocker = tmp_path / "answers.ndjson"
    blocker.mkdir()  # an append to it fails
    recorder, [first] = record(tmp_path, outcome(answer(question_no=1), question_no=1))
    assert not first.saved and recorder.unsaved == 1
    recorder.on_phase(Phase.ENDED)
    assert recorder.unsaved == 1
    blocker.rmdir()
    recorder.on_outcome(outcome(answer(question_no=2), question_no=2))
    assert recorder.unsaved == 0
    assert [line["question_no"] for line in lines(tmp_path)] == [1, 2]


def test_a_line_written_late_is_reported_again_as_saved(tmp_path):
    blocker = tmp_path / "answers.ndjson"
    blocker.mkdir()
    recorder, seen = record(tmp_path, outcome(answer(question_no=1), question_no=1))
    blocker.rmdir()
    recorder.on_outcome(outcome(answer(question_no=2), question_no=2))
    told = [(r.record["question_no"], r.saved) for r in seen]
    assert told == [(1, False), (1, True), (2, True)]
    assert seen[1].record == seen[0].record
    recorder.on_phase(Phase.ENDED)
    assert len(seen) == 3  # told once only


@pytest.mark.parametrize("phase", [Phase.ENDED, Phase.FAILED])
def test_waiting_lines_are_written_when_the_run_is_over(tmp_path, phase):
    blocker = tmp_path / "answers.ndjson"
    blocker.mkdir()
    recorder, seen = record(tmp_path, outcome(answer()))
    blocker.rmdir()
    recorder.on_phase(phase)
    assert recorder.unsaved == 0
    assert [line["question_no"] for line in lines(tmp_path)] == [7]
    assert [r.saved for r in seen] == [False, True]


@pytest.mark.parametrize("phase", [Phase.ENDED, Phase.FAILED])
def test_lines_never_written_are_logged(tmp_path, caplog, phase):
    (tmp_path / "answers.ndjson").mkdir()
    recorder, _ = record(tmp_path, outcome(answer()))
    recorder.on_phase(phase)
    assert "1 answers of run run-1 were never written" in caplog.text


class TornFile:
    """A file whose write stores half of what it is given, then fails."""

    def __init__(self, file):
        self.file = file

    def __getattr__(self, name):
        return getattr(self.file, name)

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        self.file.close()

    def write(self, data):
        self.file.write(data[: len(data) // 2])
        self.file.flush()
        raise OSError(28, "No space left on device")


def tear_next_write(monkeypatch, name):
    opening = Path.open
    left = [True]

    def open_torn(path, *args, **options):
        file = opening(path, *args, **options)
        mode = args[0] if args else options.get("mode", "r")
        if path.name == name and "a" in mode and left:
            left.pop()
            return TornFile(file)
        return file

    monkeypatch.setattr(Path, "open", open_torn)


@pytest.mark.parametrize("cut_fails", [False, True])
def test_a_write_that_fails_half_way_leaves_no_torn_or_double_line(tmp_path, monkeypatch, cut_fails):
    recorder, seen = record(tmp_path, outcome(answer(question_no=1), question_no=1))
    tear_next_write(monkeypatch, "answers.ndjson")
    if cut_fails:  # the file cannot be cut back at once either
        cutting = os.truncate
        refused = [True]

        def truncate(path, length):
            if refused:
                refused.pop()
                raise OSError(5, "busy")
            cutting(path, length)

        monkeypatch.setattr(os, "truncate", truncate)
    recorder.on_outcome(outcome(answer(question_no=2), question_no=2))
    assert recorder.unsaved == 1 and not seen[-1].saved
    recorder.on_outcome(outcome(answer(question_no=3), question_no=3))
    assert recorder.unsaved == 0
    assert [line["question_no"] for line in lines(tmp_path)] == [1, 2, 3]


def test_a_side_file_write_that_fails_half_way_leaves_no_torn_line(tmp_path, monkeypatch):
    recorder, _ = record(tmp_path, outcome(answer(question_no=1), question_no=1))
    tear_next_write(monkeypatch, "contexts.ndjson")
    for number in (2, 3):
        recorder.on_outcome(outcome(answer(question_no=number), question_no=number))
    assert [line["question_no"] for line in lines(tmp_path, "contexts.ndjson")] == [1, 3]


@pytest.mark.parametrize(
    "escalation",
    [{"score": math.nan}, [math.inf], {"reason": "x", "evidence": [-math.inf]}],
)
@pytest.mark.parametrize("status", ["answered", "clarify", "not_found"])
def test_the_escalation_field_counts_only_when_escalated(tmp_path, status, escalation):
    # The wrong question_no makes the raw body go to answer_problems.ndjson.
    body = answer(status=status, escalation=escalation, question_no=3)
    _, [seen] = record(tmp_path, outcome(body))
    [line] = lines(tmp_path)
    assert (seen.result, line["status"], line["escalated"]) == ("answer", status, False)
    assert seen.escalation is None
    [problem] = lines(tmp_path, "answer_problems.ndjson")
    assert "Infinity" in problem["body"] or "NaN" in problem["body"]
    assert len(lines(tmp_path, "contexts.ndjson")) == 1
    assert not lines(tmp_path, "escalation_requests.ndjson")


def test_validate_answer_does_not_raise_on_deep_nesting():
    deep: list = []
    for _ in range(100_000):
        deep = [deep]
    found, problems = validate_answer(answer(status="escalated", escalation={**ESCALATION, "evidence": deep}))
    assert found is None and problems


# -- over HTTP, a whole shift against an architecture that misbehaves -------


def misbehaving() -> FastAPI:
    """Question n gets the n-th kind of reply; later ones are answered, the last first."""
    app = FastAPI()
    app.get("/health")(lambda: {"name": "mock", "version": "bad", "ready": True})
    app.post("/reset")(lambda: {"ok": True})
    app.post("/event")(lambda: {"ok": True})

    @app.post("/question")
    async def question(request: Request):
        number = (await request.json())["question_no"]
        good = answer(question_no=number, answer=f"for {number}")
        match number:
            case 1:
                await asyncio.sleep(30)  # past the timeout
            case 2:
                return JSONResponse({"detail": "broken"}, 500)
            case 3:
                return PlainTextResponse("not JSON")
            case 4:
                return JSONResponse(["a", "list"])
            case 5:
                return {"question_no": number}
            case 6:
                return Response(
                    json.dumps({**good, "build_ms": math.nan}), media_type="application/json"
                )
            case 7:
                return {**good, "question_no": 20}
            case 8:
                return {**good, "status": "not_found"}
            case 9:
                return {**good, "status": "escalated", "escalation": ESCALATION}
        await asyncio.sleep((20 - number) * 0.01)
        return good

    return app


def test_every_question_of_a_run_gets_exactly_one_line(tmp_path):
    async def run():
        async with serve(misbehaving()) as url:
            app = create_app(
                data_dir=DATA, runs_dir=tmp_path, registry=MockRegistry(url), question_timeout=3
            )
            async with serve(app) as dashboard_url:
                async with httpx.AsyncClient(
                    base_url=dashboard_url, trust_env=False, timeout=10
                ) as client:
                    async with following(client) as stream:
                        await post(client, "speed", {"speed": "max"})
                        run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                        await until(
                            lambda: any(r["phase"] == "ended" for r in stream.of("run")), 30
                        )
                        # The file is complete by the time the page hears of the end.
                        complete = len(log_lines(tmp_path / run_id, "answers.ndjson"))
                        await until(lambda: len(stream.of("answer")) == 20)
                    return run_id, stream, complete

    run_id, stream, complete = asyncio.run(run())
    folder = tmp_path / run_id
    recorded = log_lines(folder, "answers.ndjson")
    assert complete == len(recorded) == 20
    assert sorted(line["question_no"] for line in recorded) == list(range(1, 21))
    assert all(tuple(line) == ANSWER_FIELDS for line in recorded)
    assert all(line["run_id"] == run_id and line["architecture"] == "mock" for line in recorded)
    assert all(line["round_trip_ms"] > 0 for line in recorded)
    times = [datetime.fromisoformat(line["received_real_at"]) for line in recorded]
    assert times == sorted(times)  # arrival order
    asked = {i.line: i.timestamp for i in load_timeline(DATA) if i.kind == "question"}
    assert all(line["sent_sim_time"] == asked[line["question_no"]] for line in recorded)

    by_number = {line["question_no"]: line for line in recorded}
    # The 3 s timeout runs on the loop's monotonic clock, whose Windows resolution
    # (about 15.6 ms) lets it measure up to about 31 ms early.
    assert by_number[1]["timeout"] is True and by_number[1]["round_trip_ms"] >= 2950
    assert [n for n, line in by_number.items() if line["timeout"]] == [1]
    assert sorted(n for n, line in by_number.items() if line["status"] is None) == [1, 2, 3, 4, 5, 6]
    for number in range(7, 21):
        assert by_number[number]["answer"] == f"for {number}"
    assert by_number[8]["status"] == "not_found"
    assert by_number[9]["escalated"] is True

    problems = {p["question_no"]: p for p in log_lines(folder, "answer_problems.ndjson")}
    assert sorted(problems) == [5, 6, 7]
    assert [p["question_no"] for p in log_lines(folder, "send_errors.ndjson") if "question_no" in p]
    assert len(log_lines(folder, "contexts.ndjson")) == 14
    assert [e["question_no"] for e in log_lines(folder, "escalation_requests.ndjson")] == [9]

    # The page is told what was recorded.
    shown = {message["question_no"]: message for message in stream.of("answer")}
    assert [m["question_no"] for m in stream.of("answer")] == [r["question_no"] for r in recorded]
    for number, message in shown.items():
        assert {field: message[field] for field in ANSWER_FIELDS} == by_number[number]
        assert "context_text" not in message and "recall_texts" not in message
    assert [shown[n]["result"] for n in (1, 2, 3, 4, 5, 6, 7)] == [
        "timeout", "error", "error", "error", "invalid", "invalid", "answer"
    ]
    assert shown[9]["escalation"] == ESCALATION and shown[7]["notes"]


def test_an_abandoned_run_records_only_what_had_ended(tmp_path):
    async def run():
        async with serve(misbehaving()) as url:
            clock = SimClock(speed=MAX_SPEED)
            recorder = Recorder("run-1", "A", tmp_path)
            dispatcher = Dispatcher(clock, url, tmp_path, load_timeline(DATA), [recorder])
            task = asyncio.create_task(dispatcher.run())
            clock.play()
            await until(lambda: dispatcher.phase == Phase.WAITING and len(dispatcher._tasks) == 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert sorted(line["question_no"] for line in lines(tmp_path)) == list(range(2, 21))


def test_the_page_and_later_clients_learn_of_a_line_written_late(tmp_path):
    class BlockedUntilTheFirstAnswer(DispatchObserver):
        def __init__(self, run_id, run_dir, target):
            self.blocker = run_dir / "answers.ndjson"
            self.blocker.mkdir()  # an append to it fails

        def on_outcome(self, outcome):  # called after the recorder
            if self.blocker.is_dir():
                self.blocker.rmdir()

    async def run():
        async with dashboard(tmp_path, observer_factories=[BlockedUntilTheFirstAnswer]) as (
            _, client, _
        ):
            async with following(client) as stream:
                await post(client, "speed", {"speed": "max"})
                run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                await until(lambda: any(r["phase"] == "ended" for r in stream.of("run")), 30)
                await until(lambda: len(stream.of("answer")) == 21)
            async with following(client) as late:
                await until(lambda: any(r["phase"] == "ended" for r in late.of("run")))
                await until(lambda: len(late.of("answer")) >= 20 and len(late.of("sent")) == 140)
                await asyncio.sleep(0.2)
            return run_id, stream, late

    run_id, stream, late = asyncio.run(run())
    recorded = log_lines(tmp_path / run_id, "answers.ndjson")
    first = recorded[0]["question_no"]
    assert len(recorded) == 20
    assert [m["saved"] for m in stream.of("answer") if m["question_no"] == first] == [False, True]
    replayed = late.of("answer")
    assert [m["question_no"] for m in replayed] == [line["question_no"] for line in recorded]
    assert all(m["saved"] for m in replayed)
