"""Tests for D3, the architecture registry: real HTTP to small stand-in apps."""

import asyncio
import json
import shutil
import time
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse

from backend import mock_arch
from backend.api import create_app
from backend.clock import SHIFT_START, ClockState
from backend.dispatcher import DispatchObserver
from backend.registry import (
    ArchitectureConfig,
    ConfigError,
    Refused,
    Registry,
    load_architectures,
    parse_architectures,
)
from tests.test_dispatcher import DATA, ROOT, free_port, serve, until

GOOD = {"name": "A", "base_url": "http://127.0.0.1:8101", "type": "arch"}


def entry(name: str, url: str, **options) -> ArchitectureConfig:
    return ArchitectureConfig(name=name, base_url=url, type="arch", **options)


def fake(health=None, reset=None, health_delay=0.0, reset_delay=0.0):
    """An architecture with a scripted /health and /reset. ``calls`` lists what it got."""
    app = FastAPI()
    app.state.calls = []

    def answer(value):
        if isinstance(value, int):
            return JSONResponse({}, status_code=value)
        if isinstance(value, str):
            return PlainTextResponse(value)
        return JSONResponse(value)

    @app.get("/health")
    async def get_health():
        app.state.calls.append("health")
        await asyncio.sleep(health_delay)
        return answer({"name": "real", "version": "1", "ready": True} if health is None else health)

    @app.post("/reset")
    async def post_reset(body: dict):
        app.state.calls.append(f"reset {body['run_id']}")
        await asyncio.sleep(reset_delay)
        return answer({"ok": True} if reset is None else reset)

    return app


@asynccontextmanager
async def registry_of(*entries, **options):
    registry = Registry(entries, **options)
    try:
        yield registry
    finally:
        await registry.aclose()


# -- config.yaml ----------------------------------------------------------


def test_the_project_config_loads():
    architectures = load_architectures(ROOT / "config.yaml")
    assert [(a.name, a.type, a.mock) for a in architectures] == [
        ("A", "arch", False),
        ("B", "arch", False),
        ("C", "arch", False),
        ("full-history", "baseline", False),
        ("sliding-window", "baseline", False),
        ("mock", "arch", True),
    ]
    assert not any("localhost" in a.base_url for a in architectures)


@pytest.mark.parametrize(
    "written, used",
    [
        ("http://localhost:8101", "http://127.0.0.1:8101"),
        ("http://LocalHost:8101/", "http://127.0.0.1:8101"),
        ("http://localhost/memory/", "http://127.0.0.1/memory"),
        ("http://[::1]:8101", "http://[::1]:8101"),
        ("https://box.local:9000", "https://box.local:9000"),
    ],
)
def test_base_urls_are_normalised(written, used):
    assert ArchitectureConfig(**{**GOOD, "base_url": written}).base_url == used


@pytest.mark.parametrize(
    "change, message",
    [
        ({"type": "mock"}, "type"),
        ({"type": None}, "type"),
        ({"name": "a b"}, "name"),
        ({"name": "../up"}, "name"),
        ({"base_url": "127.0.0.1:8101"}, "base_url"),
        ({"base_url": "ftp://127.0.0.1"}, "base_url"),
        ({"base_url": "http://127.0.0.1:port"}, "base_url"),
        ({"base_url": "http://127.0.0.1:70000"}, "base_url"),
        ({"base_url": "http://127.0.0.1:0"}, "base_url"),
        ({"base_url": "http://u:p@127.0.0.1:1"}, "base_url"),
        ({"base_url": "http://127.0.0.1:1?x=1"}, "base_url"),
        ({"mock": "yes"}, "mock"),
        ({"url": "http://127.0.0.1:1"}, "url"),
    ],
)
def test_a_bad_entry_is_refused(change, message):
    with pytest.raises(ConfigError, match=f"architecture 1: .*{message}"):
        parse_architectures({"architectures": [{**GOOD, **change}]})


@pytest.mark.parametrize("missing", ["name", "base_url", "type"])
def test_a_missing_field_is_refused(missing):
    broken = {key: value for key, value in GOOD.items() if key != missing}
    with pytest.raises(ConfigError, match=missing):
        parse_architectures({"architectures": [broken]})


@pytest.mark.parametrize("config", [None, [], {}, {"architectures": []}, {"architectures": {}}])
def test_a_config_without_architectures_is_refused(config):
    with pytest.raises(ConfigError, match="at least one"):
        parse_architectures(config)


@pytest.mark.parametrize(
    "second, field",
    [
        ({"name": "a", "base_url": "http://127.0.0.1:2", "type": "arch"}, "name"),
        ({"name": "B", "base_url": "http://localhost:8101", "type": "arch"}, "base_url"),
    ],
)
def test_two_entries_cannot_share_a_name_or_address(second, field):
    with pytest.raises(ConfigError, match=f"two architectures have the {field}"):
        parse_architectures({"architectures": [GOOD, second]})


@pytest.mark.parametrize("content", [None, "architectures: [", "architectures: []"])
def test_an_unusable_file_is_refused_with_its_path(tmp_path, content):
    path = tmp_path / "config.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="config.yaml"):
        load_architectures(path)


