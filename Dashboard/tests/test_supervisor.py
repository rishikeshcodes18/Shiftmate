"""Tests for D6, the supervisor desk: on its own, and over real HTTP with the mock."""

import asyncio
import json
import shutil
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from backend.clock import SHIFT_END, SHIFT_START, ClockState, SimClock
from backend.dispatcher import NotAccepting, Phase, Send, load_timeline
from backend.live import RunController
from backend.recorder import ANSWER_FIELDS, OFF_LOOP_CHARS, Recorded, Recorder
from backend.supervisor import (
    LINE_FIELDS,
    Directory,
    EscalationDesk,
    ReplyError,
    pause_on_escalation_from_config,
)
from tests.test_dispatcher import DATA, ROOT, expected_order, identity, log_lines, until
from tests.test_recorder import ESCALATION, answer, lines, outcome, tear_next_write
from tests.test_recorder_counting import LARGE, SlowCounter
from tests.test_run_api import dashboard, following, post

SEED = DATA / "seed.sql"
CHN = "Ravi Kumar"  # the supervisor of WH-CHN-01
ASKER = "Meena Iyer"  # a dock clerk there


def directory(tmp_path=None, extra: str = "") -> Directory:
    if not extra:
        return Directory.load(SEED)
    path = tmp_path / "seed.sql"
    path.write_text(SEED.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return Directory.load(path)


def another_supervisor(name="Second Boss", start="2026-12-03T21:00:00", end="2026-12-04T09:00:00"):
    return (
        f"\nINSERT INTO employees VALUES (99, '{name}', 'supervisor', 'x', 'WH-CHN-01', "
        f"'{start}', '{end}');\n"
    )


# -- who may reply -----------------------------------------------------------


def test_each_warehouse_has_its_supervisor_in_the_seed():
    found = directory()
    assert found.warehouse_of(ASKER) == "WH-CHN-01"
    assert found.warehouse_of("Nobody") is None
    names = {
        w: found.supervisors(w, SHIFT_START)
        for w in ("WH-CHN-01", "WH-MDU-02", "WH-CBE-03", "WH-TRY-04")
    }
    assert names == {
        "WH-CHN-01": [CHN],
        "WH-MDU-02": ["Priya Natarajan"],
        "WH-CBE-03": ["Deepa Ramasamy"],
        "WH-TRY-04": ["Kavitha Selvan"],
    }
    assert found.supervisors(None, SHIFT_START) == []
    assert found.supervisors("WH-CHN-01", SHIFT_END) == []  # active_to is excluded


def test_only_supervisors_active_at_the_time_count(tmp_path):
    found = directory(tmp_path, another_supervisor("Late", "2026-12-04T01:00:00"))
    assert found.supervisors("WH-CHN-01", datetime(2026, 12, 4, 0, 59, 59)) == [CHN]
    assert found.supervisors("WH-CHN-01", datetime(2026, 12, 4, 1, 0)) == [CHN, "Late"]


@pytest.mark.parametrize("text, value", [("", False), ("pause_on_escalation: true\n", True)])
def test_pause_on_escalation_comes_from_the_config(tmp_path, text, value):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    assert pause_on_escalation_from_config(path) is value


def test_the_shipped_config_keeps_the_clock_running():
    assert pause_on_escalation_from_config(ROOT / "config.yaml") is False


def test_a_pause_setting_that_is_not_true_or_false_is_refused(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("pause_on_escalation: 'no'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="true or false"):
        pause_on_escalation_from_config(path)


@pytest.mark.parametrize("content", [None, "CREATE TABLE nonsense ("])
def test_no_run_starts_without_a_usable_seed(tmp_path, content):
    data = small_data(tmp_path)
    (data / "seed.sql").unlink()
    if content is not None:
        (data / "seed.sql").write_text(content, encoding="utf-8")
    runs = tmp_path / "runs"

    async def run():
        async with dashboard(runs) as (app, client, mock_url):
            app.state.runs.data_dir = data
            body = await post(client, "start", {"architecture": "mock"}, status=500)
            assert "no run was started" in body["detail"]
            assert (await client.get(f"{mock_url}/received")).json()["run_id"] is None

    asyncio.run(run())
    assert not runs.exists() or not list(runs.iterdir())


# -- the desk on its own -----------------------------------------------------


def recorded(question_no=1, author=ASKER, escalation=ESCALATION) -> Recorded:
    record = {"question_no": question_no, "received_real_at": "now"}
    return Recorded(record, "answer", None, (), escalation, True, (), author, "Is ORD404 on?")


class Desk:
    """A desk with a stand-in for the dispatcher and a running clock."""

    def __init__(self, tmp_path, pause=False, who=None):
        self.path = tmp_path
        self.clock = SimClock()
        self.clock.play()
        self.sent: list[Send] = []
        self.shown: list[dict] = []
        self.refuse = False
        self.desk = EscalationDesk(
            "run-1", tmp_path, self.clock, who or directory(), pause, self.shown.append
        )
        self.desk.inject = self.inject

    def inject(self, author, text) -> Send:
        if self.refuse:
            raise NotAccepting("over")
        seq = 41 + len(self.sent)
        timestamp = self.clock.now().isoformat(timespec="seconds")
        send = Send("event", seq, None, author, timestamp, text, "real", 0.0, injected=True)
        self.sent.append(send)
        return send

    @property
    def lines(self) -> list[dict]:
        path = self.path / "escalations.ndjson"
        return log_lines(self.path, path.name) if path.exists() else []

    def status(self, question_no=1) -> str:
        [card] = [c for c in self.desk.cards() if c["question_no"] == question_no]
        return card["status"]


def refused(desk: Desk, *args) -> tuple[int, str]:
    with pytest.raises(ReplyError) as found:
        desk.desk.reply(*args)
    return found.value.status, str(found.value)


def test_an_escalated_answer_is_a_card(tmp_path):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded(escalation=None))  # not escalated
    one.desk.on_recorded(recorded())
    one.desk.on_recorded(recorded())  # told again once its line was saved
    [card] = one.shown
    assert card == one.desk.cards()[0]
    assert (card["warehouse"], card["author"], card["question"]) == ("WH-CHN-01", ASKER, "Is ORD404 on?")
    assert card["reason"] == ESCALATION["reason"]
    assert card["competing_values"] == ["D2", "D4"] and card["evidence"] == ["seq 3"]
    assert card["supervisors"] == [CHN] and card["status"] == "open"
    assert not one.lines and one.clock.state == ClockState.RUNNING


def test_a_reply_goes_from_the_supervisor_and_is_written_once_delivered(tmp_path):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded())
    assert one.desk.reply(1, "  Use dock D4.  ")["status"] == "sending"
    [send] = one.sent
    assert (send.author, send.text) == (CHN, "Use dock D4.")
    assert not one.lines
    assert refused(one, 1, "again")[0] == 409
    one.desk.on_event_delivered(send)
    assert one.status() == "replied" and refused(one, 1, "again")[0] == 409
    assert len(one.sent) == 1
    one.desk.close("run_end")
    [line] = one.lines
    assert tuple(line) == LINE_FIELDS
    assert (line["reply"], line["supervisor"], line["seq"]) == ("Use dock D4.", CHN, 41)
    assert (line["delivered"], line["unanswered"], line["ended"]) == (True, False, None)
    assert line["replied_sim_time"] == send.timestamp
    assert line["waited_s"] >= 0 and line["waited_sim_s"] >= 0


@pytest.mark.parametrize(
    "args, status, said",
    [
        ((2, "x"), 404, "no escalation"),
        ((1, "   "), 422, "empty"),
        ((1, "x" * 10_001), 422, "longer than"),
        ((1, "x", "Priya Natarajan"), 422, "not an active supervisor"),
    ],
)
def test_a_reply_that_cannot_be_sent_leaves_the_card_open(tmp_path, args, status, said):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded())
    found = refused(one, *args)
    assert found[0] == status and said in found[1]
    assert one.status() == "open" and not one.sent and not one.lines


