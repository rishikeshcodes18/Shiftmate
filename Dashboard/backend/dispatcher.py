"""D2: the dispatcher.

Replays the shift into one architecture. Each item of the merged timeline is sent
when the simulation clock reaches its timestamp, as its own task, and nothing
ever waits for the architecture before sending the next one (golden rule 1).

Delivery order over HTTP
------------------------
Guaranteed: ``seq`` is assigned in send order; ``sent.ndjson`` lists dataset
items in timeline order; the request tasks are started in that same order.

NOT guaranteed: the order in which requests *arrive at or are processed by* the
architecture. Requests that are in flight together use separate connections, so
at ``max`` speed (or whenever a gap is shorter than a request takes) event
``n + 1`` can be handled before event ``n``, and a question before an event sent
ahead of it. Forcing arrival order would mean waiting for acknowledgements, which
golden rule 1 forbids. An architecture that cares must order by ``seq``.

Failed requests are never retried: a retry would arrive late and out of order.

Every request opens its own connection. A pooled one can be reused at the moment
the architecture's server closes it as idle (httpx and uvicorn both default to
5 s), and the request on it is then lost.

The dispatcher iterates the clock's release in its own task, inside
``contextlib.aclosing``, awaits nothing in the loop body, and waits for
``clock.end`` itself afterwards (see the notes in ``backend.clock``).
"""

import asyncio
import json
import logging
import time
from collections.abc import Iterable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

import httpx

from backend.clock import ClockReset, ClockState, SimClock

# httpx loads this only on its first request, which made the first send of a
# run tens of milliseconds late. Imported here to pay that cost at start-up.
# It is private to anyio (pinned in requirements.txt): without it only that
# head start is lost.
try:
    import anyio._backends._asyncio  # noqa: F401
except ImportError:
    pass

log = logging.getLogger(__name__)

# The only data files the dispatcher reads. The answer key is D7's alone.
EVENTS_FILE = "shift_events.ndjson"
QUESTIONS_FILE = "employee_questions.ndjson"

QUESTION_TIMEOUT = 60.0  # real seconds (D4)
EVENT_TIMEOUT = 60.0  # real seconds; only stops a hung /event from holding the run open

Kind = Literal["event", "question"]


@dataclass(frozen=True)
class Item:
    """One line of a dataset file."""

    kind: Kind
    line: int  # 1-based line number in its file; question_no for a question
    author: str
    timestamp: str  # as written in the file; sent on unchanged
    time: datetime
    text: str


def read_items(path: Path, kind: Kind) -> list[Item]:
    items = []
    with path.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            data = json.loads(line)
            items.append(
                Item(
                    kind,
                    number,
                    data["author"],
                    data["timestamp"],
                    datetime.fromisoformat(data["timestamp"]),
                    data["text"],
                )
            )
    return items


def merge_timeline(events: Iterable[Item], questions: Iterable[Item]) -> list[Item]:
    """One timeline by time; on a tie events come before questions, then file order."""
    return sorted(
        [*events, *questions],
        key=lambda item: (item.time, item.kind == "question", item.line),
    )


def load_timeline(data_dir: Path) -> list[Item]:
    return merge_timeline(
        read_items(data_dir / EVENTS_FILE, "event"),
        read_items(data_dir / QUESTIONS_FILE, "question"),
    )


@dataclass(frozen=True)
class Send:
    """One thing sent to the architecture."""

    kind: Kind
    seq: int | None  # events only
    question_no: int | None  # questions only
    author: str
    timestamp: str  # the item's own simulated time
    text: str
    real_sent_at: str
    sent_perf: float  # perf_counter at dispatch, for timing
    injected: bool = False  # true for a supervisor reply (D6)

    def body(self) -> dict:
        """The request body of the architecture contract."""
        number = (
            {"seq": self.seq} if self.kind == "event" else {"question_no": self.question_no}
        )
        return {**number, "author": self.author, "timestamp": self.timestamp, "text": self.text}

    def log_line(self) -> dict:
        """The line written to sent.ndjson."""
        number = (
            {"seq": self.seq} if self.kind == "event" else {"question_no": self.question_no}
        )
        return {
            **number,
            "kind": self.kind,
            "sim_time": self.timestamp,
            "real_sent_at": self.real_sent_at,
        }


