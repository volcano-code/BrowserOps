"""Run the opt-in local webpage benchmark, independent of the authenticated worker."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

from playwright.async_api import async_playwright

from .contracts import (
    AgentTask,
    CustomerFollowupCandidatesGoal,
    CustomerLookupGoal,
    CustomerSegmentGoal,
    CustomerSupportOverviewGoal,
    RunLimits,
    TicketLookupGoal,
)
from .demo import DemoSandbox
from .evaluation_data import EVALUATION_DATASET_IDS
from .gateway import GatewayConfig, OpenAICompatibleGateway, without_model_api_key
from .grader import DatabaseSnapshot, DemoReadOnlyGrader
from .grounding import Grounder, TextResolver
from .runtime import ReadOnlyAgent
from .selection import FixedSelector
from .trace import canonical_json, verify_journal, write_json
from .webreact import PagePlanner
from .webreader import LAYOUTS, PageReader
from .websql import reference

TASKS = {
    "followup": (
        "至少 14 天未联系且仍有高优先级未结工单的客户",
        CustomerFollowupCandidatesGoal(high_priority_only=True),
    ),
    "customers": (
        "至少 14 天未联系的高优先级客户",
        CustomerSegmentGoal(priority="high", inactive_days=14),
    ),
    "tickets": ("CUST-0005 的未结工单", TicketLookupGoal(customer_id="CUST-0005")),
    "empty": ("查询 CUST-9999", CustomerLookupGoal(customer_id="CUST-9999")),
    "overview": (
        "CUST-0005 的客户和工单概览",
        CustomerSupportOverviewGoal(customer_id="CUST-0005"),
    ),
    "lookup": ("查询 CUST-0016", CustomerLookupGoal(customer_id="CUST-0016")),
}


class WebSandbox(DemoSandbox):
    _application = "browserops_demo.webdesk:app"


def grade_sources(grader: DemoReadOnlyGrader, before: DatabaseSnapshot, path: Path) -> list[dict]:
    """Check even the observed rows that were later filtered out of the final join."""
    checks = []
    for event in verify_journal(path):
        if event["event"] != "observation":
            continue
        payload = event["payload"]
        if not isinstance(payload, dict):
            raise ValueError("invalid observation")
        action = dict(payload["action"])
        tool = action.pop("name")
        schema = {
            "crm.find_customers": CustomerSegmentGoal,
            "crm.get_customer": CustomerLookupGoal,
            "support.find_tickets": TicketLookupGoal,
        }[tool]
        observed = payload["result"]
        grade = grader.grade(
            schema.model_validate(action),
            observed["rows"],
            before=before,
            answer_as_of=observed["as_of"],
        )
        checks.append({"tool": tool, **grade.to_dict()})
    return checks


async def run_demo(
    directory: Path,
    *,
    task: str = "followup",
    layout: str = "classic",
    recover: bool = False,
    dataset: str = "crm-support-v2",
    model: str | None = None,
    react: bool = False,
    history: int = 2,
    hybrid: bool = False,
) -> dict:
    if hybrid and (not model or react):
        raise ValueError("Hybrid requires a local model and uses rule recovery")
    if react and (not model or recover):
        raise ValueError("ReAct requires --ollama and uses its own recovery decisions")
    instruction, goal = TASKS[task]
    request = AgentTask(task_id=task, instruction=instruction, goal=goal)
    return await execute_task(
        directory,
        request,
        layout=layout,
        recover=recover,
        dataset=dataset,
        model=model,
        react=react,
        history=history,
        hybrid=hybrid,
    )


async def execute_task(
    directory: Path,
    request: AgentTask,
    *,
    layout: str,
    model: str | None,
    recover: bool = False,
    dataset: str = "crm-support-v2",
    react: bool = False,
    history: int = 2,
    hybrid: bool = False,
    fixture: DemoSandbox | None = None,
    headers: dict[str, str] | None = None,
) -> dict:
    """Execute the supplied immutable contract, with no lookup by task ID."""
    task, instruction, goal = request.task_id, request.instruction, request.goal
    markers: list[str] = []
    policy = (
        OpenAICompatibleGateway(
            GatewayConfig(
                base_url="http://127.0.0.1:11434",
                protocol="ollama",
                model=model,
                max_output_tokens=512,
                timeout_seconds=90,
                response_format="json_schema",
            )
        )
        if model
        else FixedSelector()
    )
    runner = ReadOnlyAgent(
        FixedSelector() if hybrid else policy,
        RunLimits(timeout_seconds=240, max_output_tokens=512),
        decision_mode="select",
    )
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("use an empty output directory")
    planner = PagePlanner(request, policy, directory, history=history) if react else None
    grounder = Grounder(TextResolver(policy), directory, capture=True) if hybrid else None
    context = (
        nullcontext(fixture) if fixture else WebSandbox(directory / "fixture", dataset_id=dataset)
    )
    with context as demo:
        grader = DemoReadOnlyGrader(demo.database_path)
        before = grader.capture()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(
                    viewport={"width": 1320, "height": 870},
                    java_script_enabled=False,
                    service_workers="block",
                    accept_downloads=False,
                    extra_http_headers=headers,
                )
                page.on("response", lambda res: markers.append(res.headers.get("x-changed", "0")))
                page.set_default_timeout(4500)
                reader = PageReader(
                    page,
                    demo.origin,
                    layout,
                    directory,
                    recover=recover or hybrid,
                    planner=planner,
                    grounder=grounder,
                )
                await page.route("**/*", reader.route)
                result = await runner.run(request, reader, artifact_dir=directory, grader=grader)
            finally:
                await browser.close()

        checks = grade_sources(grader, before, directory / "events.jsonl")
        expected = reference(demo.database_path, goal.model_dump())
        unchanged = before.sha256 == grader.capture().sha256
    status = result.status
    if status == "verified" and (
        len(checks) != result.tools_executed
        or not all(c["passed"] for c in checks)
        or reader.blocked_requests
    ):
        status = "source_verification_failed"
    rows = (
        [r.model_dump() for r in result.answer.rows]
        if (status == "verified" and result.answer)
        else []
    )
    sql = dict(
        expected=len(expected),
        actual=len(rows),
        unchanged=unchanged,
        snapshot=before.sha256,
        passed=status == "verified"
        and unchanged
        and Counter(map(canonical_json, rows)) == Counter(map(canonical_json, expected)),
    )
    if status == "verified" and not sql["passed"]:
        rows = []
        status = "sql_verification_failed"
    links = {}
    if isinstance(goal, CustomerFollowupCandidatesGoal):
        for row in rows:
            links[row["id"]] = [
                record["id"]
                for record in reader.records.values()
                if record.get("customer_id") == row["id"]
                and record["status"] == "open"
                and (not goal.high_priority_only or record["priority"] == "high")
            ]
    planning = planner.close(status) if planner else None
    grounding = grounder.close(status) if grounder else {}

    def total(usage: int | None, key: str) -> int | None:
        if usage is None or (planning and planning[key] is None):
            return None
        return usage + (planning[key] if planning else 0) + grounding.get(key, 0)

    report = {
        "task": task,
        "goal": goal.model_dump(),
        "sql": sql,
        "changed": "1" in markers,
        "runtime_sha256": result.trace_sha256,
        "instruction": instruction,
        "layout": layout,
        "dataset": dataset,
        "status": status,
        "source_checks": checks,
        "recovery_enabled": recover or react or hybrid,
        "grounding": grounding,
        "mode": "hybrid" if hybrid else "react" if react else "rules" if recover else "fixed",
        "recoveries": reader.recoveries,
        "failure": reader.failure
        or grounding.get("error")
        or (planner and planner.failure)
        or result.error_code,
        "planning": planning,
        "results": rows,
        "links": links,
        "pages": len(reader.pages),
        "source": {key: p["image"] for p in reader.pages for key in p["ids"]},
        "selector": model or "fixed",
        "inference_calls": grounding["calls"]
        if hybrid
        else result.model_calls + (len(planner.steps) if planner else 0)
        if model
        else 0,
        "input_tokens": total(result.input_tokens, "input_tokens"),
        "output_tokens": total(result.output_tokens, "output_tokens"),
        "elapsed_seconds": result.elapsed_seconds,
    }
    if report["status"] != "verified" and not report["failure"]:
        report["failure"] = status
    write_json(directory / "report.json", report)
    return report


def export_replay(directory: Path, report: dict) -> None:
    """Embed only the synthetic run and recorded page images, never the fixture database."""
    pages = json.loads((directory / "browser-evidence.json").read_text(encoding="utf8"))
    images = {}
    for item in pages + report["recoveries"]:
        name = item["image"]
        if Path(name).name != name or not name.endswith(".png"):
            raise ValueError("invalid screenshot")
        images[name] = base64.b64encode((directory / name).read_bytes()).decode("ascii")
    unread = []
    if report.get("status") != "verified":
        # An unreadable first page can be captured before the schema check stops the run.
        for view in ("customers", "tickets"):
            for path in sorted(directory.glob(f"{view}-[0-9][0-9].png")):
                if path.name in images or path.is_symlink() or not path.is_file():
                    continue
                images[path.name] = base64.b64encode(path.read_bytes()).decode("ascii")
                unread.append(
                    dict(view=view, page=int(path.stem[-2:]), image=path.name, unread=True)
                )
    resolutions = []
    if report.get("grounding"):
        events = verify_journal(directory / "grounding" / "events.jsonl")
        if events[-1]["sha256"] != report["grounding"]["trace_sha256"]:
            raise ValueError("inconsistent grounding evidence")
        for event in events:
            payload = event["payload"]
            if isinstance(payload, dict) and event["event"] == "request":
                resolutions.append(
                    {
                        "target": payload["target"],
                        "view": payload["view"],
                        "candidates": {o["key"]: o["text"] for o in payload["options"]},
                    }
                )
            if isinstance(payload, dict) and event["event"] == "choice":
                resolutions[-1]["choice"] = payload["choice"]
    output = render_replay(report, pages, images, resolutions, unread)
    (directory / "replay.html").write_text(output, encoding="utf8")


def render_replay(
    report: dict, pages: list, images: dict, resolutions: list, unread: list
) -> str:
    """Only embed inert JSON in the trusted, packaged template."""
    data = json.dumps(
        {"run": report, "pages": pages, "images": images, "matches": resolutions, "unread": unread},
        ensure_ascii=False,
    )
    template = Path(__file__).with_name("webreplay.html").read_text(encoding="utf8")
    return template.replace("__RUN__", data.replace("<", r"\u003c"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--recover", action="store_true", help="Use the rule-based recovery and page size policy"
    )
    parser.add_argument("--layout", choices=LAYOUTS, default="classic")
    parser.add_argument("--task", choices=TASKS, default="followup")
    parser.add_argument("--dataset", choices=EVALUATION_DATASET_IDS, default="crm-support-v2")
    parser.add_argument("--ollama", help="Installed local model for scoped tool selection")
    parser.add_argument("--react", action="store_true", help="Ask Ollama at each page decision")
    parser.add_argument("--history", type=int, default=2, help="Recent page decisions, 0-40")
    parser.add_argument(
        "--hybrid",
        action="store_true",
        help="Use rules first and ask a local model about unmatched controls",
    )
    args = parser.parse_args()
    if args.hybrid and (not args.ollama or args.react):
        parser.error("--hybrid requires --ollama and is incompatible with --react")
    if args.react and (not args.ollama or args.recover):
        parser.error("--react requires --ollama and is incompatible with --recover")
    with without_model_api_key():
        report = asyncio.run(
            run_demo(
                args.output,
                layout=args.layout,
                task=args.task,
                dataset=args.dataset,
                model=args.ollama,
                recover=args.recover,
                react=args.react,
                hybrid=args.hybrid,
                history=args.history,
            )
        )
    export_replay(args.output, report)
    print(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in {"results", "source", "source_checks", "planning"}
            },
            ensure_ascii=False,
        )
    )
    if report["status"] != "verified":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
