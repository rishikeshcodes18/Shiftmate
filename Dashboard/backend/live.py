"""The one live run behind the API: controls, and the feed that SSE clients follow.

Architectures come from the D3 registry (``backend.registry``), and answers reach
the page as the D4 recorder (``backend.recorder``) recorded them; escalated ones
become cards on the D6 desk (``backend.supervisor``), through which replies go
back. With a D5 tokenizer (``backend.tokens``), it is loaded before a run is set
up, and no run starts without it. With a D7 evaluator (``backend.evaluator``), a
run that ends normally is evaluated in a thread of its own, and no run starts
until that is over; an abandoned or failed run is not evaluated. Of an evaluation
the page is told only the run id and whether it is being judged, has its report
written or failed (``evaluation_state``): no score, verdict, reason or anything
else derived from the answer key. ``new_run_dir`` and ``target.json`` are stand-ins
until D9 owns run ids and meta.json.
"""

import asyncio
import json
import logging
import shutil
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from backend.clock import ClockReset, ClockState, SimClock, Speed
from backend.dispatcher import (
    QUESTION_TIMEOUT,
    Dispatcher,
    DispatchObserver,
    Phase,
    Send,
    load_timeline,
)
from backend.evaluator.runner import STOP_TIMEOUT, Evaluation, Evaluator
from backend.recorder import Recorded, Recorder, TokenCounter
from backend.registry import Refused, Registry, Target
from backend.supervisor import SEED_FILE, Directory, EscalationDesk, ReplyError, write_settings
from backend.tokens import OllamaTokenizer, TokenizerError

log = logging.getLogger(__name__)