@dataclass(frozen=True)
class QuestionOutcome:
    """How one question ended. Every question sent in a completed run gets one."""

    send: Send
    result: Literal["answer", "timeout", "error"]
    body: dict | None  # the answer object as returned, not validated (D4)
    error: str | None
    received_real_at: str  # when the answer, timeout or error happened
    round_trip_ms: float


class Phase(StrEnum):
    READY = "ready"  # not yet run
    DISPATCHING = "dispatching"  # the shift is being replayed (the clock may be paused)
    WAITING = "waiting"  # 09:00 reached, answers still pending
    ENDED = "ended"  # every question answered, timed out or failed
    ABORTED = "aborted"  # reset or cancelled
    FAILED = "failed"  # the dispatcher itself broke


class DispatchObserver:
    """Hook for whatever follows a run: the live feed, D4's recorder, D6's desk.

    Methods are called on the event loop and must not block. An exception is
    logged and does not disturb the run.
    """

    def on_sent(self, send: Send) -> None: ...

    def on_event_delivered(self, send: Send) -> None: ...

    def on_outcome(self, outcome: QuestionOutcome) -> None: ...

    def on_event_failed(self, send: Send, error: str) -> None: ...

    def on_phase(self, phase: Phase) -> None: ...

    async def drain(self) -> None:
        """Finish whatever is still being worked on for the questions that ended.

        Awaited before a run is said to have ended, failed or been abandoned,
        also for an observer since taken off ``Dispatcher.observers``.
        """


class NotAccepting(RuntimeError):
    """An event cannot be injected: the run is not replaying the shift."""


def _wall_clock() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def _describe(error: BaseException) -> str:
    lines = str(error).strip().splitlines()
    text = lines[0] if lines else ""  # httpx adds a help link on a second line
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


