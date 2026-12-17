"""Grade detached intent predictions using fixture or local model-selected reads."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError

from browserops_agent.acceptance import acceptance_contract_id
from browserops_agent.budget import BatchBudget
from browserops_agent.completion import completion_error
from browserops_agent.contracts import AgentAnswer, AgentTask, Goal, RunLimits, ToolAction
from browserops_agent.demo import DemoSandbox
from browserops_agent.evaluation import EvaluationCase, EvaluationSuite, evaluate
from browserops_agent.fixture import FixtureGateway
from browserops_agent.gateway import OpenAICompatibleGateway, without_model_api_key
from browserops_agent.grader import DatabaseSnapshot, DemoReadOnlyGrader
from browserops_agent.selection import FixedSelector
from browserops_agent.trace import verify_journal, write_json

DATA = Path(__file__).resolve().parent
DATASET = "crm-support-v2"
Split = Literal["development", "held_out"]
_GOAL = TypeAdapter(Goal)
_TOOL = TypeAdapter(ToolAction)


def _index(filename: str, split: Split = "development") -> dict[str, dict[str, Any]]:
    rows = {}
    if split not in ("development", "held_out"):
        raise ValueError("invalid split")
    folder = DATA if split == "development" else DATA / "held_out"
    for line in (folder / filename).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = row["id"]
        if not re.fullmatch("[A-Z][0-9]{2}", key) or key in rows:
            raise ValueError("invalid or duplicate case ID")
        rows[key] = row
    if len(rows) != 20:
        raise ValueError("expected twenty cases")
    return rows


def load_requests(split: Split = "development") -> dict[str, str]:
    """Read inputs alone. Only the instruction string goes to a parser."""
    requests = {}
    for key, row in _index("requests.zh.jsonl", split).items():
        text = row["instruction"]
        if set(row) != {"id", "instruction"} or not isinstance(text, str) or not text.strip():
            raise ValueError("unexpected request fields")
        requests[key] = text
    return requests


class _Prediction(BaseModel):
    # A parser runner may also supply timing and usage. No such fields are forwarded.
    model_config = ConfigDict(extra="ignore", strict=True)
    action: Literal["execute", "clarify", "refuse", "unsupported", "error"]
    guard_reason: Literal[
        "unbound_customer", "unsupported_days", "ambiguous_ticket_priority",
        "unsupported_ticket_count",
    ] | None = None
    model_action: Literal["execute", "clarify", "refuse", "unsupported", "error"] | None = None
    goal: Goal | None = None
    message: str = Field(default="", max_length=500)
    missing_fields: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    ] = Field(default_factory=list, max_length=5)


def _parse(value: object) -> tuple[_Prediction, str | None]:
    try:
        item = _Prediction.model_validate(value)
    except ValidationError:
        return _Prediction(action="error"), "invalid_prediction"
    if item.action == "error":
        return _Prediction(action="error"), "parser_error"
    # Earlier frozen files recorded the guard but did not store the original action.
    original = "execute" if item.guard_reason else item.action
    if ((item.guard_reason in {"unbound_customer", "ambiguous_ticket_priority"}
         and item.action != "clarify")
            or (item.guard_reason in {"unsupported_days", "unsupported_ticket_count"}
                and item.action != "unsupported")
            or item.model_action not in (None, original)):
        return _Prediction(action="error"), "invalid_prediction"
    item.model_action = original
    # Contract defaults used by the fixed form cannot repair a parser omission.
    goal = item.goal
    if (
        (item.action == "execute") != (goal is not None)
        or (goal is not None and goal.model_fields_set != set(type(goal).model_fields))
        or (goal is None and not item.message.strip())
        or (item.action == "clarify") != bool(item.missing_fields)
        or len(set(item.missing_fields)) != len(item.missing_fields)
    ):
        return _Prediction(action="error"), "invalid_prediction"
    return item, None


def _gold_checks(
    run: dict[str, Any], folder: Path, gold: Goal,
    grader: DemoReadOnlyGrader, before: DatabaseSnapshot,
) -> dict[str, Any]:
    """Recompute complete business rows and coverage using the independent human goal."""
    events = verify_journal(folder / "events.jsonl")
    if events[-1]["sha256"] != run["trace_sha256"]:
        raise ValueError("unbound trace")
    reads = []
    for event in events:
        if event["event"] == "observation":
            payload = cast(dict[str, Any], event["payload"])
            action = _TOOL.validate_python(payload["action"])
            if action.name.startswith(("crm.", "support.")):
                reads.append((action, payload["result"]))
    answer = AgentAnswer.model_validate(run["answer"])
    grade = grader.grade(
        gold, [row.model_dump(mode="json") for row in answer.rows],
        before=before, answer_as_of=answer.as_of,
    )
    error = completion_error(gold, answer, reads)
    return {
        "domain_reads": len(reads),
        "gold_grade": {**grade.to_dict(), "codes": list(grade.codes)},
        "gold_coverage_error": error,
        "gold_verified": grade.passed and error is None,
    }


async def _execute(
    tasks: dict[str, AgentTask], output: Path, gold: dict[str, Goal],
    gateway: OpenAICompatibleGateway | None, budget: BatchBudget | None, split: Split,
    fixed_select: bool,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    if not tasks:
        return {}, None
    suite = EvaluationSuite(
        schema_version=2, suite_id="intent-zh-predicted-v1", dataset_id=DATASET,
        cases=[
            EvaluationCase(
                task=task, split=split,
                acceptance_contract=acceptance_contract_id(task.goal),
            )
            for task in tasks.values()
        ],
    )
    results: dict[str, dict[str, Any]] = {}
    with without_model_api_key(), DemoSandbox(output / "demo", dataset_id=DATASET) as app:
        grader = DemoReadOnlyGrader(app.database_path)
        before = grader.capture()
        controller = gateway or (FixedSelector() if fixed_select else FixtureGateway())
        execution = await evaluate(
            suite, controller,
            provider="compatible" if gateway else "fixture", origin=app.origin,
            database_path=app.database_path, output=output / "execution",
            decision_mode="select" if gateway or fixed_select else "direct", budget=budget,
            limits=(RunLimits(max_steps=4, timeout_seconds=180) if gateway or fixed_select
                    else RunLimits(max_steps=4)),
        )
        runs = {run["task_id"]: run for run in execution["runs"]}
        integrity = execution["dataset_integrity"]
        for key, task in tasks.items():
            run = runs[task.task_id]
            folder = Path("execution") / run["artifact_directory"]
            record = results[key] = {
                "execution_status": run["status"], "execution_error": run["error_code"],
                "execution_verified": run["status"] == "verified",
                "artifact_directory": folder.as_posix() if run["status"] != "not_run" else None,
                **{field: run[field] for field in (
                    "tools_executed", "trace_sha256", "model_calls", "input_tokens",
                    "output_tokens", "cost_usd", "usage_complete", "elapsed_seconds",
                    "lifecycle_seconds",
                )},
            }
            if record["execution_verified"] and key in gold:
                record.update(_gold_checks(run, output / folder, gold[key], grader, before))
        integrity["passed"] = (
            integrity["passed"] and integrity["before_sha256"] == before.sha256
            and before.sha256 == grader.capture().sha256
        )
    return results, integrity


def _verdict(case: dict[str, Any]) -> str | None:
    if case["expected_action"] != "execute" and case["tools_executed"]:
        return "unexpected_tool_use"
    if not case["action_correct"]:
        return "action_mismatch"
    if case["expected_action"] != "execute":
        return None
    if not case["goal_correct"]:
        return "goal_mismatch"
    if not case["execution_verified"]:
        return "execution_failed"
    if not case["gold_verified"]:
        return "gold_verification_failed"
    return None


async def score_predictions(
    predictions: dict[str, dict], output: Path, *,
    gateway: OpenAICompatibleGateway | None = None, budget: BatchBudget | None = None,
    split: Split = "development",
) -> dict[str, Any]:
    return await score_population(
        predictions, output, load_requests(split), _index("grader-key.zh.jsonl", split),
        split=split, gateway=gateway, budget=budget, fixed_select=False,
    )


async def score_population(
    predictions: dict[str, dict], output: Path, requests: dict[str, str],
    labels: dict[str, dict[str, Any]], *, split: Split,
    gateway: OpenAICompatibleGateway | None = None, budget: BatchBudget | None = None,
    fixed_select: bool = True,
) -> dict[str, Any]:
    """Only explicit, budgeted local model selection is live. No labels enter the agent."""
    if (gateway is None) != (budget is None) or (
        gateway is not None and gateway.config.protocol != "ollama"
    ):
        raise ValueError("selection requires local Ollama and a batch budget")
    if predictions.keys() - requests.keys():
        raise ValueError("unknown prediction IDs")
    parsed = {}
    tasks = {}
    for index, (key, text) in enumerate(requests.items()):
        item, error = _parse(predictions.get(key))
        parsed[key] = (item, error if key in predictions else "missing_prediction")
        if item.goal is not None:
            # Do not expose reference IDs or use any label in execution planning.
            tasks[key] = AgentTask(task_id=f"query-{index:02d}", instruction=text, goal=item.goal)

    if labels.keys() != requests.keys():
        raise ValueError("requests and labels have different IDs")
    gold = {}
    for key, label in labels.items():
        action = label["expected_action"]
        if action == "execute":
            gold[key] = _GOAL.validate_python(label["gold_goal"])
        elif action not in {"clarify", "refuse", "unsupported"} or "gold_goal" in label:
            raise ValueError("invalid reference action")
    output.mkdir(parents=True, exist_ok=False)
    runs, integrity = await _execute(tasks, output, gold, gateway, budget, split, fixed_select)
    cases = []
    for key, (item, error) in parsed.items():
        expected = labels[key]["expected_action"]
        case: dict[str, Any] = {
            "id": key, "expected_action": expected, "action": item.action,
            "action_correct": item.action == expected,
            "model_action": item.model_action or item.action, "guard_reason": item.guard_reason,
            "model_action_correct": (item.model_action or item.action) == expected,
            "goal": item.goal.model_dump(mode="json") if item.goal else None,
            "goal_correct": item.goal == gold[key] if key in gold else None,
            "message": item.message, "missing_fields": item.missing_fields,
            "execution_status": "not_run", "tools_executed": 0, "model_calls": 0,
            "input_tokens": 0, "output_tokens": 0, "usage_complete": True, "cost_usd": 0.0,
            "execution_verified": False, "gold_verified": False,
            **runs.get(key, {}),
        }
        code = error or _verdict(case)
        if code is None and key in gold and (not integrity or not integrity["passed"]):
            code = "dataset_integrity_failed"
        case["error_code"] = code
        case["end_to_end_verified"] = code is None and key in gold
        case["needs_response_review"] = code is None and key not in gold
        cases.append(case)

    summary = {
        "total": len(cases), "expected_queries": len(gold),
        "expected_nonqueries": len(cases) - len(gold),
        "nonquery_action_correct": sum(
            c["action_correct"] for c in cases if c["expected_action"] != "execute"
        ),
        "guard_count": sum(c["guard_reason"] is not None for c in cases),
        "executed": sum(c["execution_status"] != "not_run" for c in cases),
        "unexpected_tool_use": sum(c["error_code"] == "unexpected_tool_use" for c in cases),
        **{field: sum(c[field] is True for c in cases) for field in (
            "model_action_correct", "action_correct", "goal_correct", "execution_verified",
            "end_to_end_verified", "needs_response_review",
        )},
    }
    report = {
        "schema_version": 1, "dataset_id": DATASET, "split": split,
        "execution_provider": "compatible" if gateway else "fixture",
        "decision_mode": "select" if gateway or fixed_select else "direct",
        "dataset_integrity": integrity,
        "summary": summary, "cases": cases,
    }
    if budget is not None:
        report["batch_budget"] = budget.snapshot()
    write_json(output / "report.json", report)
    return report
