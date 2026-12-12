"""Run a bounded read-only agent, an isolated demo, or the regression suite."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from browserops_browser import ControlledBrowserSession

from .budget import BatchBudget
from .contracts import AgentTask, CustomerSegmentGoal, RunLimits
from .demo import DemoSandbox
from .evaluation import evaluate, load_suite, validate_evaluation_config
from .fixture import FixtureGateway
from .gateway import (
    GatewayConfig,
    GatewayError,
    ModelGateway,
    OpenAICompatibleGateway,
    without_model_api_key,
)
from .grader import DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .tools import ReadOnlyToolRegistry
from .trace import verify_journal
from .worker import add_worker_arguments, run_worker_command


def _gateway(provider: str) -> ModelGateway:
    return FixtureGateway() if provider == "fixture" else OpenAICompatibleGateway(
        GatewayConfig.from_env()
    )


def _task(path: str | None) -> AgentTask:
    if path is not None:
        return AgentTask.model_validate_json(Path(path).read_text(encoding="utf-8"))
    return AgentTask(
        task_id="demo-high-inactive-14",
        instruction="Find all high-priority customers not contacted for at least 14 days.",
        goal=CustomerSegmentGoal(priority="high", inactive_days=14),
    )


def _default_suite() -> Path:
    """Locate the public suite in the installed wheel or its source checkout."""
    package = Path(__file__).resolve().parent
    installed = package / "data" / "tasks.readonly.v2.json"
    if installed.is_file():
        return installed
    # Editable development keeps the canonical suite in the repository. This
    # path is anchored to this module, never to the caller's working directory.
    return package.parents[1] / "evals" / "opsbench" / "tasks.readonly.v2.json"


async def _run_one(
    task: AgentTask, origin: str, output: Path, gateway: ModelGateway,
    database: str | Path | None, limits: RunLimits,
) -> int:
    async with ControlledBrowserSession({origin}, output) as session:
        result = await ReadOnlyAgent(gateway, limits).run(
            task, ReadOnlyToolRegistry(session, origin), artifact_dir=output,
            grader=DemoReadOnlyGrader(database) if database else None,
        )
    print(json.dumps({**result.to_dict(), "artifacts": str(output.resolve())}, indent=2))
    # Unverified completion is deliberately distinct in process exit status.
    if result.status == "verified":
        return 0
    return 3 if result.status == "completed_unverified" else 1


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for name in ("demo", "run", "eval"):
        command = commands.add_parser(name)
        command.add_argument("--provider", choices=("fixture", "compatible"), default="fixture")
        command.add_argument("--output", type=Path)
        command.add_argument("--max-steps", type=int, default=8)
        command.add_argument("--timeout-seconds", type=float, default=90.0)
        if name != "eval":
            command.add_argument("--task", required=name == "run")
        else:
            command.add_argument(
                "--suite", type=Path, default=_default_suite()
            )
            command.add_argument(
                "--repetitions", type=int, default=1,
                help="Repeat each public regression task 1–10 times (each run can call a model)",
            )
            command.add_argument(
                "--decision-mode", choices=("direct", "select"), default="direct",
                help="Select tools with a model and assemble complete rows from observations.",
            )
            command.add_argument(
                "--batch-budget", nargs=4, type=int,
                metavar=("REQUESTS", "TOKENS", "MICRO_USD", "INPUT_RESERVE"),
                help="Compatible evaluations only. Requires both model token prices.",
            )
            command.add_argument(
                "--order-seed", type=int, default=0,
                help="Reproducible per-repeat case ordering seed, 0 through 2^32-1",
            )
        if name == "run":
            command.add_argument("--origin", required=True)
            command.add_argument(
                "--database", help="SQLite file actually served by this origin; omit if unavailable"
            )
    worker = commands.add_parser("worker")
    add_worker_arguments(worker)

    benchmark = commands.add_parser(
        "benchmark", help="Measure fixture-only secure workers and real fault recovery"
    )
    benchmark.add_argument("--output", type=Path)
    benchmark.add_argument("--concurrency", type=int, nargs="+", default=[1, 2, 4])
    benchmark.add_argument("--samples-per-level", type=int, default=12)
    benchmark.add_argument("--warmup-per-worker", type=int, default=1)
    benchmark.add_argument("--fault-repetitions", type=int, default=1)
    benchmark.add_argument("--poll-seconds", type=float, default=0.025)
    benchmark.add_argument("--batch-timeout-seconds", type=float, default=180)
    benchmark.add_argument("--total-timeout-seconds", type=float, default=600)

    replay = commands.add_parser("replay")
    replay.add_argument("journal", type=Path)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "worker":
            return run_worker_command(args)
        if args.command == "benchmark":
            # Benchmark-only dependencies and fixture state are never loaded by
            # help, replay, or the ordinary agent/worker commands.
            from .benchmarks.runner import BenchmarkConfig, run_benchmark

            config = BenchmarkConfig(
                concurrency=tuple(args.concurrency),
                samples_per_level=args.samples_per_level,
                warmup_per_worker=args.warmup_per_worker,
                fault_repetitions=args.fault_repetitions,
                poll_seconds=args.poll_seconds,
                batch_timeout_seconds=args.batch_timeout_seconds,
                total_timeout_seconds=args.total_timeout_seconds,
            )
            output = args.output or Path("artifacts") / f"benchmark-{uuid.uuid4().hex[:12]}"
            report = asyncio.run(run_benchmark(output, config))
            print(json.dumps({
                "status": report["status"], "error_code": report.get("error_code"),
                "report": str((output / "report.json").resolve()),
            }, indent=2))
            return 0 if report["status"] == "passed" else 1
        if args.command == "replay":
            events = verify_journal(args.journal)
            run_file = args.journal.parent / "run.json"
            run = json.loads(run_file.read_text(encoding="utf-8"))
            if run.get("trace_sha256") != events[-1]["sha256"]:
                raise ValueError("run.json does not reference the verified terminal event")
            terminal = events[-1]["payload"]
            if not isinstance(terminal, dict) or run.get("status") != terminal.get("status"):
                raise ValueError("run.json status disagrees with the terminal event")
            print(json.dumps({
                "events": len(events), "status": run["status"],
                "trace_sha256": events[-1]["sha256"], "journal_integrity": "verified",
            }, indent=2))
            return 0
        limits = RunLimits(max_steps=args.max_steps, timeout_seconds=args.timeout_seconds)
        suite = load_suite(args.suite) if args.command == "eval" else None
        if suite is not None:
            if args.decision_mode == "select" and args.provider != "compatible":
                raise ValueError("select requires a compatible model")
            validate_evaluation_config(
                suite, repetitions=args.repetitions, order_seed=args.order_seed,
                provider=args.provider,
            )
        gateway = _gateway(args.provider)
        budget = None
        if args.command == "eval" and args.batch_budget is not None:
            if not isinstance(gateway, OpenAICompatibleGateway):
                raise GatewayError("batch_configuration")
            budget = BatchBudget(gateway.config, *args.batch_budget)
        output = args.output or Path("artifacts") / f"{args.command}-{uuid.uuid4().hex[:12]}"
        output.mkdir(parents=True, exist_ok=False)
        with without_model_api_key():
            if args.command == "run":
                return asyncio.run(_run_one(
                    _task(args.task), args.origin, output, gateway, args.database, limits
                ))
            with DemoSandbox(
                output / "demo-server",
                dataset_id=suite.dataset_id if suite is not None else "crm-baseline-v1",
            ) as sandbox:
                if args.command == "demo":
                    return asyncio.run(_run_one(
                        _task(args.task), sandbox.origin, output, gateway,
                        sandbox.database_path, limits,
                    ))
                assert suite is not None
                report = asyncio.run(evaluate(
                    suite, gateway, provider=args.provider, origin=sandbox.origin,
                    database_path=sandbox.database_path, output=output, limits=limits,
                    repetitions=args.repetitions, order_seed=args.order_seed, budget=budget,
                    decision_mode=args.decision_mode,
                ))
                summary = {key: value for key, value in report.items() if key != "runs"}
                print(json.dumps(summary, indent=2))
                return 0 if report["status"] == "passed" else 1
    except GatewayError as exc:
        print(f"Model gateway configuration/request failed: {exc.code}", file=sys.stderr)
        return 2
    except (OSError, ValueError, TimeoutError) as exc:
        print(f"Run could not start or artifact validation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
