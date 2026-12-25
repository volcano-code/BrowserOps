"""Rebuild observation-derived memory and subgoals from R28 journals offline.

This checker never sends a prompt. It compares the recorded state with the
information available immediately before each decision. On the two synthetic
workflows it separately scores field values visible before leaving a form.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import journey28, panels28, planner26, planner27, planner28, replay, report


def verify_state(row: dict, strategy: str) -> dict:
    """Recompute every transition using the previous observation, never a future screen."""
    commands = replay.checked_steps(row, strategy)
    memory = planner28.Memory(enabled=strategy != "no_memory28")
    steps = row["steps"]
    changes = bindings = 0
    facts = None
    for i, step in enumerate(steps):
        page = step["page"]
        live = planner27.snapshot(page)
        if i and commands[i - 1]:
            prev = steps[i - 1]
            page_before = prev["page"]
            if planner28.layout_changed(planner27.snapshot(page_before), live, page_before, page):
                changes += 1
                if not step["model_call"]:
                    raise ValueError("queued action crossed a layout change")
                if not prev["action_error"]:
                    plan = planner26.Plan.model_validate_json(prev["reply"])
                    memory.depart(row["goal"], page_before, plan.plan[prev["plan_index"]], page)
                facts = None
        if facts is None:
            facts = planner27.infer(row["goal"], page)
            old = set(facts.values)
            memory.bind(row["goal"], live, facts)
            bindings += len(set(facts.values) - old)
        planner28.requirements(row["goal"], live, facts)
        stage = planner28.schedule(row["goal"], page, facts, memory, strategy != "no_plan28")
        if step["memory"] != memory.read() or step["memory_size"] != len(memory.read()):
            raise ValueError("memory mismatch")
        if step["phase"] != stage.phase or step["milestones"] != list(stage.milestones):
            raise ValueError("unexpected subgoal")
        if step["model_call"]:
            history = planner27.History(reason=step.get("replan", "initial"))
            completed = steps[i - 1].get("completed_id") if i else None
            # The visual hint may change a decision, never its permitted action domain.
            _, scope, limit = planner28.prepare(
                row["goal"],
                page,
                facts,
                history,
                memory,
                stage,
                panels28.budget(strategy) - i,
                completed,
                None,
            )
            if scope != step["scope"]:
                raise ValueError("tool domain is not supported by the current observation")
            if "plan_index" in step:
                plan = planner26.Plan.model_validate_json(step["reply"]).plan
                if len(plan) > limit or any(a.target not in scope.get(a.action, []) for a in plan):
                    raise ValueError("proposal outside allowed scope")
        if commands[i]:
            action = planner26.Plan.model_validate_json(step["reply"]).plan[step["plan_index"]]
            if planner27.conflict(action, facts, live) or planner27.redundant(action, page):
                raise ValueError("dispatch contradicts visible state")
    return {
        "verified_steps": len(steps),
        "layout_changes": changes,
        "memory_field_bindings": bindings,
    }


def field_score(row: dict) -> dict:
    """Use visible readback on the outgoing form, not predicted or intermediate fills."""
    reference, _ = journey28.workflow(row["task"], row["seed"])
    submitted = {}
    for s in row["steps"]:
        if not s.get("command") or s["action_error"]:
            continue
        controls = planner27.snapshot(s["page"])
        action = planner26.Plan.model_validate_json(s["reply"]).plan[s["plan_index"]]
        if action.action == "click" and planner27.role(controls[action.target]) == "button":
            for v in controls.values():
                if planner27.role(v) == "textbox":
                    submitted[planner27.label(v)] = planner26.value(v)
    return {
        "expected_fields": len(reference),
        "fields_on_departed_forms": len(submitted),
        "correct_departed_fields": sum(submitted.get(k) == v for k, v in reference.items()),
    }


def check(directory: Path) -> dict:
    plan, _, digest = report.read(directory)
    events = trace.verify_journal(directory / "events.jsonl")
    header = events[0]["payload"]
    if not isinstance(header, dict) or digest != events[-1]["sha256"]:
        raise ValueError("changed journal")
    strategy = replay.journal_strategy(header)
    if header["panel"] not in panels28.PANELS:
        raise ValueError("expected a Round 28 panel")
    totals: dict[str, int] = {}
    for event in events[1:-1]:
        row = event["payload"]
        if not isinstance(row, dict):
            raise ValueError("invalid payload")
        counts = verify_state(row, strategy) if strategy != "adaptive" else {}
        if header["panel"] == "journey28":
            replay.checked_steps(row, strategy)
            counts.update(field_score(row))
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v
    return {"journal_sha256": digest, "episodes": len(plan.cases), **totals}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    results = {
        panel: {a: check(args.root / panel / a) for a in arms}
        for panel, arms in panels28.ARMS.items()
    }
    trace.write_json(args.output, results)
    print(
        "Verified decisions:",
        sum(d.get("verified_steps", 0) for panel in results.values() for d in panel.values()),
    )


if __name__ == "__main__":
    main()
