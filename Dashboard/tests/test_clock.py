"""Tests for D1, the simulation clock. All of them run on real time."""

import asyncio
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backend.clock import (
    MAX_SPEED,
    SHIFT_END,
    SHIFT_START,
    ClockReset,
    ClockState,
    ClockStateError,
    SimClock,
)

DATA = Path(__file__).resolve().parents[1] / "data"
LIMIT = 0.050  # allowed lateness in real seconds
EARLY = 0.001  # float noise only: nothing may be released before its time


def at(seconds: float) -> datetime:
    return SHIFT_START + timedelta(seconds=seconds)


def dataset_items() -> list[tuple[datetime, str, int]]:
    items = []
    for kind, name in (("event", "shift_events.ndjson"), ("question", "employee_questions.ndjson")):
        lines = (DATA / name).read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            items.append((datetime.fromisoformat(json.loads(line)["timestamp"]), kind, number))
    return items


async def collect(clock: SimClock, items, when=lambda item: item):
    """Release items, returning (item, perf_counter at release, sim time at release)."""
    released = []
    async for item in clock.release(items, when):
        released.append((item, time.perf_counter(), clock.now()))
    return released


def test_defaults():
    clock = SimClock()
    assert clock.start == datetime(2026, 12, 3, 21, 0, 0) == SHIFT_START
    assert clock.end == datetime(2026, 12, 4, 9, 0, 0) == SHIFT_END
    assert clock.now() == SHIFT_START
    assert clock.state == ClockState.READY


@pytest.mark.slow
def test_full_shift_at_600x_releases_within_50ms(capsys):
    items = dataset_items()
    assert len(items) == 140

    async def run():
        clock = SimClock(speed=600)
        task = asyncio.create_task(collect(clock, items, when=lambda item: item[0]))
        await asyncio.sleep(0.05)
        assert not task.done()
        began = time.perf_counter()
        clock.play()
        released = await task
        await clock.wait_until(clock.end)
        return clock, began, released, time.perf_counter()

    clock, began, released, ended = asyncio.run(run())

    # Same order as a stable sort of the caller's list by time.
    assert [r[0] for r in released] == sorted(items, key=lambda item: item[0])
    lateness = []
    for item, real, sim in released:
        scheduled = began + (item[0] - SHIFT_START).total_seconds() / 600
        lateness.append(real - scheduled)
        assert sim >= item[0] - timedelta(seconds=EARLY * 600)
    end_lateness = ended - (began + 72.0)
    with capsys.disabled():
        print(
            f"\n600x full shift: {len(lateness)} items, lateness max {max(lateness) * 1000:.2f} ms, "
            f"mean {sum(lateness) / len(lateness) * 1000:.2f} ms, min {min(lateness) * 1000:.3f} ms, "
            f"end of shift {end_lateness * 1000:.2f} ms"
        )
    assert min(lateness) >= -EARLY
    assert max(lateness) <= LIMIT
    assert -EARLY <= end_lateness <= LIMIT
    assert clock.state == ClockState.FINISHED
    assert clock.now() == SHIFT_END


def test_ties_keep_caller_order_and_unsorted_input_is_ordered():
    items = [("c", 120), ("a", 60), ("d", 120), ("b", 60), ("z", 0), ("e", 120)]

    async def run():
        clock = SimClock(speed=600)
        clock.play()
        return await collect(clock, items, when=lambda item: at(item[1]))

    assert [r[0][0] for r in asyncio.run(run())] == ["z", "a", "b", "c", "d", "e"]


def test_slow_consumer_does_not_shift_later_deadlines():
    async def run():
        clock = SimClock(speed=600)
        began = time.perf_counter()
        clock.play()
        seen = []
        async for item in clock.release([60, 120, 480], at):
            seen.append(time.perf_counter() - began)
            if item == 60:
                await asyncio.sleep(0.3)  # item 120 falls overdue meanwhile
        return seen

    first, second, third = asyncio.run(run())
    assert 0.1 - EARLY <= first <= 0.1 + LIMIT
    assert second < first + 0.3 + LIMIT
    assert 0.8 - EARLY <= third <= 0.8 + LIMIT