def test_with_two_supervisors_the_reply_says_which(tmp_path):
    one = Desk(tmp_path, who=directory(tmp_path, another_supervisor()))
    one.desk.on_recorded(recorded())
    assert one.desk.cards()[0]["supervisors"] == [CHN, "Second Boss"]
    assert "say which supervisor" in refused(one, 1, "x")[1]
    one.desk.reply(1, "x", "Second Boss")
    assert one.sent[0].author == "Second Boss"


@pytest.mark.parametrize("author", ["Nobody Known", ASKER])
def test_with_no_supervisor_the_card_stays_and_nothing_is_paused(tmp_path, author):
    gone = SEED.read_text(encoding="utf-8").replace("'supervisor'", "'dock_clerk'")
    (tmp_path / "gone.sql").write_text(gone, encoding="utf-8")
    one = Desk(tmp_path, pause=True, who=Directory.load(tmp_path / "gone.sql"))
    one.desk.on_recorded(recorded(author=author))
    assert one.desk.cards()[0]["supervisors"] == []
    assert one.clock.state == ClockState.RUNNING
    assert "no supervisor is active" in refused(one, 1, "x")[1]
    one.desk.close("run_end")
    [line] = one.lines
    assert line["unanswered"] is True and line["warehouse"] in (None, "WH-CHN-01")


