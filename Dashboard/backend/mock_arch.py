"""A mock architecture: its own process, the architecture contract, and echoes.

It has no memory design and calls no model. Every answer repeats the question,
so nothing it returns is a result worth scoring.

    python -m backend.mock_arch --port 8100 --question-delay 2 --slow-question 3=30

``--context-file`` and ``--recall-file`` (repeatable) make every answer return
those texts as its context and recall results, to exercise the D5 meter.
``--escalate-question N`` (repeatable) makes question N come back escalated, to
exercise the D6 supervisor panel. The reason, values and evidence are made up and
say MOCK: nothing was compared.

GET /received (not part of the contract) lists what arrived, in arrival order.
"""

import argparse
import asyncio
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


class Reset(BaseModel):
    run_id: str


class Event(BaseModel):
    seq: int
    author: str
    timestamp: str
    text: str


class Question(BaseModel):
    question_no: int
    author: str
    timestamp: str
    text: str


def create_app(
    question_delay: float = 0.0,
    event_delay: float = 0.0,
    slow_questions: dict[int, float] | None = None,
    fail_questions: set[int] | None = None,
    fail_events: set[int] | None = None,
    context_text: str | None = None,
    recall_texts: list[str] | None = None,
    escalate_questions: set[int] | None = None,
) -> FastAPI:
    """Delays are real seconds. A ``slow_questions`` entry replaces ``question_delay``."""
    app = FastAPI(title="ShiftMate mock architecture")
    events: dict[int, Event] = {}
    received: list[dict] = []
    run = {"run_id": None}

    def note(kind: str, number: int, item: BaseModel) -> None:
        # perf_counter is system-wide on Windows and Linux, so a test in another
        # process can compare it with its own.
        received.append(
            {**item.model_dump(), "kind": kind, "number": number, "perf": time.perf_counter()}
        )

    @app.get("/health")
    async def health() -> dict:
        return {"name": "mock", "version": "echo-1", "ready": True}

    @app.post("/reset")
    async def reset(request: Reset) -> dict:
        events.clear()
        received.clear()
        run["run_id"] = request.run_id
        return {"ok": True}

    @app.post("/event")
    async def event(item: Event) -> dict:
        note("event", item.seq, item)
        await asyncio.sleep(event_delay)
        if item.seq in (fail_events or ()):
            raise HTTPException(500, "mock event failure")
        events[item.seq] = item
        return {"ok": True}

    @app.post("/question")
    async def question(item: Question) -> dict:
        note("question", item.question_no, item)
        began = time.perf_counter()
        context = context_text
        if context is None:
            context = f"Question from {item.author} at {item.timestamp}: {item.text}"
        last_event_seq = max(events, default=0)
        build_ms = (time.perf_counter() - began) * 1000
        await asyncio.sleep((slow_questions or {}).get(item.question_no, question_delay))
        if item.question_no in (fail_questions or ()):
            raise HTTPException(500, "mock question failure")
        escalated = item.question_no in (escalate_questions or ())
        escalation = {
            "reason": "MOCK escalation, asked for with --escalate-question: nothing was compared",
            "competing_values": ["MOCK value 1", "MOCK value 2"],
            "evidence": ["MOCK evidence 1: made up", "MOCK evidence 2: made up"],
        }
        return {
            "question_no": item.question_no,
            "status": "escalated" if escalated else "answered",
            "answer": f"Mock echo: {item.text}",
            "escalation": escalation if escalated else None,
            "context_text": context,
            "recall_texts": recall_texts or [],
            "last_event_seq": last_event_seq,
            "build_ms": round(build_ms, 3),
            "model_ms": 0.0,  # no model is called
        }

    @app.get("/received")
    async def arrivals() -> dict:
        return {"run_id": run["run_id"], "received": received}

    return app


def _slow(value: str) -> tuple[int, float]:
    number, seconds = value.split("=", 1)
    return int(number), float(seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="ShiftMate mock architecture (echo)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--question-delay", type=float, default=0.0, metavar="SECONDS")
    parser.add_argument("--event-delay", type=float, default=0.0, metavar="SECONDS")
    parser.add_argument("--slow-question", type=_slow, action="append", default=[], metavar="N=SECONDS")
    parser.add_argument("--fail-question", type=int, action="append", default=[], metavar="N")
    parser.add_argument("--fail-event", type=int, action="append", default=[], metavar="SEQ")
    parser.add_argument("--context-file", type=Path, metavar="PATH")
    parser.add_argument("--recall-file", type=Path, action="append", default=[], metavar="PATH")
    parser.add_argument("--escalate-question", type=int, action="append", default=[], metavar="N")
    args = parser.parse_args()
    app = create_app(
        args.question_delay,
        args.event_delay,
        dict(args.slow_question),
        set(args.fail_question),
        set(args.fail_event),
        args.context_file.read_text(encoding="utf-8") if args.context_file else None,
        [path.read_text(encoding="utf-8") for path in args.recall_file],
        set(args.escalate_question),
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