def test_nothing_is_released_before_play_even_if_due():
    async def run():
        clock = SimClock(speed=600)
        task = asyncio.create_task(clock.wait_until(SHIFT_START))
        await asyncio.sleep(0.1)
        waiting = not task.done()
        clock.play()
        await asyncio.wait_for(task, 0.5)
        return waiting

    assert asyncio.run(run())


def test_pause_and_resume_during_a_wait():
    async def run():
        clock = SimClock(speed=600)
        began = time.perf_counter()
        clock.play()
        task = asyncio.create_task(clock.wait_until(at(240)))  # 0.4 s of running time
        await asyncio.sleep(0.1)
        clock.pause()
        paused_at = time.perf_counter()
        frozen = clock.now()
        await asyncio.sleep(0.5)  # well past the original deadline
        assert not task.done()
        assert clock.now() == frozen
        assert clock.state == ClockState.PAUSED
        paused_for = time.perf_counter() - paused_at
        clock.resume()
        await task
        return time.perf_counter() - began, paused_for

    total, paused_for = asyncio.run(run())
    assert -EARLY <= total - paused_for - 0.4 <= LIMIT


def test_pause_close_to_the_deadline_holds_the_item():
    async def run():
        clock = SimClock(speed=600)
        clock.play()
        task = asyncio.create_task(clock.wait_until(at(60)))  # 0.1 s
        await asyncio.sleep(0)
        while clock.now() < at(50):  # inside the final yielding loop
            await asyncio.sleep(0)
        clock.pause()
        await asyncio.sleep(0.1)
        held = not task.done()
        clock.resume()
        await asyncio.wait_for(task, 0.5)
        return held

    assert asyncio.run(run())


@pytest.mark.parametrize(
    "first, second, target, switch_after",
    [
        (60, 600, 600, 0.2),  # speed up: 12 sim s done, 588 left at 600x
        (600, 120, 300, 0.2),  # slow down: 120 sim s done, 180 left at 120x
        (1, 600, 300, 0.2),  # a long sleep is cut short
    ],
)
def test_speed_change_during_a_wait(first, second, target, switch_after):
    async def run():
        clock = SimClock(speed=first)
        began = time.perf_counter()
        clock.play()
        task = asyncio.create_task(clock.wait_until(at(target)))
        await asyncio.sleep(switch_after)
        before = clock.now()
        switched = time.perf_counter()
        clock.set_speed(second)
        after = clock.now()
        await task
        return switched - began, time.perf_counter() - switched, before, after

    ran, rest, before, after = asyncio.run(run())
    assert timedelta(0) <= after - before <= timedelta(seconds=0.01 * max(first, second))
    expected_rest = (target - ran * first) / second
    assert abs(rest - expected_rest) <= LIMIT


def test_speed_change_while_paused_keeps_sim_time():
    async def run():
        clock = SimClock(speed=600)
        clock.play()
        await asyncio.sleep(0.1)
        clock.pause()
        frozen = clock.now()
        clock.set_speed(60)
        assert clock.now() == frozen
        assert clock.state == ClockState.PAUSED
        began = time.perf_counter()
        clock.resume()
        await clock.wait_until(frozen + timedelta(seconds=12))
        return time.perf_counter() - began

    assert -EARLY <= asyncio.run(run()) - 0.2 <= LIMIT


@pytest.mark.parametrize("bad", [0, -1, 2, 1000, "fast", None, True])
def test_unknown_speeds_are_rejected(bad):
    with pytest.raises(ValueError):
        SimClock(speed=bad)
    with pytest.raises(ValueError):
        SimClock().set_speed(bad)


@pytest.mark.parametrize("pause_first", [False, True])
def test_reset_during_a_wait(pause_first):
    async def run():
        clock = SimClock(speed=600)
        clock.play()
        waiter = asyncio.create_task(clock.wait_until(clock.end))
        releaser = asyncio.create_task(collect(clock, [at(30), clock.end]))
        await asyncio.sleep(0.15)
        if pause_first:
            clock.pause()
        clock.reset()
        for task in (waiter, releaser):
            with pytest.raises(ClockReset):
                await asyncio.wait_for(task, 0.5)
        assert clock.state == ClockState.READY
        assert clock.now() == SHIFT_START
        assert clock.speed == 600
        # The clock works again after a reset.
        clock.play()
        await asyncio.wait_for(clock.wait_until(at(30)), 0.5)

    asyncio.run(run())


