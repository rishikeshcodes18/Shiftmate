"""FastAPI app: run controls, and one SSE stream with the clock (D1) and the feed (D2).

Architectures come from config.yaml (``SHIFTMATE_CONFIG`` names another file). The
served app counts tokens with the answering model's tokenizer (``backend.tokens``),
loaded at start-up; while it cannot be loaded, no run starts.

``POST /api/run/escalations/{question_no}/reply`` with ``run_id``, ``text`` and,
where a warehouse has several, ``supervisor`` answers an escalation card (D6).
``pause_on_escalation`` is read from the same config.yaml.

The served app also evaluates every run that ends normally (D7), with the
``judge`` of config.yaml. While it does, ``start`` is refused with 409. Of an
evaluation only the run id and its state (judging, report_written or failed) are
served, in the run state and on the stream; nothing it found is.

``GET /api/architectures`` health-checks them all and lists each as live or down;
with ``?fresh=true`` the checks are ones begun after the request.

Stream messages: ``clock`` (once a second and on every change of state or speed),
``run``, ``sent``, ``answer``, ``escalation``, ``event_failed``, ``evaluation`` and
``reset``. A new client gets the current clock, then the current run, everything
sent and answered so far, every escalation card as it stands and the state of the
latest evaluation, which a reset does not clear.
"""

import asyncio
import json
import logging
import os
import signal
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from backend.clock import ClockStateError, SimClock
from backend.dispatcher import QUESTION_TIMEOUT
from backend.evaluator.runner import ConfiguredEvaluator, Evaluator
from backend.live import ObserverFactory, RunController, RunError
from backend.recorder import TokenCounter
from backend.registry import Registry
from backend.supervisor import pause_on_escalation_from_config
from backend.tokens import OllamaTokenizer, TokenizerError, tokenizer_from_config

ROOT = Path(__file__).resolve().parents[1]

log = logging.getLogger(__name__)

# The signals uvicorn shuts down on. SIGBREAK exists on Windows only.
_SHUTDOWN_SIGNALS = [
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)
]


@contextmanager
def _on_shutdown_signal(callback: Callable[[], None]) -> Iterator[None]:
    """Also run ``callback`` on the event loop when the server is signalled to stop.

    Uvicorn waits for open responses to end before it sends the lifespan shutdown
    event, so an endless stream has to hear of the shutdown earlier. It installs
    its signal handlers before application startup; each is wrapped here and
    still called. Does nothing outside the main thread, or for a signal that has
    no Python handler.
    """
    loop = asyncio.get_running_loop()
    installed = {}
    if threading.current_thread() is threading.main_thread():
        for number in _SHUTDOWN_SIGNALS:
            previous = signal.getsignal(number)
            if not callable(previous):
                continue

            def handler(signum, frame, previous=previous):
                loop.call_soon_threadsafe(callback)
                previous(signum, frame)

            signal.signal(number, handler)
            installed[number] = (handler, previous)
    try:
        yield
    finally:
        for number, (handler, previous) in installed.items():
            if signal.getsignal(number) is handler:
                signal.signal(number, previous)


class StartRequest(BaseModel):
    architecture: str


class SpeedRequest(BaseModel):
    speed: Any  # checked by the clock


class ReplyRequest(BaseModel):
    run_id: str  # so that a page left over from another run cannot reply
    text: str
    supervisor: str | None = None


def config_path() -> Path:
    return Path(os.environ.get("SHIFTMATE_CONFIG") or ROOT / "config.yaml")


def create_app(
    clock: SimClock | None = None,
    *,
    data_dir: Path = ROOT / "data",
    runs_dir: Path = ROOT / "runs",
    registry: Registry | None = None,
    question_timeout: float = QUESTION_TIMEOUT,
    observer_factories: Sequence[ObserverFactory] = (),
    count_tokens: TokenCounter | None = None,
    tokenizer: OllamaTokenizer | None = None,
    pause_on_escalation: bool = False,
    evaluator: Evaluator | None = None,
) -> FastAPI:
    def close_streams() -> None:
        app.state.closing = True
        app.state.clock.wake()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.closing = False
        with _on_shutdown_signal(close_streams):
            try:
                try:
                    await app.state.runs.load_tokenizer()
                except TokenizerError as error:  # said again by a refused start
                    log.error("runs cannot be started: %s", error)
                yield
            finally:
                try:
                    await app.state.runs.shutdown()
                finally:
                    await app.state.runs.registry.aclose()

    app = FastAPI(title="ShiftMate Evaluation Dashboard", lifespan=lifespan)
    app.state.clock = clock or SimClock()
    app.state.closing = False  # true once the server is shutting down
    if registry is None:
        # A config that cannot be used stops the server here, saying why.
        registry = Registry.from_file(config_path())
    runs = RunController(
        app.state.clock,
        data_dir,
        runs_dir,
        registry,
        question_timeout,
        observer_factories,
        count_tokens,
        tokenizer,
        pause_on_escalation,
        evaluator,
    )
    app.state.runs = runs

    @app.exception_handler(RunError)
    async def run_error(request: Request, error: RunError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.exception_handler(ClockStateError)
    async def clock_state_error(request: Request, error: ClockStateError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    # Every handler is async: the clock may only be touched on the event loop.

    @app.get("/api/architectures")
    async def architectures(fresh: bool = False) -> list[dict]:
        return await runs.registry.statuses(fresh)

    @app.get("/api/run")
    async def state() -> dict:
        return runs.state()

    @app.post("/api/run/start")
    async def start(request: StartRequest) -> dict:
        await runs.start(request.architecture)
        return runs.state()

    @app.post("/api/run/pause")
    async def pause() -> dict:
        await runs.pause()
        return runs.state()

    @app.post("/api/run/resume")
    async def resume() -> dict:
        await runs.resume()
        return runs.state()

    @app.post("/api/run/reset")
    async def reset() -> dict:
        await runs.reset()
        return runs.state()

    @app.post("/api/run/speed")
    async def speed(request: SpeedRequest) -> dict:
        try:
            runs.set_speed(request.speed)
        except ValueError as error:
            raise RunError(422, str(error)) from error
        return runs.state()

    @app.post("/api/run/escalations/{question_no}/reply")
    async def reply(question_no: int, request: ReplyRequest) -> dict:
        return runs.reply(request.run_id, question_no, request.text, request.supervisor)

    @app.get("/api/stream")
    async def stream() -> StreamingResponse:
        async def events() -> AsyncIterator[str]:
            queue: asyncio.Queue = asyncio.Queue()

            async def follow_clock() -> None:
                attached = False
                try:
                    async for snapshot in app.state.clock.subscribe(stop=lambda: app.state.closing):
                        queue.put_nowait(("clock", snapshot.to_dict()))
                        if not attached:
                            attached = True
                            runs.attach(queue)
                finally:
                    queue.put_nowait(None)

            clock_task = asyncio.create_task(follow_clock())
            try:
                while (message := await queue.get()) is not None:
                    event, payload = message
                    yield f"event: {event}\ndata: {json.dumps(payload)}\n\n"
            finally:
                runs.detach(queue)
                clock_task.cancel()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    return app


def _served_app() -> FastAPI:
    """The app uvicorn serves: all from one config.yaml, tokens counted, runs judged."""
    path = config_path()
    registry = Registry.from_file(path)  # first: it explains a bad file best
    return create_app(
        registry=registry,
        tokenizer=tokenizer_from_config(path),
        pause_on_escalation=pause_on_escalation_from_config(path),
        evaluator=ConfiguredEvaluator(path),  # refuses a judge that may not judge
    )


app = _served_app()
