"""Reusable read-only shopping runtime. It never accepts labels or grader feedback."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from browserops_agent import execution
from browserops_agent import product_evidence as evidence

Emit = Callable[[dict], None]


class DecisionLog:
    """Stream only structured decisions and usage. Exclude prompts and model internals."""

    def __init__(self, model: Any, emit: Emit):
        self.model = model
        self.emit = emit

    def __call__(self, request, stage, at, feedback):
        result = self.model(request, stage, at, feedback)
        turns = self.model.decisions
        public = {}
        if stage == "plan":
            public = {
                k: result[k] for k in ("category", "query", "relation", "criteria") if k in result
            }
        elif stage == "revise":
            public = {k: result[k] for k in ("gap", "move", "rewrite") if k in result}
        elif stage == "inspect":
            public = {"selected": len(result.get("open", []))}
        elif stage == "challenge":
            public = {
                "accepted": sum(v == "eligible" for v in result.values()),
                "checked": len(result),
            }
        self.emit(
            dict(
                kind="model",
                stage=stage,
                at=at,
                decision=public,
                calls=len(turns),
                tokens=sum(t["input_tokens"] + t["output_tokens"] for t in turns),
            )
        )
        return result


def observation(action, frame, step):
    event: dict = dict(kind="browser", stage=action, at=step)
    if action in ("search", "next_page"):
        event.update(shop=frame["shop"], query=frame["query"], count=len(frame["items"]))
    if action in ("reference", "inspect"):
        item = frame["item"]
        event.update(title=item["title"][:190], price=item["price"])
    return event


def verify_delivery(row):
    """Reconcile independent form readback with distinct offers actually opened."""
    frames = row["trace"]
    host = row["host"]
    if (
        not host["done"]
        or host["shops"] != 4
        or len(frames) > 61
        or {str(f["shop"]) for f in frames if f["action"] == "search"} != {"1", "2", "3", "4"}
        or [f["action"] for f in frames[-3:]] != ["open_answer", "fill_answer", "submit"]
        or frames[-2]["text"] != host["submitted"]
    ):
        raise ValueError("incomplete local receipt")
    opened = {f["item"]["url"]: f["item"] for f in frames if f["action"] == "inspect"}
    sent = [] if host["submitted"] == "Done" else host["submitted"].split("###")
    if len(sent) != len(set(sent)) or not set(sent) <= opened.keys():
        raise ValueError("unobserved or duplicate submission")
    return [dict(title=opened[k]["title"][:250], price=opened[k]["price"], url=k) for k in sent]


def routing_summary(row):
    """Only expose observed titles, outcomes and evidence from the current run."""
    log = row["verification"]
    items = [f["item"] for f in row["trace"] if f["action"] == "inspect"]
    decisions = log["decisions_by_offer"]
    if set(decisions) != {f"r{i}" for i in range(1, len(items) + 1)}:
        raise ValueError("incomplete routing evidence")
    details = []
    for i, item in enumerate(items, 1):
        key = f"r{i}"
        check = log["checks"][key]
        details.append(
            dict(
                title=item["title"][:250],
                price=item["price"],
                outcome=decisions[key],
                reasons=check["conflicts"] + check["required_missing"],
                review=log.get("challenge", {}).get(key),
                groups=[code for code, keys in log.get("price_groups", {}).items() if key in keys],
            )
        )
        if log.get("controller") in ("entity42", "task43"):
            details[-1].update(probability=check["probability"], action=check["action"])
    policy = log.get("task_policy")
    extra = {}
    if policy:
        original, selected = set(policy["original"]), set(policy["selected"])
        if not (original | selected) <= set(range(len(items))):
            raise ValueError("invalid decision index")
        for j, detail in enumerate(details):
            if (j in selected) != (detail["outcome"] == "accepted"):
                raise ValueError("inconsistent final decision")
            if j in selected - original:
                detail["reasons"].append("任务策略补回")
            if j in original - selected:
                detail["reasons"].append("任务策略排除")
        extra["task_policy"] = dict(
            preference=policy["preference"],
            rule=policy["rule"],
            added=len(selected - original),
            removed=len(original - selected),
        )
    return dict(
        **extra,
        auto_rejected=sum(
            i.get("action") == "reject" for i in log.get("pool", []) if isinstance(i, dict)
        ),
        route=log["route"],
        relation=log.get("relation", ""),
        normalization=log.get("normalization", "unchanged"),
        reason=log["route_reason"],
        guard=log["guard"],
        reviewed=len(log.get("challenge", {})),
        details=details,
        unresolved=log.get("unresolved_groups", []),
    )


def execute(
    *,
    session: AbstractContextManager,
    policy: Callable,
    arm: str,
    model: Any,
    browser_factory: Callable,
    capture: Callable,
    emit: Emit,
    journal=None,
    signature=None,
    replay=None,
):
    row: dict[str, Any] = execution.episode(
        session=session,
        policy=policy,
        arm=arm,
        model=model,
        browser_factory=browser_factory,
        capture=capture,
        wrap=lambda client: DecisionLog(client, emit),
        journal=journal,
        signature=signature,
        replay=replay,
    )
    log = row["verification"]
    offers = verify_delivery(row)
    events = row["decisions"]
    requirements = log.get("requirements", {})
    if not requirements and log.get("plan"):
        refs = [f["item"]["title"] for f in row["trace"] if f["action"] == "reference"]
        requirements = evidence.parse(row["goal"], log.get("relation", "direct"), refs).record()
    receipt = dict(
        status="ungraded" if offers else "abstained",
        arm=arm,
        model=model.model,
        shops=4,
        actions=len(row["trace"]) - 1,
        calls=len(events),
        input_tokens=sum(t["input_tokens"] for t in events),
        output_tokens=sum(t["output_tokens"] for t in events),
        candidates=len(log.get("pool", [])),
        observed=log.get("observed", len(log.get("pool", []))),
        opened=len(log.get("checks", {})),
        offers=offers,
        requirements=requirements,
        replans=[
            dict(term=v["term"], move=v["move"], executed=v["executed"], reasons=v["reasons"])
            for v in log.get("forecasts", [])
        ],
    )
    if "route" in log and "decisions_by_offer" in log:
        receipt["routing"] = routing_summary(row)
    return row, receipt