def test_reset_while_the_consumer_is_between_items():
    async def run():
        clock = SimClock(speed=600)
        clock.play()
        stream = clock.release([SHIFT_START, at(30)], lambda item: item)
        await anext(stream)
        clock.reset()
        clock.play()
        with pytest.raises(ClockReset):
            await anext(stream)

    asyncio.run(run())


def test_cancelling_a_wait():
    async def run():
        clock = SimClock()
        clock.play()
        task = asyncio.create_task(clock.wait_until(clock.end))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_end_of_shift():
    async def run():
        clock = SimClock(end=at(120), speed=600)
        clock.play()
        await clock.wait_until(clock.end)
        assert clock.state == ClockState.FINISHED
        await asyncio.sleep(0.05)
        assert clock.now() == clock.end
        clock.pause()  # no effect
        assert clock.state == ClockState.FINISHED
        with pytest.raises(ClockStateError):
            clock.play()
        with pytest.raises(ClockStateError):
            clock.resume()
        await asyncio.wait_for(clock.wait_until(at(60)), 0.5)
        clock.reset()
        assert clock.state == ClockState.READY

    asyncio.run(run())


def test_end_is_reached_with_nothing_waiting():
    async def run():
        clock = SimClock(end=at(60), speed=600)
        clock.play()
        await asyncio.sleep(0.2)
        assert clock.now() == clock.end
        assert clock.state == ClockState.FINISHED

    asyncio.run(run())


def test_resume_needs_a_pause():
    with pytest.raises(ClockStateError):
        SimClock().resume()


def test_targets_outside_the_shift_are_rejected():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        for target in (SHIFT_START - timedelta(seconds=1), SHIFT_END + timedelta(seconds=1)):
            with pytest.raises(ValueError):
                await clock.wait_until(target)
            with pytest.raises(ValueError):
                await anext(clock.release([SHIFT_START, target], lambda item: item))

    asyncio.run(run())


def test_max_speed_releases_the_whole_shift_without_waiting():
    items = dataset_items()

    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        await asyncio.sleep(0.05)
        assert clock.now() == SHIFT_START  # nothing waiting, so it stands still
        began = time.perf_counter()
        released = await collect(clock, items, when=lambda item: item[0])
        assert clock.state == ClockState.RUNNING
        await clock.wait_until(clock.end)
        return clock, released, time.perf_counter() - began

    clock, released, took = asyncio.run(run())
    assert [r[0] for r in released] == sorted(items, key=lambda item: item[0])
    assert all(sim == item[0] for item, _, sim in released)
    assert took < 1.0
    assert clock.state == ClockState.FINISHED
    assert clock.now() == SHIFT_END


def test_max_speed_lets_other_tasks_run_and_can_be_paused():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        sent = []

        async def send(number):
            sent.append(number)
            if number == 2:
                clock.pause()

        async def dispatch():
            tasks = []
            async for number in clock.release(range(6), lambda n: at(n * 60)):
                tasks.append(asyncio.create_task(send(number)))
            await asyncio.gather(*tasks)

        task = asyncio.create_task(dispatch())
        await asyncio.sleep(0.1)
        assert not task.done()
        assert len(sent) < 6
        clock.resume()
        await asyncio.wait_for(task, 0.5)
        assert sent == list(range(6))

    asyncio.run(run())


def test_switching_to_and_from_max_speed():
    async def run():
        clock = SimClock()
        clock.play()
        task = asyncio.create_task(clock.wait_until(at(3600)))
        await asyncio.sleep(0.05)
        clock.set_speed(MAX_SPEED)
        await asyncio.wait_for(task, 0.5)
        assert clock.now() == at(3600)
        clock.set_speed(600)
        began = time.perf_counter()
        await clock.wait_until(at(3660))
        assert -EARLY <= time.perf_counter() - began - 0.1 <= LIMIT

    asyncio.run(run())


