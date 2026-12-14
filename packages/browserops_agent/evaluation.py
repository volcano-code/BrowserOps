"""Versioned, repeated read-only evaluation with an explicit scheduled population.

Public fixtures exercise execution and acceptance contracts. Repetitions share
a synthetic dataset and are not independent model-quality measurements.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import platform
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from browserops_browser import ControlledBrowserSession

from .acceptance import acceptance_contract_id, acceptance_contract_sha256
from .budget import BatchBudget
from .contracts import AgentTask, RunLimits, StrictModel
from .evaluation_data import assert_evaluation_dataset
from .evaluation_evidence import verify_evaluation_result
from .evaluation_metrics import summarize, task_summary
from .gateway import ModelGateway, OpenAICompatibleGateway
from .grader import DatabaseSnapshot, DemoReadOnlyGrader
from .runtime import ReadOnlyAgent
from .selection import FixedSelector, selector_prompt
from .tools import ReadOnlyToolRegistry
from .trace import canonical_json, write_json

_DATASETS = Literal["crm-baseline-v1", "crm-support-v2"]
_LEGACY_GOALS = {"customer_lookup", "customer_segment", "ticket_lookup"}
_REPORT_FILES = (
    "manifest.json", "suite.json", "run-records.jsonl", "report.json", "report-summary.txt",
)


class EvaluationCase(StrictModel):
    split: Literal["development", "held_out"]
    task: AgentTask
    acceptance_contract: str | None = Field(default=None, min_length=1, max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_metadata(self) -> EvaluationCase:
        if self.acceptance_contract not in {None, acceptance_contract_id(self.task.goal)}:
            raise ValueError("evaluation acceptance contract does not match the goal")
        if len(self.tags) != len(set(self.tags)) or any(
            re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", tag) is None for tag in self.tags
        ):
            raise ValueError("evaluation tags must be unique bounded identifiers")
        return self


class EvaluationSuite(StrictModel):
    schema_version: Literal[1, 2]
    suite_id: str = Field(
        default="opsbench-readonly-v1", min_length=1, max_length=100,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    dataset_id: _DATASETS = "crm-baseline-v1"
    cases: list[EvaluationCase] = Field(min_length=1, max_length=100)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        # Literal integer matching otherwise accepts True and 1.0 in Pydantic.
        if type(value) is not int:
            raise ValueError("evaluation schema version must be an integer")
        return value

    @model_validator(mode="after")
    def valid_suite(self) -> EvaluationSuite:
        identifiers = [case.task.task_id for case in self.cases]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("evaluation task IDs must be unique")
        if self.schema_version == 2:
            if not {"suite_id", "dataset_id"} <= self.model_fields_set:
                raise ValueError("v2 suites require explicit suite_id and dataset_id")
            if any(case.acceptance_contract is None for case in self.cases):
                raise ValueError("v2 cases require an explicit acceptance contract")
        elif self.dataset_id != "crm-baseline-v1" or any(
            case.task.goal.kind not in _LEGACY_GOALS for case in self.cases
        ):
            raise ValueError("v1 suites use the baseline dataset and original goal contracts")
        return self


def load_suite(path: Path) -> EvaluationSuite:
    return EvaluationSuite.model_validate_json(path.read_text(encoding="utf-8"))


def validate_evaluation_config(
    suite: EvaluationSuite,
    *,
    repetitions: int = 1,
    order_seed: int = 0,
    provider: str = "fixture",
) -> None:
    """Validate configuration before creating output, a server, or a provider."""
    if type(repetitions) is not int or not 1 <= repetitions <= 10:
        raise ValueError("evaluation repetitions must be an integer between 1 and 10")
    if type(order_seed) is not int or not 0 <= order_seed <= 2**32 - 1:
        raise ValueError("evaluation order seed must be an integer between 0 and 2^32-1")
    if len(suite.cases) * repetitions > 1000:
        raise ValueError("evaluation may schedule at most 1000 runs")
    if provider not in {"fixture", "compatible"}:
        raise ValueError("unsupported evaluation provider")


def _sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _code_provenance() -> dict[str, object]:
    """Read only checkout identity; never export remotes or environment values."""
    root = Path(__file__).resolve().parents[2]
    unknown: dict[str, object] = {
        "git_commit": None, "tracked_worktree_dirty": None,
        "untracked_files_present": None, "python_version": platform.python_version(),
    }
    try:
        repository = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=root, check=True, capture_output=True,
            text=True, timeout=5,
        ).stdout.strip()
        if Path(repository).resolve() != root:
            return unknown
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True,
            text=True, timeout=5,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"], cwd=root,
            check=True, capture_output=True, text=True, timeout=5,
        ).stdout
        if re.fullmatch(r"[a-f0-9]{40}", revision) is None:
            raise ValueError("invalid revision")
        lines = dirty.splitlines()
        return {
            "git_commit": revision,
            "tracked_worktree_dirty": any(not line.startswith("??") for line in lines),
            "untracked_files_present": any(line.startswith("??") for line in lines),
            "python_version": platform.python_version(),
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        return unknown


def _plan(
    suite: EvaluationSuite, repetitions: int, order_seed: int,
) -> list[tuple[EvaluationCase, dict[str, Any]]]:
    scheduled: list[tuple[EvaluationCase, dict[str, Any]]] = []
    for repeat in range(1, repetitions + 1):
        cases = list(suite.cases)
        random.Random(f"browserops-eval-v2:{order_seed}:{repeat}").shuffle(cases)
        for position, case in enumerate(cases, 1):
            scheduled.append((case, {
                "run_id": f"{case.task.task_id}--r{repeat:03d}",
                "task_id": case.task.task_id,
                "goal_kind": case.task.goal.kind,
                "split": case.split,
                "tags": list(case.tags),
                "acceptance_contract": acceptance_contract_id(case.task.goal),
                "acceptance_contract_sha256": acceptance_contract_sha256(case.task.goal),
                "repeat": repeat,
                "position": position,
                "artifact_directory": f"repeat-{repeat:03d}/{case.task.task_id}",
                "status": "not_run",
                "error_code": None,
                "agent_status": None,
                "model_calls": None,
                "tools_executed": None,
                "elapsed_seconds": None,
                "lifecycle_seconds": None,
                "input_tokens": None,
                "output_tokens": None,
                "cost_usd": None,
                "usage_complete": False,
                "answer": None,
                "answer_sha256": None,
                "grade": None,
                "trace_sha256": None,
                "dataset_before_sha256": None,
                "dataset_after_sha256": None,
            }))
    return scheduled


def _empty_execution(record: dict[str, Any]) -> None:
    """Only use when the agent has provably not been invoked."""
    record.update({
        "model_calls": 0, "tools_executed": 0, "input_tokens": 0, "output_tokens": 0,
        "cost_usd": 0.0, "usage_complete": True,
    })


def _answer_fingerprint(answer: object) -> str | None:
    if not isinstance(answer, dict) or not isinstance(answer.get("rows"), list):
        return None
    # Answers are sets of complete rows; order has no acceptance significance.
    return _sha256({
        "as_of": answer.get("as_of"),
        "rows": sorted(canonical_json(row) for row in answer["rows"]),
    })


async def _run_case(
    case: EvaluationCase,
    record: dict[str, Any],
    gateway: ModelGateway,
    *,
    origin: str,
    output: Path,
    grader: DemoReadOnlyGrader,
    baseline: DatabaseSnapshot,
    limits: RunLimits,
    budget: BatchBudget | None = None,
    decision_mode: str = "direct",
) -> None:
    directory = output / record["artifact_directory"]
    directory.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    phase = "snapshot"
    try:
        before = await asyncio.to_thread(grader.capture)
        record["dataset_before_sha256"] = before.sha256
        if before.sha256 != baseline.sha256:
            _empty_execution(record)
            record.update(status="state_changed", error_code="business_state_changed_before_run")
            return
        phase = "setup"
        async with ControlledBrowserSession({origin}, directory) as session:
            phase = "execution"
            result = await ReadOnlyAgent(gateway, limits, budget, decision_mode).run(
                case.task, ReadOnlyToolRegistry(session, origin),
                artifact_dir=directory, grader=grader,
            )
            if result.task_id != case.task.task_id:
                raise ValueError("result task binding mismatch")
            result_value = json.loads(canonical_json(result.to_dict()))
            record.update(result_value)
            record["agent_status"] = result.status
            record["answer_sha256"] = _answer_fingerprint(record["answer"])
            if result.status == "verified":
                phase = "evidence"
                verify_evaluation_result(directory, case.task, limits, result_value, decision_mode)
            phase = "teardown"
        phase = "post_snapshot"
        after = await asyncio.to_thread(grader.capture)
        record["dataset_after_sha256"] = after.sha256
        if after.sha256 != baseline.sha256:
            record.update(status="state_changed", error_code="business_state_changed_after_run")
        elif record["status"] == "verified":
            grade = record.get("grade")
            if not isinstance(grade, dict) or not (
                grade.get("passed") is True
                and grade.get("before_sha256") == baseline.sha256
                and grade.get("after_sha256") == baseline.sha256
                and grade.get("acceptance_contract") == record["acceptance_contract"]
            ):
                record.update(status="evidence_error", error_code="grade_binding_mismatch")
    except (asyncio.CancelledError, KeyboardInterrupt):
        record.update(status="interrupted", error_code="evaluation_interrupted")
        raise
    except Exception:
        # Exception strings may contain provider URLs, credentials, or page text.
        code_by_phase = {
            "snapshot": ("evidence_error", "pre_snapshot_failed"),
            "setup": ("setup_error", "browser_setup_failed"),
            "execution": ("execution_error", "evaluation_run_failed"),
            "evidence": ("evidence_error", "evaluation_evidence_mismatch"),
            "teardown": ("evidence_error", "browser_teardown_failed"),
            "post_snapshot": ("evidence_error", "post_snapshot_failed"),
        }
        if phase in {"snapshot", "setup"}:
            _empty_execution(record)
        status, code = code_by_phase[phase]
        record.update(status=status, error_code=code)
    finally:
        record["lifecycle_seconds"] = time.monotonic() - started
        write_json(directory / "evaluation-record.json", record)


def _write_population(output: Path, records: list[dict[str, Any]]) -> None:
    temporary = output / "run-records.jsonl.tmp"
    temporary.write_text("".join(canonical_json(record) + "\n" for record in records),
                         encoding="utf-8")
    temporary.replace(output / "run-records.jsonl")


def _report(
    *,
    suite: EvaluationSuite,
    records: list[dict[str, Any]],
    provider: str,
    manifest_sha256: str,
    baseline: DatabaseSnapshot | None,
    final_snapshot: DatabaseSnapshot | None,
    repetitions: int,
    evaluation_seconds: float,
    finished: bool,
    error_code: str | None,
) -> dict[str, Any]:
    overall = summarize(records)
    integrity = (
        baseline is not None and final_snapshot is not None
        and baseline.sha256 == final_snapshot.sha256
        and all(
            record["dataset_before_sha256"] == baseline.sha256
            and record["dataset_after_sha256"] == baseline.sha256
            for record in records if record["status"] == "verified"
        )
        and not any(record["status"] == "state_changed" for record in records)
    )
    success = finished and integrity and overall["verified"] == overall["total"]
    tasks = {
        case.task.task_id: task_summary([
            record for record in records if record["task_id"] == case.task.task_id
        ])
        for case in suite.cases
    }
    return {
        "schema_version": 2,
        "suite_id": suite.suite_id,
        "suite_schema_version": suite.schema_version,
        "dataset_id": suite.dataset_id,
        "provider": provider,
        "benchmark_type": "deterministic_harness" if provider == "fixture" else "live_model",
        "interpretation": "descriptive_public_fixture_repetitions_not_independent_trials",
        "timing_scope": {
            "agent_seconds": "runtime-reported agent interval before final artifact serialization",
            "lifecycle_seconds": (
                "before snapshot, browser startup, agent, teardown, after snapshot"
            ),
            "evaluation_seconds": "evaluation through report construction, including checkpoints",
        },
        "status": "passed" if success else ("failed" if finished else "incomplete"),
        "error_code": error_code,
        "manifest_sha256": manifest_sha256,
        "repetitions": repetitions,
        "unique_tasks": len(suite.cases),
        "planned_runs": len(records),
        "observed_runs": overall["observed"],
        "evaluation_seconds": evaluation_seconds,
        **overall,
        "median_seconds": overall["agent_seconds"]["median"],
        "dataset_integrity": {
            "passed": integrity,
            "before_sha256": baseline.sha256 if baseline else None,
            "after_sha256": final_snapshot.sha256 if final_snapshot else None,
        },
        "splits": {
            split: summarize([record for record in records if record["split"] == split])
            for split in ("development", "held_out")
        },
        "goal_families": {
            goal: summarize([record for record in records if record["goal_kind"] == goal])
            for goal in sorted({case.task.goal.kind for case in suite.cases})
        },
        "tasks": tasks,
        "stable_verified_tasks": sum(task["stable_verified"] for task in tasks.values()),
        "runs": records,
    }


async def evaluate(
    suite: EvaluationSuite,
    gateway: ModelGateway,
    *,
    provider: str,
    origin: str,
    database_path: Path,
    output: Path,
    limits: RunLimits | None = None,
    budget: BatchBudget | None = None,
    decision_mode: str = "direct",
    repetitions: int = 1,
    order_seed: int = 0,
) -> dict[str, Any]:
    # Frozen Pydantic models still contain mutable lists. Revalidate and detach
    # the complete schedule before yielding to a browser or provider callback.
    suite = EvaluationSuite.model_validate_json(suite.model_dump_json())
    validate_evaluation_config(
        suite, repetitions=repetitions, order_seed=order_seed, provider=provider,
    )
    if decision_mode not in ("direct", "select") or (
        decision_mode == "select" and provider != "compatible"
        and not (provider == "fixture" and isinstance(gateway, FixedSelector))
    ):
        raise ValueError("select requires a compatible model or the fixed selector")
    if isinstance(gateway, FixedSelector) and (provider != "fixture" or decision_mode != "select"):
        raise ValueError("fixed selection must be identified as a fixture")
    limits = limits or RunLimits()
    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    if any((output / name).exists() for name in _REPORT_FILES) or any(
        (output / f"repeat-{repeat:03d}").exists() for repeat in range(1, repetitions + 1)
    ):
        raise ValueError("evaluation output already contains evaluation artifacts")
    planned = _plan(suite, repetitions, order_seed)
    records = [record for _, record in planned]
    suite_value = suite.model_dump(mode="json")
    grader = DemoReadOnlyGrader(database_path)
    baseline: DatabaseSnapshot | None = None
    final_snapshot: DatabaseSnapshot | None = None
    error_code: str | None = None
    finished = False
    manifest: dict[str, Any] = {
        "schema_version": 2,
        "suite_id": suite.suite_id,
        "suite_sha256": _sha256(suite_value),
        "dataset_id": suite.dataset_id,
        "dataset_before_sha256": None,
        "dataset_as_of": None,
        "contracts": {
            acceptance_contract_id(case.task.goal): acceptance_contract_sha256(case.task.goal)
            for case in suite.cases
        },
        "provider": provider,
        "limits": limits.model_dump(mode="json"),
        "repetitions": repetitions,
        "order_seed": order_seed,
        "ordering": "python_random_shuffle_separate_string_seed_per_repetition_v1",
        "planned_runs": len(records),
        "schedule": [{
            key: record[key]
            for key in ("run_id", "task_id", "repeat", "position", "artifact_directory")
        } for record in records],
        "code": _code_provenance(),
    }
    manifest["decision_mode"] = decision_mode
    if decision_mode == "select":
        plain = (isinstance(gateway, OpenAICompatibleGateway)
                 and gateway.config.response_format == "json_object")
        prompt = selector_prompt(plain)
        manifest["selection_prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    if isinstance(gateway, OpenAICompatibleGateway):
        cfg = gateway.config
        manifest["adapter"] = {
            "protocol": cfg.protocol, "format": cfg.response_format,
            "context_tokens": cfg.context_tokens if cfg.protocol == "ollama" else None,
            "max_output_tokens": cfg.max_output_tokens,
        }
    if budget is not None:
        manifest["batch_limits"] = budget.policy()
    # Exclusive reservation prevents a second invocation from overwriting this run.
    with (output / "manifest.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    write_json(output / "suite.json", suite_value)

    def checkpoint() -> dict[str, Any]:
        report = _report(
            suite=suite, records=records, provider=provider,
            manifest_sha256=_sha256(manifest), baseline=baseline,
            final_snapshot=final_snapshot, repetitions=repetitions,
            evaluation_seconds=time.monotonic() - started, finished=finished,
            error_code=error_code,
        )
        report["decision_mode"] = decision_mode
        if budget is not None:
            report["batch_budget"] = budget.snapshot()
        _write_population(output, records)
        write_json(output / "report.json", report)
        summary = {key: value for key, value in report.items() if key != "runs"}
        temporary = output / "report-summary.txt.tmp"
        temporary.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n",
                             encoding="utf-8")
        temporary.replace(output / "report-summary.txt")
        return report

    checkpoint()
    try:
        try:
            baseline = await asyncio.to_thread(grader.capture)
        except Exception:
            error_code = "initial_snapshot_failed"
            finished = True
            return checkpoint()
        manifest.update(
            dataset_before_sha256=baseline.sha256,
            dataset_as_of=baseline.as_of.isoformat(),
        )
        write_json(output / "manifest.json", manifest)
        try:
            assert_evaluation_dataset(baseline, suite.dataset_id)
        except ValueError:
            error_code = "dataset_profile_mismatch"
            finished = True
            return checkpoint()
        checkpoint()
        for case, record in planned:
            await _run_case(
                case, record, gateway, origin=origin, output=output,
                grader=grader, baseline=baseline, limits=limits, budget=budget,
                decision_mode=decision_mode,
            )
            if budget is not None and budget.stop_code is not None:
                error_code = budget.stop_code
                for pending in records:
                    if pending["status"] == "not_run":
                        pending["error_code"] = budget.stop_code
                break
            checkpoint()
        try:
            final_snapshot = await asyncio.to_thread(grader.capture)
            if final_snapshot.sha256 != baseline.sha256:
                error_code = "business_state_changed"
        except Exception:
            error_code = "final_snapshot_failed"
        finished = True
    except (asyncio.CancelledError, KeyboardInterrupt):
        error_code = "evaluation_interrupted"
        raise
    except Exception:
        error_code = "evaluation_controller_failed"
        raise
    finally:
        if not finished:
            checkpoint()
    return checkpoint()
