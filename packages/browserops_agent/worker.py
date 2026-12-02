"""Single-process worker for the persistent demo Agent task queue.

This is a cloud-development worker, not a durable multi-worker scheduler. A crashed
worker can leave a row in running state; production lease expiry/recovery is a later
milestone and must not be simulated by blindly re-running an unknown outcome.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from browserops_browser import ControlledBrowserSession
from browserops_demo.store import store

from .contracts import AgentTask, RunLimits
from .fixture import FixtureGateway
from .gateway import GatewayConfig, GatewayError, OpenAICompatibleGateway
from .grader import DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .tools import ReadOnlyToolRegistry


def _gateway(provider: str):
    if provider == "fixture":
        return FixtureGateway()
    if provider == "compatible":
        return OpenAICompatibleGateway(GatewayConfig.from_env())
    raise ValueError("unsupported provider")


async def _execute(run: dict[str, Any], artifact_dir: Path) -> dict[str, Any]:
    task = AgentTask.model_validate_json(run["task_json"])
    origin = os.getenv("BROWSEROPS_AGENT_ORIGIN", "http://127.0.0.1:3100")
    limits = RunLimits(
        max_steps=int(os.getenv("BROWSEROPS_AGENT_MAX_STEPS", "8")),
        timeout_seconds=float(os.getenv("BROWSEROPS_AGENT_TIMEOUT_SECONDS", "90")),
    )
    gateway = _gateway(run["provider"])
    artifact_dir.mkdir(parents=True, exist_ok=False)
    async with ControlledBrowserSession({origin}, artifact_dir) as session:
        result = await ReadOnlyAgent(gateway, limits).run(
            task,
            ReadOnlyToolRegistry(session, origin),
            artifact_dir=artifact_dir,
            grader=DemoReadOnlyGrader(store.db_path),
        )
    return result.to_dict()


def process_one_run(
    output_root: str | Path | None = None, run_id: str | None = None
) -> dict[str, object] | None:
    """Claim and process one queued run; optionally target a specific run ID."""
    claimed = store.claim_next_agent_run(run_id=run_id)
    if claimed is None:
        return None
    root = Path(
        output_root or os.getenv("BROWSEROPS_AGENT_ARTIFACT_DIR", "artifacts/agent-runs")
    )
    artifact_dir = root / claimed["id"]
    try:
        result = asyncio.run(_execute(claimed, artifact_dir))
        status = str(result["status"])
        terminal_status = (
            status if status in {"verified", "completed_unverified"} else "failed"
        )
        error_code = result.get("error_code")
        result_json = json.dumps(result, ensure_ascii=False, sort_keys=True)
        if not store.finish_agent_run(
            claimed["id"], terminal_status, result_json, str(error_code) if error_code else None
        ):
            raise RuntimeError("agent run state changed before worker completion")
        return {
            "run_id": claimed["id"],
            "status": terminal_status,
            "result": result,
            "artifacts": str(artifact_dir),
        }
    except GatewayError as exc:
        store.finish_agent_run(claimed["id"], "failed", None, exc.code)
        return {"run_id": claimed["id"], "status": "failed", "error_code": exc.code}
    except Exception:
        # Do not persist exception text: it can contain provider/page data or secrets.
        store.finish_agent_run(claimed["id"], "failed", None, "worker_execution_failed")
        return {
            "run_id": claimed["id"],
            "status": "failed",
            "error_code": "worker_execution_failed",
        }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="process at most one queued run")
    parser.add_argument("--output-root", type=Path)
    args = parser.parse_args(argv)
    result = process_one_run(args.output_root)
    print(json.dumps(result or {"status": "queue_empty"}, ensure_ascii=False, indent=2))
    return 0 if result is None or result["status"] in {"verified", "completed_unverified"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
