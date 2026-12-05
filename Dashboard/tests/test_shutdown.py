"""Ctrl+C / Ctrl+Break on a real uvicorn process while an SSE client is connected."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"


def test_server_with_a_connected_stream_shuts_down(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = tmp_path / "server.log"
    with log.open("wb") as output:
        server = subprocess.Popen(
            # Deliberately without --timeout-graceful-shutdown.
            [sys.executable, "-m", "uvicorn", "backend.api:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            # Its own group, so that the signal does not reach pytest.
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0,
        )
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.05)
        with httpx.Client(trust_env=False, timeout=5) as client:
            with client.stream("GET", f"http://127.0.0.1:{port}/api/stream") as response:
                lines = response.iter_lines()
                assert next(lines) == "event: clock"
                os.kill(server.pid, signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    raise AssertionError("server still running 5 s after the signal:\n" + log.read_text())
                list(lines)  # the response was completed, not cut off
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(timeout=5)
    assert "Finished server process" in log.read_text()
