"""Tests for the SSE clock stream, against a real uvicorn server on a free port."""

import asyncio
import json
import time

import httpx
import uvicorn

from backend.api import create_app
from backend.clock import SimClock


def test_stream_sends_the_clock_once_per_second():
    async def run():
        clock = SimClock(speed=600)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(clock),
                host="127.0.0.1",
                port=0,
                log_level="warning",
                timeout_graceful_shutdown=2,
            )
        )
        serving = asyncio.create_task(server.serve())
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(0.01)
                port = server.servers[0].sockets[0].getsockname()[1]
                messages = []
                async with httpx.AsyncClient(trust_env=False) as client:
                    url = f"http://127.0.0.1:{port}/api/stream"
                    async with client.stream("GET", url) as response:
                        assert response.status_code == 200
                        assert response.headers["content-type"].startswith("text/event-stream")
                        event = None
                        async for line in response.aiter_lines():
                            if line.startswith("event: "):
                                event = line.removeprefix("event: ")
                            elif line.startswith("data: "):
                                payload = json.loads(line.removeprefix("data: "))
                                messages.append((event, payload, time.perf_counter()))
                                if len(messages) == 1:
                                    clock.play()
                                if len(messages) == 4:
                                    break
        finally:
            server.should_exit = True
            await serving
        return messages

    messages = asyncio.run(run())
    assert {event for event, _, _ in messages} == {"clock"}
    payloads = [payload for _, payload, _ in messages]
    assert payloads[0] == {
        "sim_time": "2026-12-03T21:00:00",
        "state": "ready",
        "speed": 600,
        "reason": "initial",
    }
    assert [p["reason"] for p in payloads] == ["initial", "state", "tick", "tick"]
    assert [p["state"] for p in payloads[1:]] == ["running"] * 3
    assert payloads[2]["sim_time"] < payloads[3]["sim_time"]
    assert abs(messages[2][2] - messages[0][2] - 1.0) <= 0.1
    assert abs(messages[3][2] - messages[2][2] - 1.0) <= 0.1
