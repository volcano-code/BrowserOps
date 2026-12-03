"""Cancel a real Chromium attempt while its local fixture provider is pending."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from browserops_agent.contracts import AgentTask, CustomerLookupGoal
from browserops_agent.demo import DemoSandbox
from browserops_agent.trace import verify_journal
from browserops_agent.worker import WorkerSettings, process_one_run_async
from browserops_demo.store import DemoStore


@pytest.fixture(autouse=True)
def explicit_demo_worker_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSEROPS_AUTH_MODE", "demo")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_cancel_closes_real_browser_and_preserves_cancelled_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested = threading.Event()
    release = threading.Event()

    class PendingProvider(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requested.set()
            release.wait(timeout=25)
            with suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(503)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), PendingProvider)
    thread = threading.Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
    monkeypatch.setenv("BROWSEROPS_MODEL_NAME", "pending-local-fixture")
    monkeypatch.setenv("BROWSEROPS_MODEL_API_KEY", "test-local-fixture-only")
    monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", f"http://127.0.0.1:{provider.server_port}/v1")
    monkeypatch.setenv("BROWSEROPS_MODEL_TIMEOUT_SECONDS", "30")
    worker: asyncio.Task | None = None
    try:
        with DemoSandbox(tmp_path / "demo") as demo:
            monkeypatch.setenv("BROWSEROPS_AGENT_ORIGIN", demo.origin)
            queue = DemoStore(demo.database_path)
            try:
                task = AgentTask(
                    task_id="BROWSER-CANCEL", instruction="Find customer CUST-0005.",
                    goal=CustomerLookupGoal(customer_id="CUST-0005"),
                )
                queue.create_agent_run(
                    "RUN-BROWSER-CANCEL", task.task_id, task.model_dump_json(),
                    "compatible", "browser-cancel-fixture",
                )
                worker = asyncio.create_task(process_one_run_async(
                    tmp_path / "runs", run_id="RUN-BROWSER-CANCEL", queue=queue,
                    settings=WorkerSettings(lease_seconds=10, heartbeat_seconds=0.1),
                ))
                assert await asyncio.to_thread(requested.wait, 20), "provider request never started"
                active = queue.get_agent_run("RUN-BROWSER-CANCEL")
                assert active is not None and active["status"] == "running"
                queue.request_agent_run_cancel("RUN-BROWSER-CANCEL")
                result = await asyncio.wait_for(worker, timeout=15)
                assert result is not None and result["status"] == "cancelled", result
                saved = queue.get_agent_run("RUN-BROWSER-CANCEL")
                assert saved is not None and saved["result_json"] is None
                directory = Path(saved["artifact_dir"])
                runtime = json.loads((directory / "run.json").read_text())
                assert runtime["status"] == "cancelled"
                events = verify_journal(directory / "events.jsonl")
                assert events[-1]["payload"]["status"] == "cancelled"
                assert json.loads((directory / "worker-result.json").read_text()) == {
                    "error_code": "worker_interrupted"
                }
            finally:
                if worker is not None and not worker.done():
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
                queue.close()
    finally:
        release.set()
        provider.shutdown()
        provider.server_close()
        thread.join(timeout=3)