def test_a_card_open_when_the_run_ends_is_unanswered_and_takes_no_reply(tmp_path):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded())
    one.desk.on_phase(Phase.WAITING)
    assert one.status() == "open" and not one.lines  # not over yet
    one.desk.on_phase(Phase.ENDED)
    one.desk.close("run_abandoned")  # a later reset changes nothing
    [line] = one.lines
    assert tuple(line) == LINE_FIELDS
    assert (line["reply"], line["unanswered"], line["ended"]) == (None, True, "run_end")
    assert line["delivered"] is None and line["waited_s"] >= 0
    assert one.status() == "unanswered" and refused(one, 1, "late")[0] == 409
    assert not one.sent


def test_a_reply_the_dispatcher_refuses_leaves_the_card_open(tmp_path):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded())
    one.refuse = True
    assert "not sent" in refused(one, 1, "x")[1]
    assert one.status() == "open" and not one.lines


def test_a_reply_not_delivered_opens_the_card_again(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded())
    one.desk.reply(1, "first")
    assert one.clock.state == ClockState.RUNNING
    one.desk.on_event_failed(one.sent[0], "HTTP 500")
    assert one.status() == "open" and "HTTP 500" in one.desk.cards()[0]["error"]
    assert one.clock.state == ClockState.PAUSED
    one.desk.reply(1, "second")
    one.desk.on_event_delivered(one.sent[1])
    first, second = one.lines
    assert (first["reply"], first["seq"], first["delivered"], first["unanswered"]) == (
        "first", 41, False, False,
    )  # fmt: skip
    assert (second["reply"], second["seq"], second["delivered"]) == ("second", 42, True)
    assert second["error"] is None


def test_a_run_abandoned_while_a_reply_is_on_its_way(tmp_path):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded())
    one.desk.reply(1, "x")
    one.desk.close("run_abandoned")
    one.desk.on_event_delivered(one.sent[0])  # too late to count
    [line] = one.lines
    assert (line["reply"], line["delivered"], line["unanswered"]) == ("x", None, False)
    assert line["ended"] == "run_abandoned" and one.status() == "delivery_unknown"