class RunError(Exception):
    """A control that cannot be carried out; ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def new_run_dir(runs_dir: Path, architecture: str, speed: Speed) -> Path:
    """Create runs/<YYYYMMDD-HHMM-arch-speed>/, numbered if that name is taken."""
    base = f"{datetime.now():%Y%m%d-%H%M}-{architecture}-{speed}"
    runs_dir.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        path = runs_dir / (base if number == 1 else f"{base}-{number}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            number += 1


def write_target(run_dir: Path, target: Target) -> None:
    """``runs/<run_id>/target.json``: what the run was against, for the run report.

    D9 owns meta.json; until it exists this is where the ``mock`` flag is kept.
    """
    kept = {
        "architecture": target.name,
        "label": target.label,
        "type": target.type,
        "mock": target.mock,
    }
    (run_dir / "target.json").write_text(json.dumps(kept) + "\n", encoding="utf-8")


def sent_message(send: Send) -> dict:
    return {
        "kind": send.kind,
        "seq": send.seq,
        "question_no": send.question_no,
        "author": send.author,
        "sim_time": send.timestamp,
        "text": send.text,
        "injected": send.injected,
    }


def answer_message(recorded: Recorded) -> dict:
    """The recorded line, and what the page needs besides. Context and recall texts stay out."""
    return {
        **recorded.record,
        "result": recorded.result,
        "error": recorded.error,
        "notes": list(recorded.notes),
        "escalation": recorded.escalation,
        "saved": recorded.saved,
        "violations": list(recorded.violations),
    }


class _Feed(DispatchObserver):
    """Turns what the dispatcher reports into messages for the page."""

    def __init__(
        self, controller: "RunController", run: dict, recorder: Recorder, desk: EscalationDesk
    ) -> None:
        self.controller = controller
        self.run = run
        self.recorder = recorder
        self.desk = desk

    def on_sent(self, send: Send) -> None:
        self.controller.publish("sent", sent_message(send))

    def on_event_failed(self, send: Send, error: str) -> None:
        self.controller.publish("event_failed", {"seq": send.seq, "error": error})

    def on_phase(self, phase: Phase) -> None:
        # An abandoned run is announced by the "reset" message instead.
        if phase != Phase.ABORTED:
            self.run["phase"] = phase.value
            if phase == Phase.ENDED:
                unwritten = []
                if self.recorder.unsaved:
                    unwritten.append(
                        f"{self.recorder.unsaved} answers could not be written to answers.ndjson"
                    )
                if self.desk.unsaved:
                    unwritten.append(
                        f"{self.desk.unsaved} escalation lines could not be written to "
                        "escalations.ndjson"
                    )
                if unwritten:
                    self.run["error"] = ". ".join(unwritten)
            self.controller.publish_run()


class _Judging(DispatchObserver):
    """Starts the evaluation of a run the moment it has ended normally."""

    def __init__(self, controller: "RunController", run_dir: Path) -> None:
        self.controller = controller
        self.run_dir = run_dir

    def on_phase(self, phase: Phase) -> None:
        if phase == Phase.ENDED:
            self.controller.evaluate(self.run_dir)


ObserverFactory = Callable[[str, Path, Target], DispatchObserver]


class RunController:
    def __init__(
        self,
        clock: SimClock,
        data_dir: Path,
        runs_dir: Path,
        registry: Registry,
        question_timeout: float = QUESTION_TIMEOUT,
        observer_factories: Sequence[ObserverFactory] = (),
        count_tokens: TokenCounter | None = None,
        tokenizer: OllamaTokenizer | None = None,
        pause_on_escalation: bool = False,
        evaluator: Evaluator | None = None,
    ) -> None:
        self.pause_on_escalation = pause_on_escalation
        self.evaluator = evaluator  # D7's; None: runs are not evaluated here
        self.evaluation: Evaluation | None = None  # of the latest run that ended
        self._announcer: asyncio.Task | None = None  # tells the page when it is over
        self.desk: EscalationDesk | None = None  # the current run's
        self.clock = clock
        self.data_dir = data_dir
        self.runs_dir = runs_dir
        self.registry = registry
        self.question_timeout = question_timeout
        self.observer_factories = list(observer_factories)
        self.tokenizer = tokenizer  # D5's; it is also the counter
        self.count_tokens = tokenizer or count_tokens  # None: tokens are left null
        self.dispatcher: Dispatcher | None = None
        # run_id, architecture, label, mock, pause_on_escalation, phase, error
        self.run: dict | None = None
        self._task: asyncio.Task | None = None
        self._history: list[tuple[str, dict]] = []  # replayed to a new subscriber
        self._queues: set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()  # one start, reset, pause or resume at a time
        # Counted before the lock is taken, so that a start can tell whether a
        # pause was asked for after it was, and not taken back by a resume.
        self._pauses = 0  # pauses asked for so far
        self._resumed = 0  # the value of _pauses at the latest resume

    # -- feed ------------------------------------------------------------

    def attach(self, queue: asyncio.Queue) -> None:
        """Put the run so far into ``queue``, then every later message."""
        if self.run is not None:
            queue.put_nowait(("run", dict(self.run)))
            for message in self._history:
                queue.put_nowait(message)
        if (evaluation := self.evaluation_state()) is not None:
            queue.put_nowait(("evaluation", evaluation))  # a reset does not end it
        self._queues.add(queue)

    def detach(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def publish(self, event: str, payload: dict) -> None:
        self._history.append((event, payload))
        for queue in self._queues:
            queue.put_nowait((event, payload))

    def publish_answer(self, recorded: Recorded) -> None:
        """A recorded answer, or news of one already sent: its line has been written."""
        self._publish_latest("answer", answer_message(recorded))

    def publish_card(self, card: dict) -> None:
        """An escalation card as it now stands."""
        self._publish_latest("escalation", card)

    def _publish_latest(self, name: str, data: dict) -> None:
        """The history holds one message of a name per question, in its first
        place, so a new subscriber is told the latest.
        """
        message = (name, data)
        for index, (event, payload) in enumerate(self._history):
            if event == name and payload["question_no"] == data["question_no"]:
                self._history[index] = message
                break
        else:
            self._history.append(message)
        for queue in self._queues:
            queue.put_nowait(message)

    def publish_run(self) -> None:
        for queue in self._queues:
            queue.put_nowait(("run", dict(self.run)))

    def publish_evaluation(self) -> None:
        state = self.evaluation_state()
        for queue in self._queues:
            queue.put_nowait(("evaluation", state))

    # -- tokenizer -------------------------------------------------------

    async def load_tokenizer(self) -> None:
        """Raises ``TokenizerError``. Reads the model file off the event loop."""
        if self.tokenizer is not None and not self.tokenizer.loaded:
            await asyncio.to_thread(self.tokenizer.load)

    # -- evaluation ------------------------------------------------------

    def evaluate(self, run_dir: Path) -> None:
        """Start evaluating a run that has ended. Returns at once."""
        if self.evaluator is None:
            return
        evaluator = self.evaluator
        evaluation = Evaluation(run_dir.name, lambda: evaluator(run_dir, self.data_dir))
        self.evaluation = evaluation
        evaluation.start()
        self.publish_evaluation()
        self._announcer = asyncio.get_running_loop().create_task(self._announce(evaluation))

    def evaluation_state(self) -> dict | None:
        """All the page may know of the latest evaluation: never what it found."""
        evaluation = self.evaluation
        if evaluation is None:
            return None
        if evaluation.running:
            state = "judging"
        else:
            state = "report_written" if evaluation.failed is None else "failed"
        return {"run_id": evaluation.run_id, "state": state}

    async def _announce(self, evaluation: Evaluation) -> None:
        await evaluation.wait()
        if self.evaluation is evaluation:
            self.publish_evaluation()

    async def _stop_evaluation(self) -> None:
        evaluation = self.evaluation
        if evaluation is None or not evaluation.running:
            return
        evaluation.cancel()
        if not await evaluation.wait(STOP_TIMEOUT):
            log.error("the evaluation of run %s did not stop in time", evaluation.run_id)

    # -- controls --------------------------------------------------------

    def state(self) -> dict:
        return {
            "run": dict(self.run) if self.run else None,
            "clock": self.clock.snapshot().to_dict(),
            "evaluation": self.evaluation_state(),
        }

    async def start(self, architecture: str) -> None:
        pauses_before = self._pauses
        async with self._lock:
            if self.evaluation is not None and self.evaluation.running:
                raise RunError(
                    409,
                    f"the judge is still evaluating run {self.evaluation.run_id}. No run can "
                    "start until it has finished, because they share the GPU",
                )
            if self.run is not None or self.clock.state != ClockState.READY:
                raise RunError(409, "reset before starting another run")
            target = next((t for t in self.registry.targets() if t.name == architecture), None)
            if target is None:
                raise RunError(404, f"no architecture called {architecture!r} in config.yaml")
            try:
                # Before the clock starts, and before the architecture is reset.
                await self.load_tokenizer()
            except TokenizerError as error:
                raise RunError(
                    503, f"tokens cannot be counted, so no run was started: {error}"
                ) from error
            timeline = load_timeline(self.data_dir)
            try:
                # Who may reply to escalations. Before the architecture is reset.
                directory = Directory.load(self.data_dir / SEED_FILE)
            except Exception as error:
                raise RunError(
                    500, f"{SEED_FILE} cannot be read, so no run was started: {error}"
                ) from error
            run_dir = new_run_dir(self.runs_dir, target.name, self.clock.speed)
            try:
                await self.registry.prepare(target, run_dir.name)  # health, then reset
            except BaseException as error:  # a refusal, a bug or a cancellation
                # Made by this call, and nothing has been sent.
                shutil.rmtree(run_dir, ignore_errors=True)
                if isinstance(error, Refused):
                    raise RunError(502, str(error)) from error
                raise
            run = {
                "run_id": run_dir.name,
                "architecture": target.name,
                "label": target.label,
                "mock": target.mock,
                "pause_on_escalation": self.pause_on_escalation,
                "phase": Phase.READY.value,
                "error": None,
            }
            try:
                write_settings(
                    run_dir,
                    {"run_id": run_dir.name, "pause_on_escalation": self.pause_on_escalation},
                )
                write_target(run_dir, target)

                # An abandoned run's last answers are still recorded, and its
                # cards written, but the page hears nothing of it any more.
                def show_card(card: dict) -> None:
                    if self.run is run:
                        self.publish_card(card)

                desk = EscalationDesk(
                    run_dir.name,
                    run_dir,
                    self.clock,
                    directory,
                    self.pause_on_escalation,
                    show_card,
                )

                def recorded_answer(recorded: Recorded) -> None:
                    try:
                        if self.run is run:
                            self.publish_answer(recorded)
                    finally:
                        # Told whatever happens to the page: it may hold the clock.
                        desk.on_recorded(recorded)

                recorder = Recorder(
                    run_dir.name,
                    target.name,
                    run_dir,
                    self.count_tokens,
                    recorded_answer,
                    sim_now=self.clock.now,
                    on_escalated=desk.on_arrived,
                )
                # The recorder and desk first: at the end they write what is left
                # before the page hears that the run is over.
                # D7 after them, when everything it reads has been written.
                observers = [
                    recorder,
                    desk,
                    _Feed(self, run, recorder, desk),
                    _Judging(self, run_dir),
                    *(make(run_dir.name, run_dir, target) for make in self.observer_factories),
                ]
                # Opens its client last, so a failing constructor leaves none open.
                dispatcher = Dispatcher(
                    self.clock,
                    target.base_url,
                    run_dir,
                    timeline,
                    observers,
                    question_timeout=self.question_timeout,
                )
            except Exception as error:
                log.exception("the run %s could not be set up", run_dir.name)
                # Made by this call, and nothing has been sent: not an abandoned run.
                shutil.rmtree(run_dir, ignore_errors=True)
                raise RunError(
                    500, f"the run could not be set up: {type(error).__name__}: {error}"
                ) from error
            desk.inject = dispatcher.inject_event
            self.dispatcher = dispatcher
            self.desk = desk
            self.run = run
            self._task = asyncio.create_task(self.dispatcher.run())
            self._task.add_done_callback(self._finished)
            self.clock.play()
            if self._pauses > max(pauses_before, self._resumed):
                self.clock.pause()  # no await since play, so nothing has been sent
            self.publish_run()

    async def pause(self) -> None:
        self._pauses += 1
        async with self._lock:
            self.clock.pause()
            if self.desk is not None:
                self.desk.operator_paused()

    async def resume(self) -> None:
        self._resumed = self._pauses
        async with self._lock:
            if self.run is None:
                raise RunError(409, "there is no run to resume")
            self.clock.resume()
            if self.desk is not None:
                self.desk.operator_resumed()

    def reply(
        self, run_id: str, question_no: int, text: str, supervisor: str | None = None
    ) -> dict:
        """A supervisor's reply to an escalation card of the run ``run_id``.

        Takes no lock and awaits nothing: a reset takes the run away before its
        first await, so a reply is either sent in full or refused.
        """
        if self.run is None or self.desk is None or self.run["run_id"] != run_id:
            raise RunError(409, "that run is no longer here; the reply was not sent")
        try:
            return self.desk.reply(question_no, text, supervisor)
        except ReplyError as error:
            raise RunError(error.status, str(error)) from error

    def set_speed(self, speed: Speed) -> None:
        self.clock.set_speed(speed)

    async def reset(self) -> None:
        """Abandon the run, cancelling everything in flight, and rewind the clock."""
        async with self._lock:
            await self._abandon()
            self.clock.reset()
            self._history.clear()
            for queue in self._queues:
                queue.put_nowait(("reset", {}))

    async def shutdown(self) -> None:
        async with self._lock:
            await self._abandon()
            await self._stop_evaluation()
            if self._announcer is not None:
                self._announcer.cancel()  # for an evaluation that did not stop

    async def wait(self) -> None:
        """Until the current run's task is over (for tests)."""
        if self._task is not None:
            await asyncio.wait([self._task])

    async def _abandon(self) -> None:
        task, dispatcher, desk = self._task, self.dispatcher, self.desk
        self._task = self.dispatcher = self.desk = None
        self.run = None
        if dispatcher is not None:
            dispatcher.observers.clear()  # nothing from this run reaches the page again
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
        if dispatcher is not None:
            await dispatcher.aclose()  # for a task cancelled before it first ran
        if desk is not None:
            desk.close("run_abandoned")  # no effect on a run already over

    def _finished(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is None or isinstance(error, ClockReset) or task is not self._task:
            return
        log.error("the run failed", exc_info=error)
        self.clock.pause()
        self.run["phase"] = Phase.FAILED.value
        self.run["error"] = f"{type(error).__name__}: {error}"
        self.publish_run()