def test_ticks_once_per_real_second():
    async def run():
        clock = SimClock(speed=600)
        clock.play()
        seen = []
        async for snapshot in clock.subscribe():
            seen.append((snapshot, time.perf_counter()))
            if len(seen) == 4:
                return seen

    seen = asyncio.run(run())
    assert [s.reason for s, _ in seen] == ["initial", "tick", "tick", "tick"]
    first = seen[0][1]
    for number, (snapshot, real) in enumerate(seen):
        assert abs(real - first - number) <= LIMIT
        assert abs((snapshot.sim_time - SHIFT_START).total_seconds() - number * 600) <= 600 * LIMIT


def test_subscriber_sees_changes_at_once_and_keeps_its_tick_schedule():
    async def run():
        clock = SimClock(end=at(150), speed=600)
        seen = []

        async def watch():
            async for snapshot in clock.subscribe(interval=0.4):
                seen.append((snapshot, time.perf_counter()))
                if len([s for s, _ in seen if s.reason == "tick"]) == 2:
                    return

        began = time.perf_counter()
        task = asyncio.create_task(watch())
        await asyncio.sleep(0.1)
        clock.play()  # reaches the end 0.25 s later
        await asyncio.wait_for(task, 2)
        return began, seen

    began, seen = asyncio.run(run())
    assert [(s.reason, s.state) for s, _ in seen] == [
        ("initial", ClockState.READY),
        ("state", ClockState.RUNNING),
        ("state", ClockState.FINISHED),
        ("tick", ClockState.FINISHED),
        ("tick", ClockState.FINISHED),
    ]
    for index, expected in ((1, 0.1), (2, 0.35), (3, 0.4), (4, 0.8)):
        assert abs(seen[index][1] - began - expected) <= LIMIT


def test_slow_subscriber_gets_no_burst_of_ticks():
    async def run():
        clock = SimClock()
        stream = clock.subscribe(interval=0.1)
        await anext(stream)
        await asyncio.sleep(0.55)
        began = time.perf_counter()
        await anext(stream)  # the one overdue tick
        first = time.perf_counter() - began
        await anext(stream)
        second = time.perf_counter() - began
        await stream.aclose()
        return first, second

    first, second = asyncio.run(run())
    assert first < 0.02
    assert 0.02 <= second <= 0.1 + LIMIT


# -- max speed with several things pending ----------------------------------


@pytest.mark.parametrize("end_first", [False, True])
@pytest.mark.parametrize("busy", [0.0, 0.005])
def test_max_speed_wait_for_end_does_not_jump_over_a_release(end_first, busy):
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        seen = []

        async def dispatch():
            async for n in clock.release(range(1, 6), lambda n: at(n * 60)):
                seen.append((n, clock.now()))
                await asyncio.sleep(busy)  # the next item is still pending

        async def finish():
            await clock.wait_until(clock.end)
            seen.append(("end", clock.now()))

        jobs = [finish(), dispatch()] if end_first else [dispatch(), finish()]
        async with asyncio.timeout(2):
            await asyncio.gather(*jobs)
        return seen

    seen = asyncio.run(run())
    # "end" may only come once the last item has been given out.
    assert seen == [(n, at(n * 60)) for n in range(1, 6)] + [("end", SHIFT_END)]


def test_max_speed_waiters_resume_in_time_order():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        seen = []

        async def wait(seconds):
            await clock.wait_until(at(seconds))
            seen.append((seconds, clock.now()))

        tasks = [asyncio.create_task(wait(s)) for s in (300, 100, 400, 200)]
        await asyncio.sleep(0.01)
        clock.play()
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks)
        return seen

    assert asyncio.run(run()) == [(s, at(s)) for s in (100, 200, 300, 400)]


def test_max_speed_cancelling_the_earlier_waiter_frees_the_later_one():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()

        async def dispatch():
            async for _ in clock.release([60, 120], at):
                await asyncio.Event().wait()  # stuck with 120 still pending

        stuck = asyncio.create_task(dispatch())
        later = asyncio.create_task(clock.wait_until(at(600)))
        await asyncio.sleep(0.05)
        assert not later.done()
        assert clock.now() <= at(120)
        stuck.cancel()
        await asyncio.wait_for(later, 0.5)
        assert clock.now() == at(600)

    asyncio.run(run())