def test_the_app_reads_the_config_named_in_the_environment(tmp_path, monkeypatch):
    path = tmp_path / "other.yaml"
    path.write_text(json.dumps({"architectures": [{**GOOD, "name": "Z"}]}), encoding="utf-8")
    monkeypatch.setenv("SHIFTMATE_CONFIG", str(path))
    registry = create_app().state.runs.registry
    try:
        assert [t.name for t in registry.targets()] == ["Z"]
    finally:
        asyncio.run(registry.aclose())


def test_a_mock_is_labelled_as_one():
    assert entry("A", "http://127.0.0.1:1", label="Architecture A").display_label == "Architecture A"
    assert entry("dev", "http://127.0.0.1:1", mock=True).display_label == "dev (mock)"


# -- health ---------------------------------------------------------------


def test_each_architecture_is_listed_live_or_down():
    cases = {
        "live": fake(),
        "http": fake(health=500),
        "text": fake(health="hello"),
        "partial": fake(health={"name": "x", "ready": True}),
        "unready": fake(health={"name": "x", "version": "2", "ready": False}),
        "hung": fake(health_delay=0.8),
        "posing": mock_arch.create_app(),
        "dev": mock_arch.create_app(),
    }

    async def run():
        async with serve_all(cases.values()) as urls:
            entries = [entry(n, u, mock=n == "dev") for n, u in zip(cases, urls)]
            entries.append(entry("absent", f"http://127.0.0.1:{free_port()}"))
            async with registry_of(*entries, health_timeout=0.4) as registry:
                # A refused connection takes about 2 s on Windows, past this limit.
                return {s["name"]: s for s in await registry.statuses()}

    listed = asyncio.run(run())
    assert {n for n, s in listed.items() if s["state"] == "live"} == {"live", "dev"}
    assert {s["state"] for s in listed.values()} == {"live", "down"}
    assert (listed["live"]["reported_name"], listed["live"]["version"]) == ("real", "1")
    assert listed["live"]["detail"] is None
    expected = {
        "http": "HTTP 500",
        "text": "JSON",
        "partial": "name and a version",
        "unready": "not ready",
        "hung": "no answer",
        "posing": "not marked mock",
        "absent": "",
    }
    for name, words in expected.items():
        assert words in listed[name]["detail"], listed[name]


def test_a_refused_connection_says_so():
    async def run():
        target = entry("A", f"http://127.0.0.1:{free_port()}")
        async with registry_of(target) as registry:
            return await registry.check(registry.targets()[0])

    health = asyncio.run(run())
    assert (health.state, health.detail) == ("down", "cannot connect")


def test_checks_run_side_by_side_and_overlapping_callers_share_them():
    apps = [fake(health_delay=0.5) for _ in range(4)]

    async def run():
        async with serve_all(apps) as urls:
            async with registry_of(*(entry(f"a{i}", u) for i, u in enumerate(urls))) as registry:
                began = time.perf_counter()
                first, second = await asyncio.gather(registry.statuses(), registry.statuses())
                took = time.perf_counter() - began
                shared = [list(app.state.calls) for app in apps]
                await registry.statuses()
                return took, first, second, shared

    took, first, second, shared = asyncio.run(run())
    assert took < 1.0
    assert first == second and all(s["state"] == "live" for s in first)
    assert shared == [["health"]] * 4
    assert all(app.state.calls == ["health"] * 2 for app in apps)  # no stale answer


def test_a_fresh_check_does_not_take_a_round_begun_before_it():
    """The recheck after a refused start must not be given what was seen before it."""
    app = fake(health_delay=0.3)

    async def run():
        async with serve(app) as url:
            registry = Registry([entry("A", url)])
            dashboard = create_app(registry=registry)
            async with serve(dashboard) as base:
                async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=10) as client:

                    async def ask(query=""):
                        response = await client.get(f"/api/architectures{query}")
                        response.raise_for_status()
                        return response.json()

                    earlier = asyncio.create_task(ask())
                    await until(lambda: len(app.state.calls) == 1)
                    # One joins the round under way; two need a later one, and share it.
                    await asyncio.gather(earlier, ask(), ask("?fresh=true"), ask("?fresh=true"))
                    assert app.state.calls == ["health"] * 2
                    await ask("?fresh=true")  # nothing under way: one round, at once
                    assert app.state.calls == ["health"] * 3

    asyncio.run(run())


def test_closing_during_a_fresh_check_starts_no_new_round():
    app = fake(health_delay=5)

    async def run():
        async with serve(app) as url:
            registry = Registry([entry("A", url)])
            earlier = asyncio.create_task(registry.statuses())
            await until(lambda: len(app.state.calls) == 1)
            waiting = asyncio.create_task(registry.statuses(fresh=True))
            await asyncio.sleep(0)
            await registry.aclose()
            results = await asyncio.gather(earlier, waiting, return_exceptions=True)
            assert all(isinstance(r, asyncio.CancelledError) for r in results)
            assert registry._checking is None and registry._client is None

    asyncio.run(run())


