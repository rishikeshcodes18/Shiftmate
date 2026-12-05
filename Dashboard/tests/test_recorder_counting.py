"""Regression tests for the D5 review findings: uncountable texts, and counting
large answers off the event loop without losing any of D4's guarantees."""

import asyncio
import os
import subprocess
import sys
import threading
import time

import httpx
import pytest

from backend import mock_arch
from backend.api import create_app
from backend.clock import MAX_SPEED, SimClock
from backend.dispatcher import Dispatcher, DispatchObserver, Phase, load_timeline
from backend.recorder import OFF_LOOP_CHARS, Recorder
from backend.tokens import TokenizerError, budget_violations
from tests.test_dispatcher import DATA, ROOT, log_lines, serve, until
from tests.test_recorder import answer, lines, outcome, record
from tests.test_run_api import MockRegistry, dashboard, following, post

LARGE = "x" * (OFF_LOOP_CHARS + 1)
COUNT_TAKES = 0.4  # seconds a slow counter spends on a large text


class SlowCounter:
    """Counts characters; a large text takes a while, as in a real tokenizer."""

    def __init__(self, seconds: float = COUNT_TAKES):
        self.seconds = seconds
        self.threads: list[bool] = []  # per large text: was it off the main thread?

    def __call__(self, text: str) -> int:
        if len(text) > OFF_LOOP_CHARS:
            self.threads.append(threading.current_thread() is not threading.main_thread())
            time.sleep(self.seconds)
        return len(text)


def large(number: int) -> dict:
    return answer(question_no=number, context_text=LARGE)


def numbers(tmp_path) -> list[int]:
    return [line["question_no"] for line in lines(tmp_path)]


# -- a text that cannot be counted -------------------------------------------


@pytest.mark.parametrize("broken", ["context", "recall"])
def test_a_text_that_cannot_be_counted_breaks_its_budget(tmp_path, broken):
    def counter(text):
        if text == "bad":
            raise TokenizerError("panic in the engine")
        return len(text)

    body = answer(
        context_text="bad" if broken == "context" else "ok",
        recall_texts=["ok", "bad"] if broken == "recall" else ["ok"],
    )
    _, [seen] = record(tmp_path, outcome(body), count_tokens=counter)
    [violation] = seen.violations
    assert (violation["budget"], violation["value"]) == (f"{broken}_tokens", None)
    assert violation["limit"] == (6000 if broken == "context" else 1500)
    assert violation["reason"] == (
        f"the {broken} text could not be counted: TokenizerError: panic in the engine"
    )
    [flagged] = lines(tmp_path, "budget_violations.ndjson")
    assert flagged["violations"] == [violation]
    assert lines(tmp_path)[0][f"{broken}_tokens"] is None


def test_uncounted_budgets_keep_the_order_of_the_budgets():
    broken = budget_violations(None, 3, None, 1, {"recall_tokens": "b", "context_tokens": "a"})
    assert [v["budget"] for v in broken] == ["context_tokens", "recall_calls", "recall_tokens"]


def test_without_a_counter_no_token_budget_is_flagged(tmp_path):
    _, [seen] = record(tmp_path, outcome(answer()))
    assert seen.violations == ()


# -- the Ollama comparison test without the model ----------------------------