class Dispatcher:
    """One run against one architecture. Use once: ``await dispatcher.run()``.

    ``run`` only releases items while the clock runs; playing, pausing and speed
    are the caller's business. To abandon a run, cancel the task running it
    (a ``clock.reset`` also ends it, but not once 09:00 has been reached).
    """

    def __init__(
        self,
        clock: SimClock,
        base_url: str,
        run_dir: Path,
        timeline: Sequence[Item],
        observers: Sequence[DispatchObserver] = (),
        question_timeout: float = QUESTION_TIMEOUT,
        event_timeout: float = EVENT_TIMEOUT,
    ) -> None:
        self.clock = clock
        self.run_dir = Path(run_dir)
        self.timeline = list(timeline)
        self.observers = list(observers)
        self._followers = tuple(self.observers)  # drained even if taken off the list
        self._accepting = True  # false once the run is breaking off
        self.question_timeout = question_timeout
        self.event_timeout = event_timeout
        self.phase = Phase.READY
        self._seq = 0
        self._tasks: set[asyncio.Task] = set()
        self._log = None
        # Made here, not in run(): building a client takes long enough to make
        # the first item late if the clock were already running. No connection
        # limit, or slow questions would queue later events behind them. No
        # connection reuse (see the module docstring).
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=None,  # each request has its own overall deadline below
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0),
            trust_env=False,  # never through a proxy
        )

    @property
    def last_seq(self) -> int:
        return self._seq

    async def run(self) -> None:
        if self.phase != Phase.READY:
            raise RuntimeError("a dispatcher runs only once")
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self._log = (self.run_dir / "sent.ndjson").open("a", encoding="utf-8", newline="\n")
            self._set_phase(Phase.DISPATCHING)
            async with aclosing(self.clock.release(self.timeline, lambda item: item.time)) as due:
                async for item in due:
                    self._dispatch_item(item)
            await self.clock.wait_until(self.clock.end)
            self._set_phase(Phase.WAITING)
            while self._tasks:
                await asyncio.wait(self._tasks)
            await self._drain()
            self._set_phase(Phase.ENDED)
        except BaseException as error:
            # ClockReset and CancelledError mean the run was abandoned.
            broke = isinstance(error, Exception) and not isinstance(error, ClockReset)
            self._accepting = False
            try:
                await self._cancel_sends()  # no more questions can end
                await self._drain()
            finally:
                self._set_phase(Phase.FAILED if broke else Phase.ABORTED)
            raise
        finally:
            await self.aclose()

    def inject_event(self, author: str, text: str) -> Send:
        """Send an extra event now, taking the next ``seq`` (D6 supervisor replies).

        It carries the current simulated time. Refused once 09:00 is reached.
        """
        if (
            not self._accepting
            or self.phase != Phase.DISPATCHING
            or self.clock.state == ClockState.FINISHED
        ):
            raise NotAccepting("the run is not replaying the shift")
        timestamp = self.clock.now().isoformat(timespec="seconds")
        return self._send("event", None, author, timestamp, text, injected=True)

    async def aclose(self) -> None:
        """Cancel whatever is in flight and release the connections and the log."""
        try:
            await self._cancel_sends()
        finally:
            if self._log is not None:
                self._log.close()
                self._log = None
            await self._client.aclose()

    # -- internals -------------------------------------------------------

    async def _cancel_sends(self) -> None:
        tasks, self._tasks = list(self._tasks), set()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _drain(self) -> None:
        for observer in self._followers:
            try:
                await observer.drain()
            except Exception:
                log.exception("observer %r failed to finish", observer)

    def _dispatch_item(self, item: Item) -> None:
        question_no = item.line if item.kind == "question" else None
        self._send(item.kind, question_no, item.author, item.timestamp, item.text)

    def _send(
        self,
        kind: Kind,
        question_no: int | None,
        author: str,
        timestamp: str,
        text: str,
        injected: bool = False,
    ) -> Send:
        """Number, log and start sending one item. Never waits."""
        if kind == "event":
            self._seq += 1
        send = Send(
            kind,
            self._seq if kind == "event" else None,
            question_no,
            author,
            timestamp,
            text,
            _wall_clock(),
            time.perf_counter(),
            injected,
        )
        self._log.write(json.dumps(send.log_line()) + "\n")
        self._log.flush()
        self._notify("on_sent", send)
        deliver = self._deliver_event if kind == "event" else self._ask
        task = asyncio.create_task(deliver(send))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return send

    async def _deliver_event(self, send: Send) -> None:
        try:
            async with asyncio.timeout(self.event_timeout):
                response = await self._client.post("/event", json=send.body())
            response.raise_for_status()
        except Exception as error:
            message = _describe(error)
            log.warning("event seq %s was not delivered: %s", send.seq, message)
            self._record_error(send, message)
            self._notify("on_event_failed", send, message)
        else:
            self._notify("on_event_delivered", send)

    async def _ask(self, send: Send) -> None:
        result, body, message = "answer", None, None
        began = time.perf_counter()
        deadline = asyncio.timeout(self.question_timeout)
        try:
            async with deadline:
                response = await self._client.post("/question", json=send.body())
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                body = None
                raise ValueError("the answer is not a JSON object")
        except Exception as error:
            if deadline.expired():
                result, message = "timeout", f"no answer within {self.question_timeout:g} s"
            else:
                result, message = "error", _describe(error)
            log.warning("question %s: %s", send.question_no, message)
        round_trip_ms = (time.perf_counter() - began) * 1000
        if message is not None:
            self._record_error(send, message)
        outcome = QuestionOutcome(send, result, body, message, _wall_clock(), round_trip_ms)
        self._notify("on_outcome", outcome)

    def _record_error(self, send: Send, message: str) -> None:
        line = {**send.log_line(), "error": message, "real_failed_at": _wall_clock()}
        try:
            with (self.run_dir / "send_errors.ndjson").open(
                "a", encoding="utf-8", newline="\n"
            ) as errors:
                errors.write(json.dumps(line) + "\n")
        except OSError:
            log.exception("could not write send_errors.ndjson")

    def _set_phase(self, phase: Phase) -> None:
        self.phase = phase
        self._notify("on_phase", phase)

    def _notify(self, method: str, *args) -> None:
        for observer in self.observers:
            try:
                getattr(observer, method)(*args)
            except Exception:
                log.exception("observer %r failed in %s", observer, method)