def test_a_line_that_cannot_be_written_is_written_later(tmp_path, monkeypatch):
    one = Desk(tmp_path)
    one.desk.on_recorded(recorded(1))
    one.desk.on_recorded(recorded(2))
    tear_next_write(monkeypatch, "escalations.ndjson")
    one.desk.reply(1, "x")
    one.desk.on_event_delivered(one.sent[0])
    assert one.desk.unsaved == 1
    one.desk.close("run_end")
    assert one.desk.unsaved == 0
    assert [line["question_no"] for line in one.lines] == [1, 2]


def test_the_clock_is_held_until_no_card_is_open(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded(1))
    one.desk.on_recorded(recorded(2))
    assert one.clock.state == ClockState.PAUSED
    frozen = one.clock.now()
    one.desk.reply(1, "x")
    assert one.clock.state == ClockState.PAUSED
    one.desk.reply(2, "y")
    assert one.clock.state == ClockState.RUNNING
    assert [send.timestamp for send in one.sent] == [frozen.isoformat(timespec="seconds")] * 2


def test_an_operators_pause_is_not_undone_by_a_reply(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded())
    one.clock.pause()
    one.desk.operator_paused()
    one.desk.reply(1, "x")
    assert one.clock.state == ClockState.PAUSED


def test_a_card_raised_while_the_operator_has_paused_leaves_the_clock_to_them(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.clock.pause()
    one.desk.on_recorded(recorded())
    one.desk.reply(1, "x")
    assert one.clock.state == ClockState.PAUSED


def test_an_operator_resume_overrides_the_hold_and_is_recorded(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded())
    one.clock.resume()
    one.desk.operator_resumed()
    assert one.clock.state == ClockState.RUNNING
    one.desk.close("run_end")
    assert one.lines[0]["clock_released_by_operator"] is True


@pytest.mark.parametrize("again", [False, True])
def test_play_after_a_pause_over_a_hold_is_recorded(tmp_path, again):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded(1))
    one.clock.pause()
    one.desk.operator_paused()
    if again:
        one.desk.operator_paused()
    one.desk.on_recorded(recorded(2))  # raised while paused: it never held the clock
    one.clock.resume()
    one.desk.operator_resumed()
    one.desk.close("run_end")
    assert [line["clock_released_by_operator"] for line in one.lines] == [True, False]


def test_play_after_every_holding_card_was_replied_releases_nothing(tmp_path):
    one = Desk(tmp_path, pause=True)
    one.desk.on_recorded(recorded())
    one.clock.pause()
    one.desk.operator_paused()
    one.desk.reply(1, "x")
    one.clock.resume()
    one.desk.operator_resumed()
    one.desk.on_event_delivered(one.sent[0])
    assert one.lines[0]["clock_released_by_operator"] is False


# -- an answer that takes a while to record ----------------------------------


def large_escalation(question_no=1) -> dict:
    return answer(
        question_no=question_no,
        status="escalated",
        answer=None,
        escalation=ESCALATION,
        context_text=LARGE,
    )


def recording(one: Desk) -> Recorder:
    """A real recorder, slow to count, in front of the desk."""
    return Recorder(
        "run-1",
        "mock",
        one.path,
        SlowCounter(),
        one.desk.on_recorded,
        sim_now=one.clock.now,
        on_escalated=one.desk.on_arrived,
    )


def asked_by(author, question_no=1, body=None):
    found = outcome(body or large_escalation(question_no), question_no=question_no)
    return replace(found, send=replace(found.send, author=author))