def test_the_ollama_comparison_skips_without_the_model(tmp_path):
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-rs", "-q", "-p", "no:cacheprovider",
         "tests/test_tokens.py::test_counts_match_ollama_on_varied_texts"],
        cwd=ROOT,
        env={**os.environ, "OLLAMA_MODELS": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout
    assert "1 skipped" in done.stdout and "no local model file" in done.stdout


# -- counting off the event loop ---------------------------------------------


async def worst_gap(work) -> float:
    """The longest the event loop was held while ``work`` ran."""
    worst, last = 0.0, time.perf_counter()
    task = asyncio.ensure_future(work)
    while not task.done():
        await asyncio.sleep(0.001)
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
    await task
    return worst


def test_a_large_answer_is_counted_off_the_loop_and_keeps_its_place(tmp_path):
    counter = SlowCounter()
    seen = []
    recorder = Recorder("run-1", "A", tmp_path, counter, seen.append)

    async def run():
        began = time.perf_counter()
        recorder.on_outcome(outcome(large(1), question_no=1))
        recorder.on_outcome(outcome(answer(question_no=2), question_no=2))  # small, behind it
        recorder.on_outcome(outcome(result="timeout", question_no=3))
        recorder.on_outcome(outcome(large(4), question_no=4))
        recorder.on_outcome(outcome(large(1), question_no=1))  # ends twice
        assert time.perf_counter() - began < COUNT_TAKES / 2
        assert not seen and not lines(tmp_path)
        return await worst_gap(recorder.drain())

    gap = asyncio.run(run())
    assert gap < COUNT_TAKES / 2, gap
    assert counter.threads == [True, True]
    assert numbers(tmp_path) == [1, 2, 3, 4]
    assert [r.record["question_no"] for r in seen] == [1, 2, 3, 4]
    assert lines(tmp_path)[0]["context_tokens"] == len(LARGE)
    assert [line["question_no"] for line in lines(tmp_path, "contexts.ndjson")] == [1, 2, 4]


def test_a_small_answer_is_recorded_at_once(tmp_path):
    recorder = Recorder("run-1", "A", tmp_path, len)

    async def run():
        recorder.on_outcome(outcome(answer(context_text="x" * 100)))
        assert numbers(tmp_path) == [7]

    asyncio.run(run())


@pytest.mark.parametrize("started", [False, True])
def test_a_counting_task_that_is_cancelled_loses_no_line(tmp_path, started):
    recorder = Recorder("run-1", "A", tmp_path, SlowCounter(0.05))

    async def run():
        recorder.on_outcome(outcome(large(1), question_no=1))
        recorder.on_outcome(outcome(large(2), question_no=2))
        if started:
            await asyncio.sleep(0.01)
        recorder._worker.cancel()
        await recorder.drain()

    asyncio.run(run())
    assert numbers(tmp_path) == [1, 2]
    assert [line["context_tokens"] for line in lines(tmp_path)] == [len(LARGE)] * 2


class Phases(DispatchObserver):
    """What was on disk when each phase was announced."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.found: dict[Phase, int] = {}

    def on_phase(self, phase):
        self.found[phase] = len(lines(self.tmp_path))


def test_the_run_ends_only_once_every_line_is_written(tmp_path):
    async def run():
        async with serve(mock_arch.create_app(context_text=LARGE)) as url:
            clock = SimClock(speed=MAX_SPEED)
            recorder = Recorder("run-1", "A", tmp_path, SlowCounter(0.05))
            after = Phases(tmp_path)
            dispatcher = Dispatcher(clock, url, tmp_path, load_timeline(DATA), [recorder, after])
            task = asyncio.create_task(dispatcher.run())
            clock.play()
            await asyncio.wait_for(task, 30)
            return after

    after = asyncio.run(run())
    assert after.found[Phase.ENDED] == 20
    assert sorted(numbers(tmp_path)) == list(range(1, 21))
    times = [line["received_real_at"] for line in lines(tmp_path)]
    assert times == sorted(times)  # arrival order


@pytest.mark.parametrize("taken_off", [False, True])
def test_an_abandoned_run_still_records_what_had_ended(tmp_path, taken_off):
    ended = []

    class Ended(DispatchObserver):
        def on_outcome(self, outcome):
            ended.append(outcome.send.question_no)

    async def run():
        async with serve(mock_arch.create_app(context_text=LARGE)) as url:
            clock = SimClock(speed=MAX_SPEED)
            recorder = Recorder("run-1", "A", tmp_path, SlowCounter(0.05))
            dispatcher = Dispatcher(clock, url, tmp_path, load_timeline(DATA), [recorder, Ended()])
            task = asyncio.create_task(dispatcher.run())
            clock.play()
            await until(lambda: len(ended) >= 5, 30)
            before = len(lines(tmp_path))
            if taken_off:  # as a reset does, so that the page hears nothing more
                dispatcher.observers.clear()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return before

    before = asyncio.run(run())
    assert before < len(ended)  # some were still being counted
    assert numbers(tmp_path) == ended


def test_a_reset_during_counting_keeps_the_lines_and_tells_the_page_nothing(tmp_path):
    counter = SlowCounter(0.1)

    async def run():
        async with dashboard(tmp_path, {"context_text": LARGE}, count_tokens=counter) as (
            app, client, _
        ):  # fmt: skip
            async with following(client) as stream:
                await post(client, "speed", {"speed": "max"})
                run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                recorder = app.state.runs.dispatcher._followers[0]
                await until(lambda: len(recorder._seen) == 20, 30)
                told = len(stream.of("answer"))
                assert told < 20
                await post(client, "reset")
                written = len(log_lines(tmp_path / run_id, "answers.ndjson"))
                await until(lambda: stream.of("reset"))
                await asyncio.sleep(0.3)
                after = [name for name, _ in stream.messages]
                after = after[after.index("reset") + 1 :]
            async with following(client) as fresh:
                await asyncio.sleep(0.2)
                assert {name for name, _ in fresh.messages} == {"clock"}
            return written, set(after)

    written, after = asyncio.run(run())
    assert written == 20
    assert after <= {"clock"}
