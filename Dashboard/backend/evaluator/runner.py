"""D7: evaluating a run, and doing so beside the server's event loop."""

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Coroutine, Sequence
from pathlib import Path

from backend.evaluator import report
from backend.evaluator.judge import (
    CACHE_FILE,
    EscalationContent,
    JudgeItem,
    JudgeSettings,
    OllamaJudge,
    VerdictCache,
    judge_all,
    judge_settings_from_config,
)
from backend.evaluator.loader import Dataset, Run, load_dataset, load_run
from backend.registry import ArchitectureConfig, load_architectures

log = logging.getLogger(__name__)

STOP_TIMEOUT = 5.0  # real seconds a shutdown waits for a cancelled evaluation


def judge_items(dataset: Dataset, run: Run) -> list[JudgeItem]:
    """The answers that need a verdict: those with a status.

    An escalated answer brings its escalation from ``escalation_requests.ndjson``.
    """
    escalations: dict[object, object] = {}
    for line in run.escalation_requests:
        escalations.setdefault(line.get("question_no"), line.get("escalation"))
    items = []
    for question in dataset.questions:
        line = run.answers.get(question.number)
        if line is None or line.get("status") is None:
            continue
        entry = dataset.key[question.number]
        items.append(
            JudgeItem(
                question.number,
                question.text,
                entry.expected_answer,
                entry.expected_action,
                line["status"],
                line.get("answer"),
                entry.superseded_values,
                EscalationContent.read(escalations.get(question.number))
                if line["status"] == "escalated"
                else None,
                entry.conflict_values,
            )
        )
    return items


async def evaluate_run(
    run_dir: Path,
    data_dir: Path,
    judge,
    architectures: Sequence[ArchitectureConfig] = (),
) -> dict:
    """Judge a run and write its report; the report. Raises ``EvaluationError``.

    The verdict cache is shared by the runs of one runs folder. Nothing but the
    cache is written until every answer has been dealt with.
    """
    dataset = load_dataset(data_dir)
    run = load_run(run_dir, dataset)
    cache = VerdictCache(Path(run_dir).resolve().parent / CACHE_FILE)
    judged = await judge_all(judge_items(dataset, run), judge, cache)
    return report.write(dataset, run, judged, architectures)


# Called with a run folder and the data folder; returns the evaluation to run.
Evaluator = Callable[[Path, Path], Coroutine]


class ConfiguredEvaluator:
    """The evaluator of one config.yaml. Raises ``JudgeConfigError`` if it cannot judge."""

    def __init__(self, config_path: Path) -> None:
        self.settings: JudgeSettings = judge_settings_from_config(config_path)
        self.architectures = load_architectures(config_path)

    async def __call__(self, run_dir: Path, data_dir: Path) -> dict:
        found = await evaluate_run(run_dir, data_dir, OllamaJudge(self.settings), self.architectures)
        judge = found["judge"]
        log.warning(
            "run %s evaluated: %d of %d answers judged, %d too long to judge; report in %s",
            found["run_id"],
            judge["judged"],
            judge["answers_to_judge"],
            len(judge["too_long_to_judge"]),
            Path(run_dir) / report.REPORT_MD,
        )
        return found


class Evaluation:
    """One evaluation in a thread of its own, with its own event loop.

    So the server's loop is never held up, and the evaluation can be cancelled
    in the middle of a call to the judge. The thread is a daemon: it cannot keep
    the process alive.
    """

    def __init__(self, run_id: str, make: Callable[[], Coroutine]) -> None:
        self.run_id = run_id
        self.failed: str | None = None  # why there is no report
        self._make = make
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._cancelled = False
        self._thread = threading.Thread(target=self._run, name=f"evaluate-{run_id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)

    async def wait(self, timeout: float | None = None) -> bool:
        """Until the thread is over; false if it still is not after ``timeout``."""
        until = None if timeout is None else time.monotonic() + timeout
        while self.running:
            if until is not None and time.monotonic() >= until:
                return False
            await asyncio.sleep(0.02)
        return True

    async def _main(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            self._loop, self._task = asyncio.get_running_loop(), asyncio.current_task()
        try:
            await self._make()
        finally:
            with self._lock:
                self._loop = None  # before it closes: cancel must not reach it any more

    def _run(self) -> None:
        again = f"evaluate it with: python -m backend.evaluator {self.run_id}"
        try:
            asyncio.run(self._main())
        except asyncio.CancelledError:
            self.failed = "interrupted"
            log.error("the evaluation of run %s was interrupted; %s", self.run_id, again)
        except Exception as error:
            self.failed = f"{type(error).__name__}: {error}"
            log.exception("run %s could not be evaluated; %s", self.run_id, again)
