"""The run controls and the live feed, over real HTTP with the mock architecture."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from backend import mock_arch
from backend.api import create_app
from backend.clock import ClockState
from backend.dispatcher import Phase
from backend.live import RunError
from backend.registry import ArchitectureConfig, Registry, Target
from tests.test_dispatcher import DATA, free_port, log_lines, serve, until


def mock_entry(url: str) -> ArchitectureConfig:
    return ArchitectureConfig(
        name="mock", label="Mock architecture (echo)", base_url=url, type="arch", mock=True
    )


class MockRegistry(Registry):
    """A registry holding only the mock."""

    def __init__(self, url: str = "http://127.0.0.1:8100", **options):
        super().__init__([mock_entry(url)], **options)


class Stream:
    """Collects the messages of one SSE connection."""

    def __init__(self):
        self.messages: list[tuple[str, dict]] = []

    async def read(self, client: httpx.AsyncClient):
        async with client.stream("GET", "/api/stream") as response:
            event = None
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    event = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    self.messages.append((event, json.loads(line.removeprefix("data: "))))

    def of(self, event: str) -> list[dict]:
        return [payload for name, payload in self.messages if name == event]


@asynccontextmanager
async def dashboard(tmp_path, mock_options=None, **options):
    async with serve(mock_arch.create_app(**(mock_options or {}))) as mock_url:
        app = create_app(
            data_dir=DATA, runs_dir=tmp_path, registry=MockRegistry(mock_url), **options
        )
        async with serve(app) as url:
            async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
                yield app, client, mock_url


@asynccontextmanager
async def following(client):
    stream = Stream()
    task = asyncio.create_task(stream.read(client))
    try:
        await until(lambda: stream.messages)
        yield stream
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def post(client, path, body=None, status=200):
    response = await client.post(f"/api/run/{path}", json=body)
    assert response.status_code == status, response.text
    return response.json()


def test_a_whole_run_through_the_api(tmp_path):
    async def run():
        async with dashboard(tmp_path) as (app, client, _):
            [listed] = (await client.get("/api/architectures")).json()
            assert (listed["name"], listed["state"], listed["mock"]) == ("mock", "live", True)
            async with following(client) as stream:
                await post(client, "speed", {"speed": "max"})
                state = await post(client, "start", {"architecture": "mock"})
                run_id = state["run"]["run_id"]
                assert "-mock-max" in run_id
                await until(lambda: any(r["phase"] == "ended" for r in stream.of("run")))
                await until(lambda: len(stream.of("answer")) == 20)
            # A client that connects afterwards is given the whole run.
            async with following(client) as late:
                await until(lambda: len(late.of("answer")) == 20 and len(late.of("sent")) == 140)
                assert late.messages[0][0] == "clock"
                assert late.of("run")[0]["phase"] == "ended"
            await post(client, "start", {"architecture": "mock"}, status=409)
            return run_id, stream

    run_id, stream = asyncio.run(run())
    assert len(stream.of("sent")) == 140 == len(log_lines(tmp_path / run_id))
    answers = stream.of("answer")
    assert sorted(a["question_no"] for a in answers) == list(range(1, 21))
    assert all(a["status"] == "answered" and a["result"] == "answer" for a in answers)
    assert all("context_text" not in a and "recall_texts" not in a for a in answers)
    assert stream.of("clock")[-1]["state"] == "finished"


def test_pause_resume_speed_and_reset(tmp_path):
    async def run():
        async with dashboard(tmp_path, {"question_delay": 30}) as (app, client, _):
            await post(client, "resume", status=409)
            await post(client, "speed", {"speed": 7}, status=422)
            await post(client, "start", {"architecture": "nope"}, status=404)
            async with following(client) as stream:
                await post(client, "speed", {"speed": 600})
                first = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                assert (await post(client, "pause"))["clock"]["state"] == "paused"
                assert (await post(client, "resume"))["clock"]["state"] == "running"
                # Run past the first question, which stays in flight.
                await post(client, "speed", {"speed": "max"})
                await until(lambda: any(r["phase"] == "waiting" for r in stream.of("run")))
                dispatcher = app.state.runs.dispatcher
                assert len(dispatcher._tasks) >= 20
                state = await post(client, "reset")
                assert state["run"] is None
                assert state["clock"] == {
                    "sim_time": "2026-12-03T21:00:00",
                    "state": "ready",
                    "speed": "max",
                    "reason": "tick",
                }
                assert not dispatcher._tasks and app.state.runs.dispatcher is None
                await until(lambda: stream.of("reset"))
                after_reset = len(stream.messages)
                await asyncio.sleep(0.2)
                assert {name for name, _ in stream.messages[after_reset:]} <= {"clock"}
            async with following(client) as fresh:
                await asyncio.sleep(0.2)
                assert {name for name, _ in fresh.messages} == {"clock"}
            await post(client, "speed", {"speed": 600})
            second = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
            assert second != first
            await post(client, "reset")

    asyncio.run(run())


def test_reset_in_the_middle_of_the_shift(tmp_path):
    async def run():
        async with dashboard(tmp_path) as (app, client, mock_url):
            await post(client, "speed", {"speed": 600})
            run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
            log = tmp_path / run_id / "sent.ndjson"
            await until(lambda: log.exists() and log.stat().st_size > 0)
            await post(client, "reset")
            size = log.stat().st_size
            await asyncio.sleep(0.7)
            assert log.stat().st_size == size

    asyncio.run(run())


def test_an_unreachable_architecture_refuses_the_run(tmp_path):
    async def run():
        app = create_app(
            data_dir=DATA,
            runs_dir=tmp_path,
            registry=MockRegistry(f"http://127.0.0.1:{free_port()}"),
        )
        async with serve(app) as url:
            async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
                body = await post(client, "start", {"architecture": "mock"}, status=502)
                assert "is down: cannot connect" in body["detail"]
                state = (await client.get("/api/run")).json()
                assert state["run"] is None and state["clock"]["state"] == "ready"

    asyncio.run(run())
    assert not list(tmp_path.iterdir())


def test_server_shutdown_abandons_the_run(tmp_path):
    async def run():
        async with dashboard(tmp_path, {"question_delay": 30}) as (app, client, _):
            await post(client, "speed", {"speed": "max"})
            await post(client, "start", {"architecture": "mock"})
            await until(lambda: app.state.runs.run["phase"] == "waiting")
            dispatcher = app.state.runs.dispatcher
        assert app.state.runs.dispatcher is None and not dispatcher._tasks

    asyncio.run(run())


class HeldRegistry(MockRegistry):
    """A registry whose preparation does not finish until the test lets it."""

    async def prepare(self, target, run_id):
        self.preparing.set()
        await self.release.wait()
        return await super().prepare(target, run_id)


@pytest.mark.parametrize("then_resume", [False, True])
def test_a_pause_during_start_is_not_lost(tmp_path, then_resume):
    async def run():
        async with serve(mock_arch.create_app()) as mock_url:
            registry = HeldRegistry(mock_url)
            registry.preparing, registry.release = asyncio.Event(), asyncio.Event()
            app = create_app(data_dir=DATA, runs_dir=tmp_path, registry=registry)
            async with serve(app) as url:
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
                    await post(client, "speed", {"speed": "max"})
                    starting = asyncio.create_task(post(client, "start", {"architecture": "mock"}))
                    await registry.preparing.wait()
                    controls = [asyncio.create_task(post(client, "pause"))]
                    await asyncio.sleep(0.2)  # let it reach the server
                    if then_resume:
                        controls.append(asyncio.create_task(post(client, "resume")))
                        await asyncio.sleep(0.2)
                    registry.release.set()
                    await asyncio.gather(starting, *controls)
                    dispatcher = app.state.runs.dispatcher
                    if then_resume:
                        await until(lambda: dispatcher.phase == Phase.ENDED)
                    else:
                        await asyncio.sleep(0.2)
                        assert app.state.clock.state == ClockState.PAUSED
                        assert dispatcher.last_seq == 0  # nothing slipped out first
                        await post(client, "resume")
                        await until(lambda: dispatcher.phase == Phase.ENDED)

    asyncio.run(run())


@pytest.mark.parametrize(
    "controls, state",
    [
        (["pause"], ClockState.PAUSED),
        (["pause", "resume"], ClockState.RUNNING),
        (["pause", "resume", "pause"], ClockState.PAUSED),
    ],
)
def test_a_pause_while_start_waits_for_the_lock_is_not_lost(tmp_path, controls, state):
    async def run():
        async with serve(mock_arch.create_app()) as mock_url:
            app = create_app(data_dir=DATA, runs_dir=tmp_path, registry=MockRegistry(mock_url))
            runs = app.state.runs
            runs.set_speed("max")

            async def start():
                await runs.start("mock")
                # Read before anything queued behind the start can run.
                return runs.clock.state, runs.dispatcher.last_seq

            await runs._lock.acquire()  # as if another control were still at work
            starting = asyncio.create_task(start())
            await asyncio.sleep(0)
            queued = [asyncio.create_task(getattr(runs, name)()) for name in controls]
            await asyncio.sleep(0)
            runs._lock.release()
            try:
                assert await starting == (state, 0)
                await asyncio.gather(*queued)
            finally:
                await runs.shutdown()

    asyncio.run(run())


def test_a_pause_from_before_a_start_does_not_hold_it(tmp_path):
    async def run():
        async with serve(mock_arch.create_app()) as mock_url:
            app = create_app(data_dir=DATA, runs_dir=tmp_path, registry=MockRegistry(mock_url))
            runs = app.state.runs
            await runs.pause()
            await runs.start("mock")
            try:
                assert runs.clock.state == ClockState.RUNNING
            finally:
                await runs.shutdown()

    asyncio.run(run())


@pytest.mark.parametrize("how", ["error", "cancel"])
def test_a_preparation_that_breaks_leaves_no_run_folder(tmp_path, how):
    class Breaking(MockRegistry):
        async def prepare(self, target, run_id):
            assert (tmp_path / run_id).is_dir()
            if how == "error":
                raise OSError("not a refusal")
            self.preparing.set()
            await asyncio.Event().wait()

    async def run():
        registry = Breaking()
        registry.preparing = asyncio.Event()
        controller = create_app(data_dir=DATA, runs_dir=tmp_path, registry=registry).state.runs
        starting = asyncio.create_task(controller.start("mock"))
        try:
            if how == "cancel":
                await registry.preparing.wait()
                starting.cancel()
            with pytest.raises(OSError if how == "error" else asyncio.CancelledError):
                await starting
            assert controller.run is None and controller.dispatcher is None
            assert controller.clock.state == ClockState.READY
            assert not controller._lock.locked()
        finally:
            await registry.aclose()

    asyncio.run(run())
    assert not list(tmp_path.iterdir())


class BadAddress(MockRegistry):
    """Accepts the run, then hands the dispatcher an address it cannot use."""

    def targets(self):
        return [Target("mock", "Mock", "http://127.0.0.1:not-a-port")]

    async def prepare(self, target, run_id):
        pass


def broken_factory(run_id, run_dir, target):
    (run_dir / "half-made.txt").write_text("left by an earlier observer")
    raise OSError("the observer could not be made")


@pytest.mark.parametrize("broken", ["observer factory", "dispatcher"])
def test_a_run_that_cannot_be_set_up_leaves_nothing_behind(tmp_path, broken, monkeypatch):
    clients = []

    class TrackedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            clients.append(self)

    async def run():
        options = (
            {"observer_factories": [broken_factory], "registry": MockRegistry()}
            if broken == "observer factory"
            else {"registry": BadAddress()}
        )
        if broken == "observer factory":

            async def accept(self, target, run_id):
                pass

            monkeypatch.setattr(MockRegistry, "prepare", accept)
        controller = create_app(data_dir=DATA, runs_dir=tmp_path, **options).state.runs
        monkeypatch.setattr(httpx, "AsyncClient", TrackedClient)
        with pytest.raises(RunError) as refused:
            await controller.start("mock")
        assert refused.value.status == 500 and "could not be set up" in str(refused.value)
        assert controller.run is None and controller.dispatcher is None
        assert controller.clock.state == ClockState.READY

    asyncio.run(run())
    assert not list(tmp_path.iterdir())
    assert all(client.is_closed for client in clients)