# -- prepare --------------------------------------------------------------


def prepare(app, **options):
    async def run():
        async with serve(app) as url:
            async with registry_of(entry("A", url), **options) as registry:
                return await registry.prepare(registry.targets()[0], "run-1")

    return asyncio.run(run())


def test_prepare_checks_health_then_resets():
    app = fake()
    assert prepare(app).state == "live"
    assert app.state.calls == ["health", "reset run-1"]


@pytest.mark.parametrize(
    "health", [503, {"name": "x", "version": "1", "ready": False}, "nonsense"]
)
def test_a_failed_health_check_refuses_without_resetting(health):
    app = fake(health=health)
    with pytest.raises(Refused, match="is down"):
        prepare(app)
    assert app.state.calls == ["health"]


@pytest.mark.parametrize(
    "options, words",
    [
        ({"reset": 500}, "HTTP 500"),
        ({"reset": {"ok": False}}, "ok"),
        ({"reset": "done"}, "ok"),
        ({"reset_delay": 0.8}, "no answer"),
    ],
)
def test_a_failed_reset_refuses(options, words):
    with pytest.raises(Refused, match=f"could not be reset: .*{words}"):
        prepare(fake(**options), reset_timeout=0.4)


# -- through the API ------------------------------------------------------


@asynccontextmanager
async def serve_all(apps):
    contexts = [serve(app) for app in apps]
    urls = []
    try:
        for context in contexts:
            urls.append(await context.__aenter__())
        yield urls
    finally:
        for context in contexts[: len(urls)]:
            await context.__aexit__(None, None, None)


@pytest.mark.parametrize(
    "app, words",
    [
        (None, "is down: cannot connect"),
        (fake(health=500), "is down: /health answered HTTP 500"),
        (fake(reset=500), "could not be reset: HTTP 500"),
    ],
)
def test_an_architecture_that_is_not_ready_blocks_the_run(tmp_path, app, words):
    async def run():
        async with serve_all([app] if app else []) as urls:
            url = urls[0] if urls else f"http://127.0.0.1:{free_port()}"
            dashboard = create_app(data_dir=DATA, runs_dir=tmp_path, registry=Registry([entry("A", url)]))
            async with serve(dashboard) as base:
                async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=30) as client:
                    response = await client.post("/api/run/start", json={"architecture": "A"})
                    assert response.status_code == 502, response.text
                    assert words in response.json()["detail"]
                    state = (await client.get("/api/run")).json()
                    assert state["run"] is None and state["clock"]["state"] == "ready"
                    assert dashboard.state.runs.dispatcher is None
                    assert dashboard.state.clock.state == ClockState.READY

    asyncio.run(run())
    assert not list(tmp_path.iterdir())


def test_health_checks_do_not_delay_sends(tmp_path):
    speed, count, gap = 600, 30, 60  # an event every 0.1 s for 3 s
    data = tmp_path / "data"
    data.mkdir()
    events = [
        {
            "author": "Asha",
            "timestamp": (SHIFT_START + timedelta(seconds=gap * n)).isoformat(),
            "text": f"event {n}",
        }
        for n in range(1, count + 1)
    ]
    (data / "shift_events.ndjson").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
    )
    (data / "employee_questions.ndjson").write_text("", encoding="utf-8")
    shutil.copy(DATA / "seed.sql", data / "seed.sql")  # no run starts without it
    sends = []

    class Times(DispatchObserver):
        def on_sent(self, send):
            sends.append(send.sent_perf)

    async def run():
        async with serve_all([mock_arch.create_app(), fake(health_delay=30)]) as (mock_url, hung):
            registry = Registry(
                [
                    entry("mock", mock_url, mock=True),
                    entry("hung", hung),
                    *(entry(f"absent{i}", f"http://127.0.0.1:{free_port()}") for i in range(4)),
                ],
                health_timeout=0.3,  # many rounds during the replay
            )
            dashboard = create_app(
                data_dir=data,
                runs_dir=tmp_path / "runs",
                registry=registry,
                observer_factories=[lambda *_: Times()],
            )
            async with serve(dashboard) as base:
                async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=30) as client:
                    rounds = 0

                    async def poll():
                        nonlocal rounds
                        while True:
                            (await client.get("/api/architectures")).raise_for_status()
                            rounds += 1

                    polling = asyncio.create_task(poll())
                    try:
                        await client.post("/api/run/speed", json={"speed": speed})
                        response = await client.post("/api/run/start", json={"architecture": "mock"})
                        assert response.status_code == 200, response.text
                        await until(lambda: len(sends) == count)
                    finally:
                        polling.cancel()
                        await asyncio.gather(polling, return_exceptions=True)
                    return rounds

    rounds = asyncio.run(run())
    late = [(at - sends[0]) - n * gap / speed for n, at in enumerate(sends)]
    print(f"{rounds} rounds of checks; send spacing error {min(late) * 1000:.1f} to {max(late) * 1000:.1f} ms")
    assert rounds >= 5
    assert max(abs(value) for value in late) <= 0.050
