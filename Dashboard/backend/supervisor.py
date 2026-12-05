"""D6: the supervisor desk.

Every valid escalated answer (as the D4 recorder recorded it) becomes a card. The
card stays open until a supervisor replies. The reply goes to the architecture as
an ordinary ``/event`` from a supervisor of the asking employee's warehouse, looked
up in ``seed.sql``, with the current simulated time and the next ``seq``
(``Dispatcher.inject_event``). Nothing is read from the answer key.

A card's ``status``:

``open``              waiting for a reply (``error`` says why an earlier one did not arrive)
``sending``           a reply is on its way to ``/event``
``replied``           the architecture accepted the reply
``unanswered``        the run was over before a reply arrived; a later one is refused
``delivery_unknown``  the run was abandoned while the reply was on its way

A reply that could not be delivered is not retried: the card opens again, and a
supervisor may send another, which is a new event with a new ``seq``.

Supervisors are those with the role ``supervisor`` at the warehouse whose
``active_from`` <= simulated time < ``active_to`` when the reply is sent. With
more than one, the reply must say which; with none, no reply can be sent and the
card stays.

``runs/<run_id>/escalations.ndjson`` gets one line, with the fields of
``LINE_FIELDS``, each time something is settled: a reply delivered or not, or a
card closed by the end of the run (``ended`` says how it ended). The last line of
a question is its outcome. ``unanswered`` is true on the closing line of a card
that no reply reached. ``waited_s`` is real seconds and ``waited_sim_s`` simulated
seconds from the card being raised until the reply was sent, or until the run was
over. A line that cannot be written is kept and written ahead of the next one.

A card is raised once its answer is recorded, but dated from when the answer
arrived (``raised_sim_time``, and the start of both waits): a large answer is
counted off the event loop first.

With ``pause_on_escalation`` the clock is paused when an answer that will be a
card that can be answered arrives, and resumed once no such card is open or on
its way. A pause or resume by the operator takes the clock back: the desk then
leaves it alone until another card opens. Play over a hold, directly or after a
Pause, is noted on the cards that held the clock. Play while an escalated answer
is still on its way to being a card covers that card too, and is noted on it.

Everything here is called on the event loop, and nothing awaits, so a reply, the
end of the run and a second reply cannot interleave.
"""

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from backend.clock import ClockState, SimClock
from backend.dispatcher import DispatchObserver, NotAccepting, Phase, Send
from backend.recorder import Recorded, _Files, _line

log = logging.getLogger(__name__)

SEED_FILE = "seed.sql"
ESCALATIONS_LOG = "escalations.ndjson"
MAX_REPLY_CHARS = 10_000

LINE_FIELDS = (
    "run_id",
    "question_no",
    "warehouse",
    "author",
    "question",
    "reason",
    "competing_values",
    "evidence",
    "raised_sim_time",
    "raised_real_at",
    "reply",
    "supervisor",
    "seq",
    "replied_sim_time",
    "delivered",  # true, false, or null: no reply, or not known
    "unanswered",
    "waited_s",
    "waited_sim_s",
    "error",
    "ended",  # null, or run_end, run_failed, run_abandoned
    "clock_released_by_operator",  # resumed by hand while this card held it
)

_ENDED = {Phase.ENDED: "run_end", Phase.FAILED: "run_failed", Phase.ABORTED: "run_abandoned"}


