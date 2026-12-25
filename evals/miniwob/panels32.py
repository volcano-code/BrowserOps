"""Preregistered R32 cases. Only the runner receives task IDs and seeds."""

from evals.miniwob import (
    held31,
    hold30,
    panels26,
    panels28,
    panels29,
    panels30,
    panels31,
    screen31,
)

OLD = "plan31"
MAIN = "hybrid32"
LARGE = "qwen3:14b"
SMALL = "qwen3:8b-q4_K_M"
LIMIT = 14
CASES = {
    "regression": [
        c for c in panels31.cases("fresh31") if c["group"] != "state" and c["seed"] == 3101
    ]
    + [c for c in panels31.cases("workflow31") if c["seed"] == 3001],
    "unseen": panels28.cases(
        {
            "interaction": ["click-test", "resize-textarea"],
            "messages": ["email-inbox-nl-turk", "email-inbox-forward-nl-turk"],
            "state": ["stock-market", "click-pie"],
        },
        (3201, 3202),
    ),
    "transfer": panels31.cases("transfer31"),
    "combination": [
        dict(group="synthetic", task=name, seed=seed)
        for name in ("new-concert", "new-print")
        for seed in (3203, 3204)
    ],
}
PRIMARY = (OLD, MAIN, "no_plan32")
ARMS = {k: PRIMARY if k in {"unseen", "regression"} else (*PRIMARY, "no_binding32") for k in CASES}
BRIDGE = {"unseen": (OLD, MAIN), "transfer": (OLD, MAIN)}
NATIVE = {
    "review": [panels31.cases("mall31")[i] for i in (0, 5)],
    "external": [
        dict(task=f"Webmall_Find_{kind}_Task{i}", seed=0, group=kind)
        for kind in ("Specific_Product", "Cheapest_Offer")
        for i in (2, 6)
    ],
}
SHOPS = ("research31", "hybrid32", "no_retry32")


def cases(panel: str):
    seen = {
        r["task"]
        for study in [panels26.PANELS, panels28.PANELS, panels29.PANELS, panels31.CASES]
        for rows in study.values()
        for r in rows
    }
    seen.update(c["task"] for c in hold30.HOLDOUT + panels30.NEW + screen31.FRESH + held31.NEW)
    if seen.intersection(c["task"] for c in CASES["unseen"] + NATIVE["external"]):
        raise ValueError("previously used tasks")
    return [dict(c) for c in {**CASES, **NATIVE}[panel]]
