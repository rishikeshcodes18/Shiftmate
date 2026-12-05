"""Tests for D2, the dispatcher: real HTTP to the mock architecture, on real time."""

import asyncio
import json
import math
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from backend import mock_arch
from backend.clock import MAX_SPEED, SHIFT_END, SHIFT_START, ClockReset, ClockState, SimClock
from backend.dispatcher import (
    Dispatcher,
    DispatchObserver,
    Item,
    NotAccepting,
    Phase,
    load_timeline,
    merge_timeline,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
LIMIT = 0.050  # allowed lateness in real seconds
ARRIVAL_MAX = 0.250  # worst single arrival at the mock; the 50 ms rule is on sending


def item(kind: str, line: int, seconds: float) -> Item:
    when = SHIFT_START + timedelta(seconds=seconds)
    return Item(kind, line, "Asha", when.isoformat(), when, f"{kind} {line}")


class Recorder(DispatchObserver):
    def __init__(self):
        self.sends, self.outcomes, self.failures, self.phases = [], [], [], []

    def on_sent(self, send):
        self.sends.append(send)

    def on_outcome(self, outcome):
        self.outcomes.append(outcome)

    def on_event_failed(self, send, error):
        self.failures.append((send, error))

    def on_phase(self, phase):
        self.phases.append(phase)


@asynccontextmanager
async def serve(app):
    """Serve ``app`` on a free port in this event loop; yields the base URL."""
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="critical", timeout_graceful_shutdown=1)
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await serving


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def mock_process(*options: str):
    """The mock architecture as its own process; yields the base URL."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "backend.mock_arch", "--port", str(port), *options], cwd=ROOT
    )
    url = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            deadline = time.monotonic() + 15
            while True:
                try:
                    if client.get(f"{url}/health").json()["ready"]:
                        break
                except httpx.HTTPError:
                    assert process.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
        yield url
    finally:
        process.kill()
        process.wait(timeout=5)


def received(url: str) -> list[dict]:
    return httpx.get(f"{url}/received", trust_env=False, timeout=5).json()["received"]


def log_lines(run_dir: Path, name: str = "sent.ndjson") -> list[dict]:
    return [json.loads(line) for line in (run_dir / name).read_text(encoding="utf-8").splitlines()]


def identity(line: dict) -> tuple[str, int]:
    return line["kind"], line["seq"] if line["kind"] == "event" else line["question_no"]


def expected_order(timeline) -> list[tuple[str, int]]:
    seq, order = 0, []
    for entry in timeline:
        if entry.kind == "event":
            seq += 1
            order.append(("event", seq))
        else:
            order.append(("question", entry.line))
    return order


async def play(dispatcher: Dispatcher) -> asyncio.Task:
    task = asyncio.create_task(dispatcher.run())
    dispatcher.clock.play()
    return task


async def until(condition, timeout: float = 10):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


# -- timeline -------------------------------------------------------------


def test_ties_put_events_first_then_file_order():
    events = [item("event", 1, 60), item("event", 2, 30), item("event", 3, 60)]
    questions = [item("question", 1, 60), item("question", 2, 30), item("question", 3, 10)]
    merged = [(i.kind, i.line) for i in merge_timeline(events[::-1], questions[::-1])]
    assert merged == [
        ("question", 3),
        ("event", 2),
        ("question", 2),
        ("event", 1),
        ("event", 3),
        ("question", 1),
    ]


def test_timeline_needs_only_the_two_replay_files(tmp_path):
    for name in ("shift_events.ndjson", "employee_questions.ndjson"):
        (tmp_path / name).write_bytes((DATA / name).read_bytes())
    timeline = load_timeline(tmp_path)
    assert sum(i.kind == "event" for i in timeline) == 120
    assert [i.line for i in timeline if i.kind == "question"] == list(range(1, 21))
    assert [i.time for i in timeline] == sorted(i.time for i in timeline)


def test_tied_items_are_sent_in_order_and_seq_follows_send_order(tmp_path):
    timeline = merge_timeline(
        [item("event", 1, 120), item("event", 2, 60), item("event", 3, 120)],
        [item("question", 1, 120), item("question", 2, 60)],
    )

    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app()) as url:
            dispatcher = Dispatcher(SimClock(speed=MAX_SPEED), url, tmp_path, timeline, [recorder])
            await (await play(dispatcher))
        return recorder

    recorder = asyncio.run(run())
    assert [(s.kind, s.seq, s.question_no, s.text) for s in recorder.sends] == [
        ("event", 1, None, "event 2"),
        ("question", None, 2, "question 2"),
        ("event", 2, None, "event 1"),
        ("event", 3, None, "event 3"),
        ("question", None, 1, "question 1"),
    ]
    lines = log_lines(tmp_path)
    assert [set(line) for line in lines] == [
        {"seq", "kind", "sim_time", "real_sent_at"} if line["kind"] == "event"
        else {"question_no", "kind", "sim_time", "real_sent_at"}
        for line in lines
    ]
    assert [line["sim_time"] for line in lines] == [s.timestamp for s in recorder.sends]


def test_the_dispatcher_loads_without_the_private_anyio_module():
    code = "import sys; sys.modules['anyio._backends._asyncio'] = None; import backend.dispatcher"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


# -- full dataset ----------------------------------------------------------


def test_max_speed_sends_the_whole_dataset_in_timeline_order(tmp_path, capsys):
    timeline = load_timeline(DATA)

    async def run(url):
        recorder = Recorder()
        clock = SimClock(speed=MAX_SPEED)
        dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
        began = time.perf_counter()
        await (await play(dispatcher))
        return dispatcher, recorder, time.perf_counter() - began

    with mock_process() as url:
        dispatcher, recorder, took = asyncio.run(run(url))
        arrivals = received(url)

    assert [identity(line) for line in log_lines(tmp_path)] == expected_order(timeline)
    assert recorder.phases == [Phase.DISPATCHING, Phase.WAITING, Phase.ENDED]
    assert dispatcher.clock.state == ClockState.FINISHED
    assert sorted(o.send.question_no for o in recorder.outcomes) == list(range(1, 21))
    assert {o.result for o in recorder.outcomes} == {"answer"}
    assert not recorder.failures and not (tmp_path / "send_errors.ndjson").exists()
    # Everything arrives exactly once; arrival order is not guaranteed.
    seqs = [a["number"] for a in arrivals if a["kind"] == "event"]
    assert sorted(seqs) == list(range(1, 121))
    overtaken = sum(a > b for a, b in zip(seqs, seqs[1:]))
    with capsys.disabled():
        print(f"\nmax speed: {took:.2f} s, adjacent event arrivals out of order: {overtaken}/119")


@pytest.mark.slow
def test_full_shift_at_600x_over_http_is_on_time(tmp_path, capsys):
    timeline = load_timeline(DATA)

    async def run(url):
        recorder = Recorder()
        clock = SimClock(speed=600)
        dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
        task = asyncio.create_task(dispatcher.run())
        await asyncio.sleep(0.05)
        assert not recorder.sends
        began = time.perf_counter()
        clock.play()
        await task
        return recorder, began, time.perf_counter()

    with mock_process("--question-delay", "1.5") as url:
        recorder, began, ended = asyncio.run(run(url))
        arrivals = received(url)

    assert [identity(line) for line in log_lines(tmp_path)] == expected_order(timeline)
    scheduled = {
        identity(s.log_line()): began + (i.time - SHIFT_START).total_seconds() / 600
        for s, i in zip(recorder.sends, timeline)
    }
    sent = [s.sent_perf - scheduled[identity(s.log_line())] for s in recorder.sends]
    arrived = [a["perf"] - scheduled[a["kind"], a["number"]] for a in arrivals]
    assert len(sent) == len(arrived) == 140
    seqs = [a["number"] for a in arrivals if a["kind"] == "event"]
    overtaken = sum(a > b for a, b in zip(seqs, seqs[1:]))  # order is not guaranteed
    arrived_p95 = sorted(arrived)[math.ceil(0.95 * len(arrived)) - 1]
    with capsys.disabled():
        print(
            f"\n600x: send lateness max {max(sent) * 1000:.2f} ms, "
            f"mean {sum(sent) / 140 * 1000:.2f} ms; arrival lateness at the mock "
            f"max {max(arrived) * 1000:.2f} ms, p95 {arrived_p95 * 1000:.2f} ms, "
            f"mean {sum(arrived) / 140 * 1000:.2f} ms; "
            f"adjacent event arrivals out of order: {overtaken}/119; "
            f"run ended after {ended - began:.2f} s"
        )
    assert min(sent) >= -0.001
    assert max(sent) <= LIMIT
    assert arrived_p95 <= LIMIT
    assert max(arrived) <= ARRIVAL_MAX
    assert len(recorder.outcomes) == 20
    assert ended - began >= 72.0


# -- a slow question -------------------------------------------------------


@pytest.mark.parametrize("delay", [2.5, pytest.param(30.0, marks=pytest.mark.slow)])
def test_a_slow_question_delays_no_later_event(tmp_path, delay, capsys):
    # At 600x: the question at 0.1 s, then an event every 0.1 s up to 2.0 s.
    timeline = merge_timeline(
        [item("event", n, 60 + 60 * n) for n in range(1, 20)], [item("question", 1, 60)]
    )

    class Timed(Recorder):
        def on_phase(self, phase):
            super().on_phase(phase)
            if phase == Phase.WAITING:
                self.reached_end = time.perf_counter()
                self.answered_by_then = len(self.outcomes)

    async def run(url):
        recorder = Timed()
        clock = SimClock(end=SHIFT_START + timedelta(seconds=1260), speed=600)
        dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
        task = asyncio.create_task(dispatcher.run())
        began = time.perf_counter()
        clock.play()
        await task
        return recorder, began, time.perf_counter() - began

    with mock_process("--slow-question", f"1={delay}") as url:
        recorder, began, took = asyncio.run(run(url))
        arrivals = received(url)

    events = [a for a in arrivals if a["kind"] == "event"]
    late = [a["perf"] - began - (a["number"] + 1) * 0.1 for a in events]
    # Every event is later than the question; event n is due (n + 1) * 0.1 s in.
    sends = [s for s in recorder.sends if s.kind == "event"]
    send_late = [s.sent_perf - began - (s.seq + 1) * 0.1 for s in sends]
    with capsys.disabled():
        print(
            f"\n{delay:g} s question: later events were sent at most "
            f"{max(send_late) * 1000:.2f} ms late and arrived at most {max(late) * 1000:.2f} ms late; "
            f"run ended after {took:.2f} s"
        )
    assert len(events) == len(sends) == 19
    assert recorder.sends[0].kind == "question"
    assert min(send_late) >= -0.001
    assert max(send_late) <= LIMIT
    assert max(late) <= ARRIVAL_MAX
    # The run reaches the end on time, then waits there for the answer.
    assert recorder.reached_end - began == pytest.approx(2.1, abs=LIMIT)
    assert recorder.answered_by_then == 0
    assert took >= delay - 0.001
    [outcome] = recorder.outcomes
    assert outcome.result == "answer"
    answered_at = outcome.send.sent_perf + outcome.round_trip_ms / 1000
    assert all(a["perf"] < answered_at for a in events)
    assert outcome.round_trip_ms >= delay * 1000 - 20
    assert outcome.body["answer"] == "Mock echo: question 1"


# -- the end of the shift, timeouts and failures ----------------------------


def test_the_run_waits_for_a_timeout_and_every_question_gets_one_outcome(tmp_path):
    timeline = merge_timeline([item("event", 1, 10)], [item("question", 1, 20), item("question", 2, 30)])

    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app(slow_questions={1: 20})) as url:
            dispatcher = Dispatcher(
                SimClock(speed=MAX_SPEED), url, tmp_path, timeline, [recorder], question_timeout=0.4
            )
            began = time.perf_counter()
            task = await play(dispatcher)
            await until(lambda: dispatcher.phase == Phase.WAITING)
            assert not task.done()
            await task
            return dispatcher, recorder, time.perf_counter() - began

    dispatcher, recorder, took = asyncio.run(run())
    assert dispatcher.phase == Phase.ENDED
    assert 0.4 <= took < 5
    results = {o.send.question_no: o for o in recorder.outcomes}
    assert len(recorder.outcomes) == 2
    assert results[1].result == "timeout" and results[1].body is None
    assert results[1].round_trip_ms == pytest.approx(400, abs=100)
    assert results[2].result == "answer"
    [error] = log_lines(tmp_path, "send_errors.ndjson")
    assert error["question_no"] == 1 and "no answer within 0.4 s" in error["error"]


@asynccontextmanager
async def closes_reused_connections():
    """An HTTP server that drops a connection when a second request arrives on it.

    This is what a client sees when it reuses a socket just as the server's
    keep-alive timeout closes it (uvicorn's is 5 s). Yields the base URL and
    the list of request paths that were answered.
    """
    answered: list[str] = []

    async def handle(reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(
                line.lower().split(b": ", 1) for line in head.split(b"\r\n")[1:] if line
            )
            await reader.readexactly(int(headers[b"content-length"]))
            answered.append(head.split()[1].decode())
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                b"content-length: 11\r\n\r\n" + b'{"ok":true}'
            )
            await writer.drain()
            await reader.read(1)  # the next request, or the client closing
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", answered


def test_a_connection_the_server_has_dropped_loses_no_send(tmp_path):
    # One at a time, 0.1 s apart at 600x, so a pooled connection would be reused.
    timeline = merge_timeline(
        [item("event", n, n * 60) for n in (1, 2, 4)], [item("question", 1, 180)]
    )

    async def run():
        recorder = Recorder()
        async with closes_reused_connections() as (url, answered):
            clock = SimClock(end=SHIFT_START + timedelta(seconds=300), speed=600)
            dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
            async with asyncio.timeout(20):
                await (await play(dispatcher))
        return recorder, answered

    recorder, answered = asyncio.run(run())
    assert not recorder.failures
    assert [o.result for o in recorder.outcomes] == ["answer"]
    assert answered == ["/event", "/event", "/question", "/event"]


def test_failed_sends_are_reported_and_do_not_stop_the_run(tmp_path):
    timeline = merge_timeline(
        [item("event", n, n * 10) for n in (1, 2, 3)], [item("question", 1, 15), item("question", 2, 35)]
    )

    async def run():
        recorder = Recorder()
        app = mock_arch.create_app(fail_events={2}, fail_questions={1})
        async with serve(app) as url:
            dispatcher = Dispatcher(SimClock(speed=MAX_SPEED), url, tmp_path, timeline, [recorder])
            await (await play(dispatcher))
        return dispatcher, recorder

    dispatcher, recorder = asyncio.run(run())
    assert dispatcher.phase == Phase.ENDED
    assert [send.seq for send, _ in recorder.failures] == [2]
    results = {o.send.question_no: o for o in recorder.outcomes}
    assert results[1].result == "error" and "500" in results[1].error
    assert results[2].result == "answer"
    assert len(log_lines(tmp_path)) == 5  # a failed send is not retried
    assert len(log_lines(tmp_path, "send_errors.ndjson")) == 2


def test_an_unreachable_architecture_ends_the_run_with_errors(tmp_path):
    timeline = merge_timeline([item("event", 1, 10)], [item("question", 1, 20)])

    async def run():
        recorder = Recorder()
        url = f"http://127.0.0.1:{free_port()}"
        dispatcher = Dispatcher(SimClock(speed=MAX_SPEED), url, tmp_path, timeline, [recorder])
        async with asyncio.timeout(20):
            await (await play(dispatcher))
        return dispatcher, recorder

    dispatcher, recorder = asyncio.run(run())
    assert dispatcher.phase == Phase.ENDED
    assert [o.result for o in recorder.outcomes] == ["error"]
    assert "ConnectError" in recorder.outcomes[0].error
    assert len(recorder.failures) == 1


def test_an_answer_that_is_not_an_object_is_an_error(tmp_path):
    app = FastAPI()
    app.post("/question", response_class=PlainTextResponse)(lambda: "hello")

    async def run():
        recorder = Recorder()
        async with serve(app) as url:
            dispatcher = Dispatcher(
                SimClock(speed=MAX_SPEED), url, tmp_path, [item("question", 1, 5)], [recorder]
            )
            await (await play(dispatcher))
        return recorder

    [outcome] = asyncio.run(run()).outcomes
    assert outcome.result == "error" and outcome.body is None


def test_a_broken_observer_does_not_disturb_the_run(tmp_path):
    class Broken(DispatchObserver):
        def on_sent(self, send):
            raise RuntimeError("broken")

    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app()) as url:
            dispatcher = Dispatcher(
                SimClock(speed=MAX_SPEED),
                url,
                tmp_path,
                [item("event", 1, 5), item("question", 1, 6)],
                [Broken(), recorder],
            )
            await (await play(dispatcher))
        return dispatcher, recorder

    dispatcher, recorder = asyncio.run(run())
    assert dispatcher.phase == Phase.ENDED and len(recorder.outcomes) == 1


# -- injected events (the D6 hook) ------------------------------------------


def test_an_injected_event_takes_the_next_seq(tmp_path):
    timeline = [item("event", 1, 60), item("event", 2, 600)]

    async def run(url):
        recorder = Recorder()
        clock = SimClock(speed=600)
        dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
        with pytest.raises(NotAccepting):
            dispatcher.inject_event("Deepa", "too early")
        task = await play(dispatcher)
        await until(lambda: len(recorder.sends) == 1)
        reply = dispatcher.inject_event("Deepa", "Use dock D2")
        await until(lambda: len(recorder.sends) == 3)
        clock.set_speed(MAX_SPEED)
        await task
        with pytest.raises(NotAccepting):
            dispatcher.inject_event("Deepa", "too late")
        return recorder, reply

    with mock_process() as url:
        recorder, reply = asyncio.run(run(url))
        arrivals = received(url)

    assert (reply.seq, reply.injected) == (2, True)
    assert SHIFT_START + timedelta(seconds=60) <= _time(reply.timestamp) < SHIFT_END
    assert [s.seq for s in recorder.sends] == [1, 2, 3]
    assert [line["seq"] for line in log_lines(tmp_path)] == [1, 2, 3]
    assert sorted(a["number"] for a in arrivals) == [1, 2, 3]


def _time(timestamp: str):
    return type(SHIFT_START).fromisoformat(timestamp)


# -- pause, reset and cancel -------------------------------------------------


def test_pause_holds_sends_and_resume_continues(tmp_path):
    timeline = [item("event", n, n * 120) for n in (1, 2, 3)]  # every 0.2 s at 600x

    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app()) as url:
            clock = SimClock(speed=600)
            dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
            task = await play(dispatcher)
            await until(lambda: len(recorder.sends) == 1)
            clock.pause()
            await asyncio.sleep(0.5)
            assert len(recorder.sends) == 1
            resumed = time.perf_counter()
            clock.resume()
            await until(lambda: len(recorder.sends) == 3)
            gap = recorder.sends[2].sent_perf - resumed
            clock.set_speed(MAX_SPEED)
            await task
        return gap

    assert asyncio.run(run()) == pytest.approx(0.4, abs=LIMIT)


@pytest.mark.parametrize("how", ["clock reset", "cancel"])
def test_abandoning_a_run_cancels_what_is_in_flight(tmp_path, how):
    timeline = merge_timeline([item("event", 1, 60), item("event", 2, 30000)], [item("question", 1, 60)])

    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app(slow_questions={1: 0.8})) as url:
            clock = SimClock(speed=600)
            dispatcher = Dispatcher(clock, url, tmp_path, timeline, [recorder])
            task = await play(dispatcher)
            await until(lambda: len(recorder.sends) == 2)
            if how == "cancel":
                task.cancel()
                expected = asyncio.CancelledError
            else:
                clock.reset()
                expected = ClockReset
            with pytest.raises(expected):
                await task
            assert dispatcher.phase == Phase.ABORTED
            assert not dispatcher._tasks
            await asyncio.sleep(1)  # past the mock's answer
        return recorder

    recorder = asyncio.run(run())
    assert not recorder.outcomes and len(log_lines(tmp_path)) == 2


def test_cancelling_while_waiting_at_the_end(tmp_path):
    async def run():
        recorder = Recorder()
        async with serve(mock_arch.create_app(question_delay=5)) as url:
            dispatcher = Dispatcher(
                SimClock(speed=MAX_SPEED), url, tmp_path, [item("question", 1, 5)], [recorder]
            )
            task = await play(dispatcher)
            await until(lambda: dispatcher.phase == Phase.WAITING)
            task.cancel()
            began = time.perf_counter()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert time.perf_counter() - began < 0.5
        return dispatcher, recorder

    dispatcher, recorder = asyncio.run(run())
    assert dispatcher.phase == Phase.ABORTED and not recorder.outcomes