@pytest.mark.parametrize("pause", [False, True])
def test_a_card_is_dated_from_when_its_answer_arrived(tmp_path, pause):
    one = Desk(tmp_path, pause=pause)
    one.clock.set_speed(600)

    async def run():
        recorder = recording(one)
        before = one.clock.now()
        recorder.on_outcome(asked_by(ASKER))
        after = one.clock.now()
        assert not one.desk.cards()  # still being counted
        # The hold does not wait for the count.
        assert (one.clock.state == ClockState.PAUSED) is pause
        await recorder.drain()
        return before, after

    before, after = asyncio.run(run())
    [card] = one.desk.cards()
    raised = datetime.fromisoformat(card["raised_sim_time"])
    assert before.replace(microsecond=0) <= raised <= after
    assert (one.clock.state == ClockState.PAUSED) is pause
    assert tuple(lines(tmp_path)[0]) == ANSWER_FIELDS
    one.desk.close("run_end")
    [line] = one.lines
    assert line["waited_s"] >= 0.35  # from the arrival, not from the card
    if not pause:
        assert line["waited_sim_s"] >= 200


@pytest.mark.parametrize("paused_first", [False, True])
def test_play_while_an_escalated_answer_is_counted_overrides_its_hold(tmp_path, paused_first):
    one = Desk(tmp_path, pause=True)

    async def run():
        recorder = recording(one)
        recorder.on_outcome(asked_by(ASKER))
        if paused_first:
            one.clock.pause()
            one.desk.operator_paused()
        one.clock.resume()
        one.desk.operator_resumed()
        await recorder.drain()

    asyncio.run(run())
    assert one.status() == "open" and one.clock.state == ClockState.RUNNING
    one.desk.close("run_end")
    assert one.lines[0]["clock_released_by_operator"] is True


def test_play_over_an_operators_pause_releases_an_answer_still_being_counted(tmp_path):
    one = Desk(tmp_path, pause=True)

    async def run():
        recorder = recording(one)
        one.clock.pause()
        one.desk.operator_paused()
        recorder.on_outcome(asked_by(ASKER))  # arrives while the operator has paused
        one.clock.resume()
        one.desk.operator_resumed()
        assert not one.desk.cards()  # still being counted
        await recorder.drain()

    asyncio.run(run())
    assert one.status() == "open" and one.clock.state == ClockState.RUNNING
    one.desk.close("run_end")
    assert one.lines[0]["clock_released_by_operator"] is True


def test_a_reply_does_not_release_the_hold_of_an_answer_still_being_counted(tmp_path):
    one = Desk(tmp_path, pause=True)

    async def run():
        recorder = recording(one)
        one.desk.on_recorded(recorded(1))
        recorder.on_outcome(asked_by(ASKER, 2))
        one.desk.reply(1, "x")
        assert one.clock.state == ClockState.PAUSED
        await recorder.drain()
        one.desk.reply(2, "y")
        assert one.clock.state == ClockState.RUNNING

    asyncio.run(run())


# -- over HTTP ---------------------------------------------------------------


def small_data(tmp_path):
    """A short shift: two events, a question, two more events."""
    folder = tmp_path / "data"
    folder.mkdir()
    shutil.copy(SEED, folder / "seed.sql")

    def line(seconds, author=ASKER):
        when = (SHIFT_START + timedelta(seconds=seconds)).isoformat()
        return json.dumps({"author": author, "timestamp": when, "text": f"at {seconds}"})

    (folder / "shift_events.ndjson").write_text(
        "\n".join(line(s) for s in (10, 20, 1800, 3600)) + "\n", encoding="utf-8"
    )
    (folder / "employee_questions.ndjson").write_text(line(30) + "\n", encoding="utf-8")
    return folder


@asynccontextmanager
async def escalating(tmp_path, speed=600, mock=None, **options):
    """A run on the short shift whose question comes back escalated."""
    data = small_data(tmp_path)
    runs = tmp_path / "runs"
    mock = {"escalate_questions": {1}, **(mock or {})}
    async with dashboard(runs, mock, **options) as (app, client, mock_url):
        app.state.runs.data_dir = data
        async with following(client) as stream:
            await post(client, "speed", {"speed": speed})
            run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
            yield Running(app, client, mock_url, stream, run_id, runs / run_id, data)


