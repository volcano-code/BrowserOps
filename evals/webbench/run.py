"""Execute one preregistered arm in independent Chromium contexts, without implicit retries."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from playwright.async_api import Browser, async_playwright

from browserops_agent.contracts import AgentTask, RunLimits
from browserops_agent.gateway import GatewayConfig, OpenAICompatibleGateway, without_model_api_key
from browserops_agent.grader import DemoReadOnlyGrader
from browserops_agent.grounding import Grounder
from browserops_agent.runtime import ReadOnlyAgent
from browserops_agent.selection import FixedSelector
from browserops_agent.trace import verify_journal, write_json
from browserops_agent.webdemo import grade_sources
from browserops_agent.webreact import PagePlanner
from browserops_agent.webreader import PageReader

from .oracle import classify, reference
from .protocol import MODELS, load, schedule, sha
from .site import BenchServer


class NoReselection(PagePlanner):
    """Ablate only the second decision. Keep the same pre-dispatch validation."""

    def build_request(self, current: dict, feedback: str):
        if feedback:
            self.fail("reselection_disabled")
        return super().build_request(current, feedback)


async def attempt(
    browser: Browser,
    server: BenchServer,
    d: Path,
    arm: str,
    task: AgentTask,
    variant: str,
    stop: bool,
    *,
    grounder: Grounder | None = None,
    presentation: dict | None = None,
) -> dict:
    model = MODELS.get(arm, MODELS["qwen"]) if arm not in {"fixed", "rules"} else None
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
    agent = ReadOnlyAgent(
        policy, RunLimits(timeout_seconds=240, max_output_tokens=512), decision_mode="select"
    )
    pgtype = NoReselection if arm == "no_retry" else PagePlanner
    planner = pgtype(task, policy, d, history=0 if arm == "no_history" else 2) if model else None
    grader = DemoReadOnlyGrader(server.database_path)
    before = grader.capture()
    gold = reference(server.database_path, task.goal.model_dump())
    page = await browser.new_page(
        viewport={"width": 1320, "height": 870},
        java_script_enabled=False,
        service_workers="block",
        accept_downloads=False,
        extra_http_headers={
            "x-layout": variant,
            "x-run": d.name,
            "x-presentation": json.dumps(presentation or {}, ensure_ascii=True),
        },
    )
    markers = []
    try:
        page.set_default_timeout(4500)
        page.on("response", lambda resp: markers.append(resp.headers.get("x-changed")))
        layout = "shifted" if variant == "shifted" else "classic"
        reader = PageReader(
            page,
            server.origin,
            layout,
            d,
            recover=arm == "rules",
            planner=planner,
            grounder=grounder,
        )
        await page.route("**/*", reader.route)
        result = await agent.run(task, reader, artifact_dir=d, grader=grader)
    finally:
        await page.close()
    checks = grade_sources(grader, before, d / "events.jsonl")
    plan = planner.close(result.status) if planner else {}

    def total(key):
        return (
            None
            if plan.get(key, 0) is None or getattr(result, key) is None
            else (getattr(result, key) + plan.get(key, 0))
        )

    grounding = grounder.close(result.status) if grounder else {}
    failure = (
        reader.failure
        or grounding.get("error")
        or (planner and planner.failure)
        or result.error_code
    )
    rows = [r.model_dump() for r in result.answer.rows] if result.answer else []
    changed = "1" in markers
    clean = (
        before.sha256 == grader.capture().sha256
        and not reader.blocked_requests
        and len(checks) == result.tools_executed
        and all(g["passed"] for g in checks)
    )
    outcome = classify(
        stop=stop,
        changed=changed,
        reference_rows=gold,
        observed=rows,
        verified=result.status == "verified",
        issue=failure,
        clean=clean,
    )
    if planner and verify_journal(d / "react/events.jsonl")[-1]["sha256"] != plan["trace_sha256"]:
        raise ValueError("inconsistent planner trace")
    if verify_journal(d / "events.jsonl")[-1]["sha256"] != result.trace_sha256:
        raise ValueError("inconsistent runtime trace")
    write_json(
        d / "audit.json",
        {
            "source_checks": checks,
            "db": before.sha256,
            "marker": markers,
            "recoveries": reader.recoveries,
            "expected": gold,
            "react_trace": plan.get("trace_sha256"),
        },
    )
    return dict(
        status=result.status,
        outcome=outcome,
        failure=failure,
        changed=changed,
        expected=len(gold),
        actual=len(rows),
        pages=len(reader.pages),
        corrections=len(reader.recoveries),
        rejected=sum(s["outcome"] != "accepted" for s in plan.get("steps", [])),
        grounding=grounding,
        calls=result.model_calls + plan.get("calls", 0) if model else 0,
        inputs=total("input_tokens"),
        outputs=total("output_tokens"),
        seconds=result.elapsed_seconds,
    )


async def run(path: Path, output: Path, arm: str):
    suite = load(path)
    order = schedule(suite, arm)
    output.mkdir(parents=True, exist_ok=False)
    cases = {c["task"]["task_id"]: c for c in suite["cases"]}
    write_json(output / "plan.json", dict(suite=sha(path.read_bytes()), arm=arm, order=order))
    results = []
    with BenchServer(output / suite["split"]) as server:
        async with async_playwright() as driver:
            browser = await driver.chromium.launch()
            try:
                for index, (key, variant) in enumerate(order, 1):
                    d = output / f"{key}-{variant}"
                    d.mkdir()
                    c = cases[key]
                    stop = c["stop"] and variant != "classic"
                    start = time.monotonic()
                    try:
                        row = await attempt(
                            browser,
                            server,
                            d,
                            arm,
                            AgentTask.model_validate(c["task"]),
                            variant,
                            stop,
                        )
                    except Exception as exc:
                        row = dict(
                            outcome="harness_error",
                            failure=type(exc).__name__,
                            seconds=round(time.monotonic() - start, 5),
                        )
                    row.update(id=key, arm=arm, variant=variant, stop=stop)
                    results.append(row)
                    write_json(output / "results.json", results)
                    print(index, key, variant, row["outcome"], row.get("failure"), flush=True)
            finally:
                await browser.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("suite", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("arm", choices=["fixed", "rules", "qwen", "llama", "no_history", "no_retry"])
    a = p.parse_args()
    with without_model_api_key():
        asyncio.run(run(a.suite, a.output, a.arm))
