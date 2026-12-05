"""D1: the simulation clock.

Simulated time is derived from an anchor, never accumulated sleep by sleep:

    sim_offset = anchor_offset + (perf_counter() - anchor_real) * speed

The anchor moves only on play, pause, speed change and reset, so late wake-ups
do not add up over a shift. ``time.perf_counter`` is used because on Windows
with Python 3.12 ``time.monotonic`` (and so ``loop.time``) only advances every
~15.6 ms.

Max speed: there is no waiting, so simulated time does not flow with real time.
It jumps to the target of each ``wait_until`` (and so of each item given out by
``release``). With nothing waiting it stands still; waiting for ``clock.end``
finishes the shift. Subscribers still get one tick per real second, but the
jumps themselves are not published, only changes of state or speed.

With several things pending at max speed, waits return in time order and the
clock never jumps past an earlier pending target. A ``release`` in progress is
pending on its next item, also while its consumer is busy with the last one.
It stops counting while the consuming task is itself waiting on the clock (so
waiting inside the loop body cannot deadlock), and once that task has ended or
the release is closed. Consequences: a release given up while its task carries
on must be closed (``contextlib.aclosing``) unless nothing references it any
more, and a loop body must not await a later clock target through another task.

The clock is not thread-safe: call it from the event loop thread only.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, TypeVar

SHIFT_START = datetime(2026, 12, 3, 21, 0, 0)
SHIFT_END = datetime(2026, 12, 4, 9, 0, 0)

MAX_SPEED = "max"
SPEEDS = (1, 10, 60, 120, 600, MAX_SPEED)
Speed = int | Literal["max"]

TICK_INTERVAL = 1.0

# An asyncio timer on Windows can overshoot by about two 15.6 ms periods, so a
# wait sleeps until this long before its deadline and then yields in a loop.
_SPIN_WINDOW = 0.035
# Longest single sleep. Bounds any disagreement between the event loop's timer
# and perf_counter over a long wait at low speed.
_MAX_SLEEP = 1.0

T = TypeVar("T")


class ClockState(StrEnum):
    READY = "ready"  # at the start of the shift, not yet played
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"  # reached the end of the shift


class ClockStateError(RuntimeError):
    """The control is not valid in the clock's current state."""


class ClockReset(Exception):
    """Raised in every wait and release that was in progress at a reset."""


@dataclass(frozen=True)
class ClockSnapshot:
    sim_time: datetime
    state: ClockState
    speed: Speed
    reason: Literal["initial", "tick", "state"]

    def to_dict(self) -> dict:
        return {
            "sim_time": self.sim_time.isoformat(timespec="seconds"),
            "state": self.state.value,
            "speed": self.speed,
            "reason": self.reason,
        }


class _Pending:
    """A target something is still to be given: a wait, or a release's next item."""

    def __init__(self, offset: float, on_owner_done: Callable[[object], None]) -> None:
        self.offset = offset  # simulated seconds after start
        self.owner: asyncio.Task | None = None  # the task that last waited for it
        # One callable each, so that detaching one leaves the others attached.
        self.on_owner_done = lambda task: on_owner_done(task)


def _check_speed(speed: Speed) -> Speed:
    if isinstance(speed, bool) or speed not in SPEEDS:
        raise ValueError(f"speed must be one of {SPEEDS}, got {speed!r}")
    return speed if speed == MAX_SPEED else int(speed)