class Running:
    def __init__(self, app, client, mock_url, stream, run_id, folder, data):
        self.app, self.client, self.mock_url, self.stream = app, client, mock_url, stream
        self.run_id, self.folder, self.data = run_id, folder, data

    async def card(self, status="open") -> dict:
        found = lambda: [c for c in self.stream.of("escalation") if c["status"] == status]
        await until(found)
        return found()[-1]

    async def reply(self, text="Use dock D4.", status=200, run_id=None, **more) -> dict:
        body = {"run_id": run_id or self.run_id, "text": text, **more}
        return await post(self.client, "escalations/1/reply", body, status=status)

    async def received(self) -> list[dict]:
        # Not the blocking helper: the mock is served by this event loop.
        return (await self.client.get(f"{self.mock_url}/received")).json()["received"]

    async def finish(self):
        await post(self.client, "speed", {"speed": "max"})
        await until(lambda: any(r["phase"] == "ended" for r in self.stream.of("run")))

    def lines(self, name="escalations.ndjson"):
        return log_lines(self.folder, name) if (self.folder / name).exists() else []


def test_a_card_survives_a_reload_and_its_reply_is_sent_as_an_event(tmp_path):
    async def run():
        async with escalating(tmp_path) as live:
            card = await live.card()
            async with following(live.client) as reloaded:
                await until(lambda: reloaded.of("escalation"))
                assert reloaded.of("escalation") == [card]
            sent = await live.reply()
            assert (sent["status"], sent["seq"], sent["supervisor"]) == ("sending", 3, CHN)
            await live.card("replied")
            await live.reply("again", status=409)
            async with following(live.client) as reloaded:
                await until(lambda: reloaded.of("escalation"))
                [replayed] = reloaded.of("escalation")
                assert replayed["status"] == "replied"
            await live.finish()
            arrived = await live.received()
            return live.run_id, live.folder, live.data, card, sent, arrived, live.stream

    run_id, folder, data, card, sent, arrived, stream = asyncio.run(run())
    log = log_lines(folder)
    timeline = load_timeline(data)
    assert [identity(line) for line in log] == [
        ("event", 1), ("event", 2), ("question", 1), ("event", 3), ("event", 4), ("event", 5),
    ]  # fmt: skip
    dataset = [line for line in log if not (line["kind"] == "event" and line["seq"] == 3)]
    assert [line["sim_time"] for line in dataset] == [item.timestamp for item in timeline]
    assert log[3]["sim_time"] == sent["replied_sim_time"]
    assert card["raised_sim_time"] <= sent["replied_sim_time"] < "2026-12-03T21:30:00"
    [event] = [a for a in arrived if a["kind"] == "event" and a["number"] == 3]
    assert (event["author"], event["text"]) == (CHN, "Use dock D4.")
    assert event["timestamp"] == sent["replied_sim_time"]
    [injected] = [m for m in stream.of("sent") if m["injected"]]
    assert (injected["seq"], injected["author"]) == (3, CHN)
    [line] = log_lines(folder, "escalations.ndjson")
    assert (line["run_id"], line["reply"], line["delivered"]) == (run_id, "Use dock D4.", True)
    assert line["reason"].startswith("MOCK") and line["unanswered"] is False
    assert json.loads((folder / "settings.json").read_text(encoding="utf-8")) == {
        "run_id": run_id,
        "pause_on_escalation": False,
    }
    assert stream.of("run")[0]["pause_on_escalation"] is False


def test_the_clock_runs_on_while_a_card_is_open_and_the_run_end_does_not_wait(tmp_path):
    async def run():
        async with escalating(tmp_path) as live:
            await live.card()
            assert live.app.state.clock.state == ClockState.RUNNING
            await live.finish()
            await live.card("unanswered")
            refusal = await live.reply(status=409)
            assert "not sent" in refusal["detail"]
            async with following(live.client) as reloaded:
                await until(lambda: reloaded.of("escalation"))
                assert reloaded.of("escalation")[0]["status"] == "unanswered"
            return live.folder, live.lines(), await live.received()

    folder, [line], arrived = asyncio.run(run())
    assert (line["unanswered"], line["reply"], line["ended"]) == (True, None, "run_end")
    assert len([a for a in arrived if a["kind"] == "event"]) == 4
    assert len(log_lines(folder)) == 5