@pytest.mark.parametrize("how", ["aclose", "cancel_consumer", "consumer_returns", "dropped"])
def test_max_speed_an_abandoned_release_stops_holding_the_clock(how):
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        kept = []  # a live reference, so garbage collection cannot help

        async def consume():
            stream = clock.release([60, 120], at)
            if how != "dropped":
                kept.append(stream)
            async for _ in stream:
                if how == "cancel_consumer":
                    await asyncio.Event().wait()
                break
            if how == "aclose":
                await stream.aclose()
                await asyncio.Event().wait()  # the task itself stays alive
            if how == "dropped":
                del stream
                await asyncio.Event().wait()

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0.01)
        later = asyncio.create_task(clock.wait_until(at(600)))
        await asyncio.sleep(0.01)
        if how == "cancel_consumer":
            assert not later.done()
            consumer.cancel()
        await asyncio.wait_for(later, 0.5)
        consumer.cancel()

    asyncio.run(run())


def test_max_speed_waiting_inside_a_release_loop_does_not_deadlock():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        seen = []

        async def consume(first, later):
            async for n in clock.release([first, first + 1], at):
                seen.append(n)
                if n == first:
                    # Past this release's own next item, and past the other's.
                    await clock.wait_until(at(later))
                    async for inner in clock.release([later + 1], at):
                        seen.append(inner)

        async with asyncio.timeout(2):
            await asyncio.gather(consume(10, 100), consume(20, 200))
        return seen

    assert sorted(asyncio.run(run())) == [10, 11, 20, 21, 101, 201]


def test_max_speed_order_survives_pause_and_speed_changes():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        seen = []

        async def dispatch():
            async for n in clock.release([60, 120, 180], at):
                seen.append(n)
                if n == 60:
                    clock.pause()

        async def finish():
            await clock.wait_until(clock.end)
            seen.append("end")

        tasks = [asyncio.create_task(finish()), asyncio.create_task(dispatch())]
        await asyncio.sleep(0.05)
        assert seen == [60]
        clock.set_speed(600)
        clock.set_speed(MAX_SPEED)
        await asyncio.sleep(0.02)
        assert seen == [60]
        clock.resume()
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks)
        return seen

    assert asyncio.run(run()) == [60, 120, 180, "end"]


def test_max_speed_reset_drops_everything_pending():
    async def run():
        clock = SimClock(speed=MAX_SPEED)
        clock.play()
        stream = clock.release([60, 120], at)
        await anext(stream)  # left suspended, holding 120
        blocked = asyncio.create_task(clock.wait_until(clock.end))
        await asyncio.sleep(0.01)
        clock.reset()
        clock.play()
        # The old release no longer holds the clock, even from another task.
        await asyncio.wait_for(asyncio.create_task(clock.wait_until(at(600))), 0.5)
        with pytest.raises(ClockReset):
            await asyncio.wait_for(blocked, 0.5)
        with pytest.raises(ClockReset):
            await anext(stream)

    asyncio.run(run())


def test_clock_can_be_used_in_a_second_event_loop():
    clock = SimClock()

    async def wait_for_a_tick():
        stream = clock.subscribe(interval=0.02)
        await anext(stream)
        reason = (await anext(stream)).reason
        await stream.aclose()
        return reason

    assert asyncio.run(wait_for_a_tick()) == "tick"
    assert asyncio.run(wait_for_a_tick()) == "tick"


def test_release_created_before_a_reset_raises():
    async def run():
        clock = SimClock(speed=600)
        stream = clock.release([SHIFT_START], lambda item: item)  # not yet iterated
        clock.reset()
        clock.play()
        with pytest.raises(ClockReset):
            await anext(stream)

    asyncio.run(run())


def test_release_rejects_bad_targets_when_called():
    with pytest.raises(ValueError):
        SimClock().release([SHIFT_END + timedelta(seconds=1)], lambda item: item)
