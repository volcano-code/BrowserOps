"""Real HTML reads through the secure worker's existing broker and isolated browser."""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from typing import Any

from browserops_browser import ControlledBrowserSession
from browserops_browser.policy import QueryParameter, ReadEndpoint, ReadOnlyBrowserPolicy

from .contracts import AgentTask, RunLimits
from .gateway import ModelGateway, OpenAICompatibleGateway
from .grader import DemoReadOnlyGrader
from .grounding import Grounder, TextResolver
from .runtime import ReadOnlyAgent
from .selection import FixedSelector
from .trace import canonical_json, verify_journal, write_json
from .webdemo import grade_sources
from .webreader import PageReader
from .websql import reference


def page_policy(provider: str) -> ReadOnlyBrowserPolicy:
    layout = "semantic" if provider == "compatible" else "classic"
    base = f"/desk/{layout}/"
    shared = (
        QueryParameter("customer", frozenset({""}), pattern="CUST-[0-9]{4}"),
        QueryParameter("page", integer_range=(1, 50)),
    )
    return ReadOnlyBrowserPolicy(
        endpoints=(
            ReadEndpoint(r"/static/webdesk\.css"),
            ReadEndpoint(
                base + "customers",
                (
                    *shared,
                    QueryParameter("days", frozenset({""}), integer_range=(0, 365)),
                    QueryParameter("priority", frozenset({"", "high", "medium", "low"})),
                ),
            ),
            ReadEndpoint(
                base + "tickets",
                (
                    *shared,
                    QueryParameter("status", frozenset({"", "open", "closed"})),
                    QueryParameter("detail", frozenset({"1"})),
                    QueryParameter("reload_page", frozenset({"0"})),
                ),
            ),
        )
    )


async def run_pages(
    task: AgentTask,
    gateway: ModelGateway,
    limits: RunLimits,
    session: ControlledBrowserSession,
    origin: str,
    directory: Path,
    db: Path,
) -> dict[str, Any]:
    if not session.page or not session.isolation_report["enforced"]:
        raise RuntimeError("isolated workbench browser required")
    grader = DemoReadOnlyGrader(db)
    before = grader.capture()
    model = isinstance(gateway, OpenAICompatibleGateway)
    resolver = Grounder(TextResolver(gateway), directory) if model else None
    layout = "semantic" if model else "classic"
    # Never install the standalone demo's page.route. Context routing stays with the broker.
    reader = PageReader(
        session.page, origin, layout, directory, recover=True, grounder=resolver, controlled=session
    )
    result = await ReadOnlyAgent(FixedSelector(), limits, decision_mode="select").run(
        task, reader, artifact_dir=directory, grader=grader
    )
    summary = resolver.close(result.status) if resolver else {}
    record = result.to_dict()
    if result.status != "verified":
        return record
    checks = grade_sources(grader, before, directory / "events.jsonl")
    expected = reference(db, task.goal.model_dump())
    rows = record["answer"]["rows"]
    if (
        session.blocked_requests
        or len(checks) != result.tools_executed
        or not all(c["passed"] for c in checks)
        or grader.capture().sha256 != before.sha256
        or Counter(map(canonical_json, rows)) != Counter(map(canonical_json, expected))
    ):
        raise RuntimeError("page verification failed")
    # Bind the full page index, images and model selections to the durable result.
    if resolver:
        events = verify_journal(directory / "grounding/events.jsonl")
        if events[-1]["sha256"] != summary["trace_sha256"]:
            raise ValueError("grounding trace mismatch")
        write_json(directory / "page-choices.json", events)
    record["web"] = dict(
        layout=layout,
        pages=len(reader.pages),
        verified_rows=len(rows),
        checked_sources=len(checks),
        grounding=summary,
        index_sha256=hashlib.sha256((directory / "browser-evidence.json").read_bytes()).hexdigest(),
        images={
            p["image"]: hashlib.sha256((directory / p["image"]).read_bytes()).hexdigest()
            for p in reader.pages
        },
    )
    write_json(directory / "run.json", record)
    return record