def test_a_reply_after_nine_while_answers_are_pending_is_not_sent(tmp_path):
    async def run():
        data = small_data(tmp_path)
        second = (data / "employee_questions.ndjson").read_text(encoding="utf-8")
        (data / "employee_questions.ndjson").write_text(second * 2, encoding="utf-8")
        runs = tmp_path / "runs"
        mock = {"escalate_questions": {1}, "slow_questions": {2: 1.5}}
        async with dashboard(runs, mock) as (app, client, mock_url):
            app.state.runs.data_dir = data
            async with following(client) as stream:
                await post(client, "speed", {"speed": "max"})
                run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                await until(lambda: stream.of("escalation"))
                assert app.state.runs.run["phase"] == "waiting"
                body = {"run_id": run_id, "text": "too late"}
                await post(client, "escalations/1/reply", body, status=409)
                assert app.state.runs.desk.cards()[0]["status"] == "open"
                await until(lambda: any(r["phase"] == "ended" for r in stream.of("run")))
            return runs / run_id

    folder = asyncio.run(run())
    [line] = log_lines(folder, "escalations.ndjson")
    assert line["unanswered"] is True and line["raised_sim_time"] == "2026-12-04T09:00:00"
    assert len(log_lines(folder)) == 6


def test_at_max_speed_on_the_real_data_a_card_ends_unanswered(tmp_path):
    async def run():
        options = {"escalate_questions": {20}}
        async with dashboard(tmp_path, options, pause_on_escalation=True) as (app, client, _):
            async with following(client) as stream:
                await post(client, "speed", {"speed": "max"})
                run_id = (await post(client, "start", {"architecture": "mock"}))["run"]["run_id"]
                await until(lambda: stream.of("escalation"))
                if app.state.clock.state == ClockState.PAUSED:  # it came before 09:00
                    await post(client, "resume")
                await until(lambda: any(r["phase"] == "ended" for r in stream.of("run")))
            return tmp_path / run_id

    folder = asyncio.run(run())
    [line] = log_lines(folder, "escalations.ndjson")
    assert line["question_no"] == 20 and line["unanswered"] is True
    assert [identity(entry) for entry in log_lines(folder)] == expected_order(load_timeline(DATA))


def test_pause_on_escalation_holds_the_shift_until_the_reply(tmp_path):
    async def run():
        async with escalating(tmp_path, pause_on_escalation=True) as live:
            await live.card()
            clock = live.app.state.clock
            assert clock.state == ClockState.PAUSED
            held = clock.now()
            await asyncio.sleep(0.3)
            assert clock.now() == held and len(live.lines("sent.ndjson")) == 3
            sent = await live.reply()
            assert sent["replied_sim_time"] == held.isoformat(timespec="seconds")
            assert clock.state == ClockState.RUNNING
            await live.card("replied")
            await live.finish()
            return live.folder, live.stream

    folder, stream = asyncio.run(run())
    assert stream.of("run")[0]["pause_on_escalation"] is True
    assert json.loads((folder / "settings.json").read_text(encoding="utf-8"))["pause_on_escalation"]


def test_a_reply_that_fails_to_arrive_can_be_sent_again(tmp_path):
    async def run():
        mock = {"fail_events": {3}}
        async with escalating(tmp_path, mock=mock, pause_on_escalation=True) as live:
            await live.card()
            await live.reply("first")
            await until(lambda: any(c["error"] for c in live.stream.of("escalation")))
            card = live.stream.of("escalation")[-1]
            assert card["status"] == "open" and "seq 3" in card["error"]
            await live.reply("second")
            await live.card("replied")
            await live.finish()
            return live.folder, live.lines(), live.stream

    folder, lines, stream = asyncio.run(run())
    assert [(l["reply"], l["delivered"]) for l in lines] == [("first", False), ("second", True)]
    assert stream.of("event_failed")[0]["seq"] == 3
    assert [line["seq"] for line in log_lines(folder, "send_errors.ndjson")] == [3]