class SimClock:
    def __init__(
        self,
        start: datetime = SHIFT_START,
        end: datetime = SHIFT_END,
        speed: Speed = 1,
    ) -> None:
        if end <= start:
            raise ValueError("end must be after start")
        self._start = start
        self._end = end
        self._duration = (end - start).total_seconds()
        self._speed = _check_speed(speed)
        self._state = ClockState.READY
        self._anchor_offset = 0.0  # simulated seconds after start
        self._anchor_real = 0.0  # perf_counter value; meaningful while running
        self._generation = 0  # number of resets
        self._version = 0  # number of changes of state or speed
        # Futures rather than an asyncio.Event, which would tie the clock to the
        # first event loop that waited on it. The dicts serve as ordered sets.
        self._sleepers: dict[asyncio.Future, None] = {}
        self._pending: dict[_Pending, None] = {}
        self._waiting: dict[asyncio.Task, _Pending] = {}  # tasks inside _wait

    # -- reading ---------------------------------------------------------

    @property
    def start(self) -> datetime:
        return self._start

    @property
    def end(self) -> datetime:
        return self._end

    @property
    def speed(self) -> Speed:
        return self._speed

    @property
    def state(self) -> ClockState:
        self._sync()
        return self._state

    def now(self) -> datetime:
        """Current simulated time, never past ``end``."""
        self._sync()
        return self._start + timedelta(seconds=self._offset())

    def snapshot(self, reason: Literal["initial", "tick", "state"] = "tick") -> ClockSnapshot:
        sim_time = self.now()
        return ClockSnapshot(sim_time, self._state, self._speed, reason)

    # -- controls --------------------------------------------------------

    def play(self) -> None:
        """Start from ready or paused. No effect if already running."""
        self._sync()
        if self._state == ClockState.RUNNING:
            return
        if self._state == ClockState.FINISHED:
            raise ClockStateError("the shift has finished; reset the clock first")
        self._anchor_real = time.perf_counter()
        self._state = ClockState.RUNNING
        self._notify()

    def pause(self) -> None:
        """Freeze simulated time. No effect unless running."""
        self._sync()
        if self._state != ClockState.RUNNING:
            return
        self._anchor_offset = self._offset()
        self._state = ClockState.PAUSED
        self._notify()

    def resume(self) -> None:
        """Continue after a pause. No effect if already running."""
        self._sync()
        if self._state == ClockState.RUNNING:
            return
        if self._state != ClockState.PAUSED:
            raise ClockStateError(f"cannot resume a clock that is {self._state.value}")
        self.play()

    def set_speed(self, speed: Speed) -> None:
        """Change speed in any state. Simulated time does not jump."""
        speed = _check_speed(speed)
        self._sync()
        if speed == self._speed:
            return
        if self._state == ClockState.RUNNING:
            offset = self._offset()
            self._anchor_real = time.perf_counter()
            self._anchor_offset = offset
        self._speed = speed
        self._notify()

    def reset(self) -> None:
        """Back to the start, ready, keeping the speed.

        Every ``wait_until`` and ``release`` in progress raises ``ClockReset``.
        """
        self._generation += 1
        self._pending.clear()
        self._anchor_offset = 0.0
        self._state = ClockState.READY
        self._notify()

    # -- waiting ---------------------------------------------------------

    async def wait_until(self, target: datetime) -> None:
        """Return once simulated time has reached ``target``, never before.

        Nothing returns while the clock is ready or paused, even if ``target``
        is already due. Always yields to the event loop at least once.
        """
        self._check_target(target)
        pending = self._new_pending(target)
        try:
            await self._wait(pending, self._generation)
        finally:
            self._drop(pending)

    def release(self, items: Iterable[T], when: Callable[[T], datetime]) -> AsyncIterator[T]:
        """Yield each item once simulated time reaches ``when(item)``.

        Items come out in time order; equal times keep the order given. Items
        that fall overdue while the consumer is busy come out without delay.
        Does not wait for ``end``: call ``wait_until(clock.end)`` for that.

        ``items`` is read and every target checked by this call, and a reset at
        any time after it makes the iterator raise ``ClockReset``.
        """
        timeline = sorted(((when(item), item) for item in items), key=lambda pair: pair[0])
        for target, _ in timeline:
            self._check_target(target)
        return self._release(timeline, self._generation)

    # -- subscribing -----------------------------------------------------

    async def subscribe(
        self, interval: float = TICK_INTERVAL, stop: Callable[[], bool] | None = None
    ) -> AsyncIterator[ClockSnapshot]:
        """Yield the clock's snapshot now, then every ``interval`` real seconds.

        Ticks continue in every state. A change of state or speed (including
        reaching the end) is also yielded at once, without shifting the tick
        schedule. A slow consumer misses ticks; it does not get them in a burst.
        Runs until the consumer stops iterating, or until ``stop()`` is true; call
        ``wake`` after making it true.
        """
        seen = self._version
        next_tick = time.perf_counter() + interval
        yield self.snapshot("initial")
        while not (stop and stop()):
            self._sync()
            real = time.perf_counter()
            if self._version != seen:
                seen = self._version
                yield self.snapshot("state")
            elif real >= next_tick:
                next_tick += interval * (int((real - next_tick) / interval) + 1)
                yield self.snapshot("tick")
            else:
                delay = next_tick - real
                if self._state == ClockState.RUNNING and self._speed != MAX_SPEED:
                    delay = min(delay, self._deadline(self._duration) - real)
                await self._sleep(delay)

    def wake(self) -> None:
        """Make every wait and subscription look again at once."""
        sleepers, self._sleepers = self._sleepers, {}
        for sleeper in sleepers:
            if not sleeper.done():
                sleeper.set_result(None)

    # -- internals -------------------------------------------------------

    def _check_target(self, target: datetime) -> None:
        if not self._start <= target <= self._end:
            raise ValueError(f"{target.isoformat()} is outside the shift")

    async def _release(
        self, timeline: list[tuple[datetime, T]], generation: int
    ) -> AsyncIterator[T]:
        if not timeline:
            return
        pending = self._new_pending(timeline[0][0])
        try:
            for index, (_, item) in enumerate(timeline):
                await self._wait(pending, generation)
                # Move on before handing out the item: while the consumer has
                # it, the next one is already pending.
                if index + 1 < len(timeline):
                    pending.offset = self._offset_of(timeline[index + 1][0])
                    self._wake_at_max_speed()
                else:
                    self._drop(pending)
                yield item
        finally:
            self._drop(pending)

    async def _wait(self, pending: _Pending, generation: int) -> None:
        if generation != self._generation:
            raise ClockReset()
        task = asyncio.current_task()
        if pending.owner is not task:
            if pending.owner is not None:
                pending.owner.remove_done_callback(pending.on_owner_done)
            pending.owner = task
            task.add_done_callback(pending.on_owner_done)
        self._pending[pending] = None
        self._waiting[task] = pending
        try:
            self._wake_at_max_speed()  # this task's other releases stop counting
            yielded = False
            while True:
                if generation != self._generation:
                    raise ClockReset()
                self._sync()
                if self._state in (ClockState.READY, ClockState.PAUSED):
                    await self._sleep(None)  # until the next change
                    continue
                max_speed = self._speed == MAX_SPEED
                running_at_max = max_speed and self._state == ClockState.RUNNING
                if running_at_max and self._held_back(pending):
                    yielded = False  # yield again once free
                    await self._sleep(None)
                    continue
                if self._state == ClockState.FINISHED or max_speed:
                    delay = 0.0
                else:
                    delay = self._deadline(pending.offset) - time.perf_counter()
                if delay > _SPIN_WINDOW:
                    await self._sleep(min(delay - _SPIN_WINDOW, _MAX_SLEEP))
                elif delay > 0 or not yielded:
                    # Close to the deadline, or due but not yet yielded to other
                    # tasks: yield, then check the state again.
                    yielded = True
                    await asyncio.sleep(0)
                else:
                    if running_at_max:
                        self._anchor_offset = max(self._anchor_offset, pending.offset)
                        self._sync()
                    return
        finally:
            del self._waiting[task]

    def _held_back(self, pending: _Pending) -> bool:
        """Whether something earlier than ``pending`` has yet to be given out."""
        for other in self._pending:
            if other.offset >= pending.offset or other.owner.done():
                continue
            # An owner busy waiting for something else cannot take this one yet.
            if self._waiting.get(other.owner, other) is other:
                return True
        return False

    def _new_pending(self, target: datetime) -> _Pending:
        return _Pending(self._offset_of(target), lambda _: self._wake_at_max_speed())

    def _drop(self, pending: _Pending) -> None:
        if pending.owner is not None:
            pending.owner.remove_done_callback(pending.on_owner_done)
        if pending in self._pending:
            del self._pending[pending]
            self._wake_at_max_speed()

    def _offset_of(self, target: datetime) -> float:
        return (target - self._start).total_seconds()

    def _wake_at_max_speed(self) -> None:
        """What is pending has changed, which only matters at max speed."""
        if self._speed == MAX_SPEED:
            self.wake()

    async def _sleep(self, delay: float | None) -> None:
        """Sleep for ``delay`` seconds, or less if woken."""
        sleeper = asyncio.get_running_loop().create_future()
        self._sleepers[sleeper] = None
        try:
            async with asyncio.timeout(delay):
                await sleeper
        except TimeoutError:
            pass
        finally:
            self._sleepers.pop(sleeper, None)

    def _deadline(self, offset: float) -> float:
        """perf_counter value at which a running, numeric-speed clock reaches ``offset``."""
        return self._anchor_real + (offset - self._anchor_offset) / self._speed

    def _offset(self) -> float:
        if self._state != ClockState.RUNNING or self._speed == MAX_SPEED:
            return self._anchor_offset
        elapsed = time.perf_counter() - self._anchor_real
        return min(self._duration, self._anchor_offset + elapsed * self._speed)

    def _sync(self) -> None:
        """Move a running clock to finished once it has reached the end."""
        if self._state != ClockState.RUNNING:
            return
        if self._speed == MAX_SPEED:
            reached = self._anchor_offset >= self._duration
        else:
            reached = time.perf_counter() >= self._deadline(self._duration)
        if reached:
            self._anchor_offset = self._duration
            self._state = ClockState.FINISHED
            self._notify()

    def _notify(self) -> None:
        self._version += 1
        self.wake()