class ReplyError(Exception):
    """A reply that was not sent; ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def pause_on_escalation_from_config(path: Path) -> bool:
    """``pause_on_escalation`` in config.yaml; false when absent."""
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    value = config.get("pause_on_escalation", False)
    if not isinstance(value, bool):
        raise ValueError(f"{path}: pause_on_escalation must be true or false, not {value!r}")
    return value


@dataclass(frozen=True)
class _Employee:
    name: str
    role: str
    warehouse: str
    active_from: str  # as in seed.sql: ISO 8601, so they compare as text
    active_to: str


class Directory:
    """The employees of ``seed.sql``."""

    def __init__(self, employees: list[_Employee]) -> None:
        self._employees = employees  # in employee_id order

    @classmethod
    def load(cls, path: Path) -> "Directory":
        """Runs the seed in a database in memory. Raises if it cannot be used."""
        with closing(sqlite3.connect(":memory:")) as database:
            database.executescript(path.read_text(encoding="utf-8"))
            rows = database.execute(
                "SELECT name, role, warehouse_id, active_from, active_to "
                "FROM employees ORDER BY employee_id"
            ).fetchall()
        return cls([_Employee(*row) for row in rows])

    def warehouse_of(self, name: str) -> str | None:
        return next((e.warehouse for e in self._employees if e.name == name), None)

    def supervisors(self, warehouse: str | None, at: datetime) -> list[str]:
        when = at.isoformat(timespec="seconds")
        return [
            e.name
            for e in self._employees
            if e.role == "supervisor"
            and e.warehouse == warehouse
            and e.active_from <= when < e.active_to
        ]


@dataclass
class _Card:
    question_no: int
    warehouse: str | None
    author: str
    question: str
    reason: str
    competing_values: list[Any]
    evidence: list[Any]
    raised_at: datetime  # simulated
    raised_real_at: str
    raised_perf: float
    supervisors: list[str] = field(default_factory=list)
    status: str = "open"
    reply: str | None = None
    supervisor: str | None = None
    seq: int | None = None
    replied_at: datetime | None = None
    waited_s: float | None = None
    waited_sim_s: float | None = None
    error: str | None = None  # why the latest reply did not arrive
    released: bool = False  # the operator resumed the clock while this card held it


class EscalationDesk(DispatchObserver):
    """The escalation cards of one run.

    ``inject`` is ``Dispatcher.inject_event``, set once the dispatcher exists.
    ``on_card`` is called with a card's current state each time it changes.
    """

    def __init__(
        self,
        run_id: str,
        run_dir: Path,
        clock: SimClock,
        directory: Directory,
        pause_on_escalation: bool = False,
        on_card: Callable[[dict], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self.clock = clock
        self.directory = directory
        self.pause_on_escalation = pause_on_escalation
        self.on_card = on_card
        self.inject: Callable[[str, str], Send] | None = None
        self.ended: str | None = None  # why no more replies are taken
        self._cards: dict[int, _Card] = {}
        self._holding = False  # the clock is paused, and it is the desk that did it
        # Escalated answers that can be replied to, arrived but not yet cards, and
        # whether the operator has resumed the clock while one held it.
        self._arriving: dict[int, bool] = {}
        self._taken_over: set[int] = set()  # held the clock when the operator paused it
        self._files = _Files(run_dir)
        self._waiting: list[str] = []  # lines not yet written

    @property
    def unsaved(self) -> int:
        return len(self._waiting)

    def cards(self) -> list[dict]:
        """In the order raised."""
        return [self._view(card) for card in self._cards.values()]

    # -- what happens in a run -------------------------------------------

    def on_arrived(self, question_no: int, author: str, at: datetime | None = None) -> None:
        """An escalated answer is in, and its card will follow: hold the clock now."""
        if not self.pause_on_escalation or self.ended is not None or question_no in self._cards:
            return
        warehouse = self.directory.warehouse_of(author)
        if self.directory.supervisors(warehouse, at or self.clock.now()):
            self._arriving[question_no] = False
            self._pause_clock()

    def on_recorded(self, recorded: Recorded) -> None:
        """Raise a card for an escalated answer; anything else is ignored."""
        question_no = recorded.record["question_no"]
        escalation = recorded.escalation
        if escalation is None or question_no in self._cards:  # or told again, once saved
            return
        raised = recorded.arrived_sim or self.clock.now()
        warehouse = self.directory.warehouse_of(recorded.author)
        card = _Card(
            question_no,
            warehouse,
            recorded.author,
            recorded.question,
            escalation["reason"],
            escalation["competing_values"],
            escalation["evidence"],
            raised,
            recorded.record["received_real_at"],
            recorded.arrived_perf or time.perf_counter(),
            self.directory.supervisors(warehouse, raised),
        )
        card.released = self._arriving.pop(question_no, False)
        self._cards[question_no] = card
        if self.ended is not None:
            self._close_card(card)
            return
        if not card.released:  # Play was pressed while its answer was being counted
            self._hold(card)
        self._publish(card)

    def reply(self, question_no: int, text: str, supervisor: str | None = None) -> dict:
        """Send a supervisor's reply. Raises ``ReplyError``; nothing is sent then."""
        card = self._cards.get(question_no)
        if card is None:
            raise ReplyError(404, f"there is no escalation for question {question_no}")
        if card.status in ("sending", "replied"):
            raise ReplyError(409, "this escalation has already been replied to")
        if card.status != "open" or self.ended is not None:
            raise ReplyError(409, "the run is over; the reply was not sent")
        text = text.strip()
        if not text:
            raise ReplyError(422, "the reply is empty")
        if len(text) > MAX_REPLY_CHARS:
            raise ReplyError(422, f"the reply is longer than {MAX_REPLY_CHARS:,} characters")
        eligible = self.directory.supervisors(card.warehouse, self.clock.now())
        if eligible != card.supervisors:
            card.supervisors = eligible
            self._publish(card)
        where = card.warehouse or "an unknown warehouse"
        if not eligible:
            raise ReplyError(409, f"no supervisor is active for {where}; nothing was sent")
        if supervisor is None:
            if len(eligible) > 1:
                raise ReplyError(422, f"say which supervisor of {where} is replying")
            supervisor = eligible[0]
        elif supervisor not in eligible:
            raise ReplyError(422, f"{supervisor} is not an active supervisor of {where}")
        if self.inject is None:
            raise ReplyError(409, "the run is not taking replies")
        try:
            send = self.inject(supervisor, text)
        except NotAccepting:
            raise ReplyError(
                409, "the shift is over or the run is stopping; the reply was not sent"
            ) from None
        card.status = "sending"
        card.reply, card.supervisor, card.seq = text, supervisor, send.seq
        card.replied_at = datetime.fromisoformat(send.timestamp)
        card.error = None
        self._measure(card, card.replied_at)
        self._publish(card)
        self._release()
        return self._view(card)

    def on_event_delivered(self, send: Send) -> None:
        if card := self._sending(send):
            card.status = "replied"
            self._write(card, delivered=True)
            self._publish(card)

    def on_event_failed(self, send: Send, error: str) -> None:
        if card := self._sending(send):
            card.error = (
                f"the reply sent as seq {card.seq} was not confirmed as delivered: {error}"
            )
            self._write(card, delivered=False)
            card.status = "open"
            card.reply = card.supervisor = card.seq = card.replied_at = None
            card.waited_s = card.waited_sim_s = None
            self._hold(card)
            self._publish(card)

    def on_phase(self, phase: Phase) -> None:
        if phase in _ENDED:
            self.close(_ENDED[phase])

    def close(self, why: str) -> None:
        """The run is over: write what is still open. Only the first call counts."""
        if self.ended is None:
            self.ended = why
            self._holding = False
            self._arriving.clear()
            self._taken_over.clear()
            for card in self._cards.values():
                if card.status in ("open", "sending"):
                    self._close_card(card)
        self._flush()
        if self._waiting:
            log.error("%d escalation lines of run %s are not written", self.unsaved, self.run_id)

    # -- the clock -------------------------------------------------------

    def operator_paused(self) -> None:
        if self._holding:
            self._taken_over = self._holders()
        self._holding = False  # theirs now: a reply will not resume it

    def operator_resumed(self) -> None:
        over = self._holders() if self._holding else self._taken_over & self._holders()
        # An answer still being counted would hold the clock again once its card
        # is raised, even if it arrived while the operator had the clock paused.
        for question_no in over | self._arriving.keys():
            if question_no in self._arriving:
                self._arriving[question_no] = True
            else:
                self._cards[question_no].released = True
        self._taken_over = set()
        self._holding = False

    def _hold(self, card: _Card) -> None:
        if not self.pause_on_escalation or not card.supervisors:
            return  # nobody could ever reply, so nothing would resume the clock
        self._pause_clock()

    def _pause_clock(self) -> None:
        if self.clock.state == ClockState.RUNNING:
            self.clock.pause()
            self._holding = True

    def _release(self) -> None:
        if self._holding and not self._holders():
            self._holding = False
            if self.clock.state == ClockState.PAUSED:
                self.clock.resume()

    def _holders(self) -> set[int]:
        """The questions that keep, or would keep, the clock held."""
        cards = {n for n, c in self._cards.items() if c.status == "open" and c.supervisors}
        return cards | {n for n, released in self._arriving.items() if not released}

    # -- internals -------------------------------------------------------

    def _sending(self, send: Send) -> _Card | None:
        if not send.injected or self.ended is not None:
            return None
        return next(
            (c for c in self._cards.values() if c.status == "sending" and c.seq == send.seq), None
        )

    def _close_card(self, card: _Card) -> None:
        if card.status == "sending":
            card.status = "delivery_unknown"
            card.error = "the run was over before delivery was confirmed"
        else:
            card.status = "unanswered"
            self._measure(card, self.clock.now())
        self._write(card, delivered=None, ended=self.ended)
        self._publish(card)

    def _measure(self, card: _Card, until: datetime) -> None:
        card.waited_s = round(time.perf_counter() - card.raised_perf, 3)
        card.waited_sim_s = max(0.0, (until - card.raised_at).total_seconds())

    def _write(self, card: _Card, delivered: bool | None, ended: str | None = None) -> None:
        values = (
            self.run_id,
            card.question_no,
            card.warehouse,
            card.author,
            card.question,
            card.reason,
            card.competing_values,
            card.evidence,
            card.raised_at.isoformat(timespec="seconds"),
            card.raised_real_at,
            card.reply,
            card.supervisor,
            card.seq,
            card.replied_at and card.replied_at.isoformat(timespec="seconds"),
            delivered,
            card.status == "unanswered",
            card.waited_s,
            card.waited_sim_s,
            card.error,
            ended,
            card.released,
        )
        try:
            self._waiting.append(_line(dict(zip(LINE_FIELDS, values, strict=True))))
        except (ValueError, TypeError, RecursionError):
            log.exception("the escalation of question %s cannot be written", card.question_no)
        self._flush()

    def _flush(self) -> None:
        if not self._waiting:
            return
        try:
            self._files.write(ESCALATIONS_LOG, "".join(self._waiting))
        except OSError:
            log.exception("could not write %s; will try again", ESCALATIONS_LOG)
        else:
            self._waiting.clear()

    def _view(self, card: _Card) -> dict:
        """A card for the page. Text of any kind survives ``json.dumps``."""
        return {
            "run_id": self.run_id,
            "question_no": card.question_no,
            "warehouse": card.warehouse,
            "author": card.author,
            "question": card.question,
            "reason": card.reason,
            "competing_values": card.competing_values,
            "evidence": card.evidence,
            "raised_sim_time": card.raised_at.isoformat(timespec="seconds"),
            "supervisors": list(card.supervisors),
            "status": card.status,
            "reply": card.reply,
            "supervisor": card.supervisor,
            "seq": card.seq,
            "replied_sim_time": card.replied_at and card.replied_at.isoformat(timespec="seconds"),
            "waited_s": card.waited_s,
            "waited_sim_s": card.waited_sim_s,
            "error": card.error,
        }

    def _publish(self, card: _Card) -> None:
        if self.on_card is None:
            return
        try:
            self.on_card(self._view(card))
        except Exception:
            log.exception("the escalation of question %s could not be shown", card.question_no)


def write_settings(run_dir: Path, settings: dict) -> None:
    """``runs/<run_id>/settings.json``: settings that change the score, for the run report.

    D9 owns meta.json; until it exists this is where ``pause_on_escalation`` is kept.
    """
    (run_dir / "settings.json").write_text(json.dumps(settings) + "\n", encoding="utf-8")
