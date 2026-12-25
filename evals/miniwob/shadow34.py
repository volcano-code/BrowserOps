"""Hold observations, model outputs and navigation fixed; only swap the final reducer.

This is post-hoc analysis of existing traces. It never counts as a new live attempt.
"""

from __future__ import annotations

from evals.miniwob import constraints34, planning33, research31


def evaluate(goal, offers, plan, decision, references, visited, searched_all):
    # References stay on the scoring side. Both policies finish before the comparison.
    plain = planning33.reduce_offers(offers, decision)
    verified, _ = constraints34.resolve(research31.brief(goal), offers, plan, decision)

    def result(urls) -> dict:
        unique = set(urls)
        return dict(
            success=bool(
                searched_all
                and references <= visited
                and unique == references
                and len(urls) == len(references)
            ),
            correct=len(unique & references),
            wrong=len(unique - references),
            urls=urls,
        )

    return dict(plain=result(plain), verified=result(verified))


def swap(row, arm, refs):
    if arm not in ("verify34", "no_verify34") or row["trace"][-1]["action"] != "submit":
        return {}
    frames = row["trace"]
    decisions = row["decisions"]
    details = [dict(f["item"], store=str(f["shop"])) for f in frames if f["action"] == "inspect"]
    offers = {f"r{i}": item for i, item in enumerate(details, 1)}
    init = next(e["reply"] for e in decisions if e["stage"] == "plan" and e["reply"])
    plan = {k: init[k] for k in ("mode", "criteria", "group_by", "milestones")}
    decision = decisions[-1]["reply"]
    visited = {f["url"].rstrip("/") for f in frames}
    shops = {f["shop"] for f in frames if f["action"] == "search"}
    data = evaluate(row["goal"], offers, plan, decision, set(refs), visited, shops == {1, 2, 3, 4})
    actual = data["verified" if arm == "verify34" else "plain"]
    if ("###".join(actual["urls"]) or "Done") != row["host"]["submitted"] or actual[
        "success"
    ] != row["host"]["success"]:
        raise ValueError("factual submission could not be reproduced")
    return data


def summarize(rows):
    by_origin = {}
    for arm in ("verify34", "no_verify34"):
        subset = [r["shadow"] for r in rows if r["arm"] == arm and r["shadow"]]
        verified = [r["verified"] for r in subset]
        plain = [r["plain"] for r in subset]
        by_origin[arm] = dict(
            n=len(subset),
            changed=sum(
                set(a["urls"]) != set(b["urls"]) for a, b in zip(plain, verified, strict=True)
            ),
            recovered=sum(
                not a["success"] and b["success"] for a, b in zip(plain, verified, strict=True)
            ),
            lost=sum(
                a["success"] and not b["success"] for a, b in zip(plain, verified, strict=True)
            ),
            plain={k: sum(x[k] for x in plain) for k in ("correct", "wrong", "success")},
            verified={k: sum(x[k] for x in verified) for k in ("correct", "wrong", "success")},
        )
    return by_origin
