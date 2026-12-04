"""The batch cutoff fixes the sample population before evidence inspection."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from browserops_agent.benchmarks import runner
from browserops_agent.contracts import AgentTask


async def test_results_finishing_after_cutoff_do_not_enter_throughput(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Workspace:
        baseline_sha256 = "baseline"
        context = SimpleNamespace(
            database_path=tmp_path / "unused.sqlite3",
            artifact_root=tmp_path / "source",
        )

        def __init__(self) -> None:
            self.rows: dict[str, dict[str, Any]] = {}
            self.reads: list[str] = []
            self.verification_started = False

        def enqueue(self, task: AgentTask, run_id: str) -> None:
            self.rows[run_id] = {
                "id": run_id,
                "status": "verified" if len(self.rows) == 0 else "running",
                "error_code": None,
                "attempt_count": 1,
                "artifact_dir": str(self.context.artifact_root / run_id / "attempt-001"),
            }

        def get_run(self, run_id: str) -> dict[str, Any]:
            self.reads.append(run_id)
            return deepcopy(self.rows[run_id])

        def events(self, run_id: str) -> list[dict[str, Any]]:
            events = [
                {"kind": "queued", "attempt_count": 0, "created_at": 10.0},
                {"kind": "claimed", "attempt_count": 1, "created_at": 10.1},
            ]
            if self.rows[run_id]["status"] == "verified":
                events.append({"kind": "verified", "attempt_count": 1, "created_at": 10.2})
            return events

        def business_sha256(self) -> str:
            return self.baseline_sha256

    workspace = Workspace()
    validated = []

    def verify(**kwargs: Any) -> dict[str, bool]:
        # This is outside the measurement window. Simulate another real worker
        # finishing while the controller verifies an earlier terminal sample.
        validated.append(kwargs["record"]["id"])
        workspace.verification_started = True
        for row in workspace.rows.values():
            row["status"] = "verified"
        return {"result_verified": True}

    monkeypatch.setattr(
        runner,
        "DemoReadOnlyGrader",
        lambda _path: SimpleNamespace(capture=lambda: SimpleNamespace(sha256="baseline")),
    )
    monkeypatch.setattr(runner, "verify_success", verify)
    monkeypatch.setattr(runner, "export_attempt", lambda *_args: [])
    result = await runner._batch(
        cast(Any, workspace),
        [cast(Any, SimpleNamespace(process=SimpleNamespace(returncode=1)))],
        runner.BenchmarkConfig(concurrency=(2,), samples_per_level=2),
        count=2,
        level=2,
        phase="measured",
        output=tmp_path / "output",
    )

    assert workspace.verification_started
    assert all(row["status"] == "verified" for row in workspace.rows.values())
    assert result["error_code"] == "load_worker_exited_early"
    assert result["passed"] is False
    assert result["summary"]["attempted"] == 2
    assert result["summary"]["independently_verified"] == 1
    assert result["summary"]["terminal"] == 1
    assert result["summary"]["incomplete"] == 1
    assert validated == ["RUN-C2-MEASURED-0000"]
    unfinished = result["samples"][1]
    assert unfinished["status"] == "running"
    assert unfinished["result_verified"] is False
    assert unfinished["observed_seconds"] is None
    assert unfinished["end_to_end_seconds"] is None
    assert unfinished["events"] == []


async def test_load_cleanup_attempts_every_worker_and_retains_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    closed = []

    class Workspace:
        root = tmp_path / "private"
        baseline_sha256 = "unchanged"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def business_sha256(self):
            return self.baseline_sha256

    class Worker:
        def __init__(self, index):
            self.index = index
            self.tracked = set()

        async def close(self):
            closed.append(self.index)
            if self.index == 1:
                raise RuntimeError("one worker cleanup failed")

    workers = [Worker(0), Worker(1)]

    async def start(*_args):
        return workers.pop(0)

    async def batch(*_args, **_kwargs):
        return {"passed": True, "samples": []}

    monkeypatch.setattr(runner, "BenchmarkWorkspace", Workspace)
    monkeypatch.setattr(runner, "start_worker", start)
    monkeypatch.setattr(runner, "_batch", batch)
    monkeypatch.setattr(runner, "resource_snapshot", lambda: {"status": "test"})
    result = await runner._load_level(
        2, runner.BenchmarkConfig(concurrency=(2,), samples_per_level=2), tmp_path / "output"
    )
    assert closed == [1, 0]
    assert result["measured"]["passed"] is True
    assert result["passed"] is False
    assert result["error_code"] == "load_cleanup_failed"
    assert result["cleanup"]["errors"] == ["RuntimeError"]
    assert result["resources_after_cleanup"] == {"status": "test"}
