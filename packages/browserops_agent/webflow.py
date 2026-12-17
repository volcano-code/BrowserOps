"""An interactive Chinese query through the local read-only CRM, with offline replay."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from .contracts import AgentTask
from .demo import DemoSandbox
from .gateway import (
    GatewayConfig,
    GatewayError,
    ModelGateway,
    OpenAICompatibleGateway,
    without_model_api_key,
)
from .intent import IntentError, request_intent
from .trace import RunJournal, canonical_json, verify_journal, write_json
from .webdemo import execute_task, export_replay
from .webreader import LAYOUTS


def digest(data: object) -> str:
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()


def preview(goal: dict) -> str:
    kind = goal["kind"]
    customer = goal.get("customer_id") or "全部客户"
    if kind == "customer_lookup":
        return f"{customer} 的客户档案"
    if kind == "customer_support_overview":
        return f"{customer} 的客户档案和全部工单"
    if kind == "ticket_lookup":
        status = {None: "全部", "open": "未结", "closed": "已结"}[goal["status"]]
        return f"{customer} 的{status}工单"
    tier = {None: "不限", "high": "高", "medium": "中", "low": "低"}[goal["priority"]]
    days = goal["inactive_days"]
    age = "不限" if days is None else f"至少 {days} 天"
    summary = f"客户优先级{tier}，未联系时间{age}"
    if kind == "customer_followup_candidates":
        qualifier = "只计高优先级工单" if goal["high_priority_only"] else "工单优先级不限"
        summary += f"，未结工单至少 {goal['min_open_tickets']} 张，{qualifier}"
    return summary


async def run_flow(
    directory: Path,
    instruction: str,
    model: str,
    *,
    confirm: Callable[[str], bool],
    clarify: Callable[[str], str],
    task_id: str = "request",
    layout: str = "classic",
    intent: ModelGateway | None = None,
    fixture: DemoSandbox | None = None,
    headers: dict[str, str] | None = None,
) -> dict:
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("use a new directory for every request")
    if not instruction.strip() or len(instruction) > 4000 or layout not in LAYOUTS:
        raise ValueError("invalid instruction or layout")
    started = time.monotonic()
    gateway = intent or OpenAICompatibleGateway(
        GatewayConfig(
            base_url="http://127.0.0.1:11434",
            protocol="ollama",
            model=model,
            response_format="json_object",
            max_output_tokens=1024,
            timeout_seconds=90,
        )
    )
    journal = RunJournal(directory / "flow")
    journal.append(
        "run_started",
        dict(
            task_id=task_id,
            instruction=instruction,
            model=model,
            layout=layout,
            simulated=fixture is not None,
        ),
    )
    turns: list[dict] = []
    answer = None
    report: dict = dict(
        task=task_id,
        instruction=instruction,
        selector=model,
        layout=layout,
        goal=None,
        mode="intent",
        status="error",
        results=[],
        links={},
        source={},
        inference_calls=0,
        pages=0,
        recoveries=[],
        failure=None,
        input_tokens=0,
        output_tokens=0,
        source_checks=[],
        sql=None,
        grounding={},
        planning=None,
    )
    scope = ""
    approved = None
    reason = ""
    web = directory / "web"
    for turn in range(2):
        try:
            decision, reply = await request_intent(instruction, gateway, clarification=answer)
        except (IntentError, GatewayError) as exc:
            error = dict(
                action="error",
                goal=None,
                code=exc.code,
                usage=asdict(exc.usage) if exc.usage else {},
            )
            turns.append(error)
            journal.append("intent", error)
            report["failure"] = exc.code
            break
        current = dict(
            **decision.model_dump(),
            raw=json.loads(reply.content),
            usage=asdict(reply.usage),
            guard=decision.guard_reason,
            clarification=answer,
        )
        turns.append(current)
        journal.append("intent", current)
        reason = decision.message
        if decision.action == "clarify" and turn == 0:
            answer = clarify(decision.message).strip()
            if answer:
                journal.append("clarification", dict(answer=answer))
                continue
        if decision.action != "execute" or decision.goal is None:
            report["status"] = decision.action
            break
        task = AgentTask(task_id=task_id, instruction=instruction, goal=decision.goal)
        report["goal"] = task.goal.model_dump()
        scope = preview(report["goal"])
        fingerprint = digest(task.model_dump())
        journal.append("preview", dict(scope=scope, sha256=fingerprint))
        approved = confirm(scope) is True
        journal.append("confirmation", dict(approved=approved, sha256=fingerprint))
        if not approved:
            report["status"] = "cancelled"
            break
        if digest(task.model_dump()) != fingerprint:
            raise ValueError("scope changed after preview")
        journal.append("dispatch", task.model_dump())
        report = await execute_task(
            web,
            task,
            layout=layout,
            model=model,
            hybrid=True,
            fixture=fixture,
            headers=headers,
            dataset="journey" if fixture else "crm-support-v2",
        )
        journal.append(
            "verification",
            dict(
                status=report["status"],
                sql=report["sql"],
                runtime=report["runtime_sha256"],
                grounding=report["grounding"]["trace_sha256"],
            ),
        )
        break
    report["flow"] = dict(
        turns=turns, scope=scope, approved=approved, message=reason, simulated=fixture is not None
    )
    report["inference_calls"] += len(turns)
    for key in ("input_tokens", "output_tokens"):
        amounts = [report[key]] + [t["usage"].get(key) for t in turns]
        report[key] = None if None in amounts else sum(amounts)
    report["elapsed_seconds"] = round(time.monotonic() - started, 6)
    if not web.exists():
        web = directory
        write_json(directory / "browser-evidence.json", [])
    export_replay(web, report)
    if web != directory:
        (web / "replay.html").replace(directory / "replay.html")
    replay_hash = hashlib.sha256((directory / "replay.html").read_bytes()).hexdigest()
    journal.append(
        "run_finished", dict(status=report["status"], report=digest(report), replay=replay_hash)
    )
    verify_journal(journal.path)
    write_json(directory / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instruction")
    parser.add_argument("--ollama", default="qwen3:8b-q4_K_M")
    parser.add_argument("--layout", choices=LAYOUTS, default="classic")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    def ask(text):
        try:
            return input(text + "\n> ").strip()
        except EOFError:
            return ""

    with without_model_api_key():
        report = asyncio.run(
            run_flow(
                args.output,
                args.instruction,
                args.ollama,
                layout=args.layout,
                clarify=ask,
                confirm=lambda s: (
                    ask(f"请核对只读查询范围　{s}\n输入“确认”执行，其他输入取消。") == "确认"
                ),
            )
        )
    print(
        report["status"],
        report["failure"] or "",
        len(report["results"]),
        "条结果",
        args.output / "replay.html",
    )
    if report["status"] in ("verified", "cancelled", "refuse", "clarify", "unsupported"):
        return
    raise SystemExit(1)


if __name__ == "__main__":
    main()