def test_a_reset_writes_the_open_card_and_an_old_page_cannot_reply(tmp_path):
    async def run():
        async with escalating(tmp_path, pause_on_escalation=True) as live:
            await live.card()
            await post(live.client, "reset")
            [line] = live.lines()
            await live.reply(status=409)
            await until(lambda: live.stream.of("reset"))
            async with following(live.client) as fresh:
                await asyncio.sleep(0.2)
                assert {name for name, _ in fresh.messages} == {"clock"}
            await post(live.client, "start", {"architecture": "mock"})
            await until(lambda: live.app.state.runs.desk.cards())
            assert "no longer here" in (await live.reply(status=409))["detail"]
            assert live.app.state.runs.desk.cards()[0]["status"] == "open"
            return line, live.lines()

    line, after = asyncio.run(run())
    assert (line["unanswered"], line["ended"]) == (True, "run_abandoned")
    assert after == [line]


def test_a_shutdown_writes_the_open_card(tmp_path):
    async def run():
        async with escalating(tmp_path, pause_on_escalation=True) as live:
            await live.card()
            return live.folder

    folder = asyncio.run(run())
    [line] = log_lines(folder, "escalations.ndjson")
    assert line["ended"] == "run_abandoned" and line["unanswered"] is True


def test_a_reset_while_the_escalated_answer_is_being_counted(tmp_path):
    def slow(text):
        if len(text) > OFF_LOOP_CHARS:
            time.sleep(0.5)
        return len(text)

    async def run():
        mock = {"context_text": "x" * (OFF_LOOP_CHARS + 1)}
        async with escalating(tmp_path, mock=mock, count_tokens=slow) as live:
            recorder = live.app.state.runs.dispatcher._followers[0]
            await until(lambda: recorder._seen)
            assert not live.stream.of("escalation")
            await post(live.client, "reset")
            lines = live.lines()
            await asyncio.sleep(0.2)
            assert not live.stream.of("escalation")  # the page hears nothing of it
            return lines

    [line] = asyncio.run(run())
    assert line["ended"] == "run_abandoned" and line["unanswered"] is True


def test_an_answer_the_page_cannot_be_told_of_still_becomes_a_card(tmp_path, monkeypatch):
    def broken(self, recorded):
        raise RuntimeError("the page could not be told")

    monkeypatch.setattr(RunController, "publish_answer", broken)

    async def run():
        async with escalating(tmp_path, pause_on_escalation=True) as live:
            await live.card()
            clock = live.app.state.clock
            assert clock.state == ClockState.PAUSED
            await live.reply()
            assert clock.state == ClockState.RUNNING  # the hold is not orphaned
            await live.card("replied")
            await live.finish()

    asyncio.run(run())


def test_a_large_escalated_answer_holds_the_clock_from_its_arrival(tmp_path):
    async def run():
        options = {"pause_on_escalation": True, "count_tokens": SlowCounter(0.6)}
        async with escalating(tmp_path, mock={"context_text": LARGE}, **options) as live:
            card = await live.card()
            frozen = live.app.state.clock.now()
            await live.reply()
            await live.finish()
            return card, frozen

    card, frozen = asyncio.run(run())
    raised = datetime.fromisoformat(card["raised_sim_time"])
    # Counting takes 0.6 s, which is 360 simulated seconds had the clock run on.
    assert raised == frozen.replace(microsecond=0)
    assert raised < SHIFT_START + timedelta(seconds=30 + 200)
