"""Pre-register disjoint WebMall cases by upstream ID before any R35 execution."""

from evals.miniwob import held31, panels31, panels32, panels33, panels34

OLD = panels34.NEW
NEW = "retrieve35"
ARMS = (OLD, NEW, "no_ref35", "no_replan35")
ENGINE = panels34.ENGINE
MODEL = panels34.MODEL
CALL_LIMIT = panels34.CALL_LIMIT
ACTION_LIMIT = panels34.ACTION_LIMIT
shop = panels33.shop

# All original compatible/substitute URL tasks still unseen. Keep additional
# requirements tasks in reserve instead of selecting on response count or scores.
CASES: dict[str, list[dict]] = {
    "review": [dict(panels34.CASES["transfer"][i - 1]) for i in (1, 6, 7, 8)],
    "specific": [
        dict(shop(family, i))
        for family, indices in (
            ("Products_Fulfilling_Specific_Requirements", (6, 7, 8, 9)),
            ("Cheapest_Offer_Specific_Requirements", (6, 7, 8)),
        )
        for i in indices
    ],
    "vague": [
        dict(shop(family, i))
        for family, indices in (
            ("Products_Satisfying_Vague_Requirements", (3, 4, 5, 6)),
            ("Cheapest_Offer_Vague_Requirements", (3, 4, 5)),
        )
        for i in indices
    ],
    "relation": [
        dict(shop(family, i))
        for family, indices in (
            ("Find_Compatible_Products", (3, 4, 5)),
            ("Find_Substitutes", (4, 5, 6)),
        )
        for i in indices
    ],
}


def registry():
    previous = {c["task"] for *_, c in panels34.registry()}
    for rows in [panels31.cases("mall31"), held31.NEW, panels32.cases("external")]:
        previous.update(r["task"] for r in rows)
    for panel in ("review", "fresh", "transfer"):
        previous.update(r["task"] for r in panels33.cases(panel))
    previous.add(shop(panels33.SPECIFIC, 7)["task"])
    unique = set()
    jobs = []
    for panel, cases in CASES.items():
        for i, case in enumerate(cases, 1):
            key = case["task"]
            if key in unique or (key in previous) != (panel == "review"):
                raise ValueError("reused or unexpected holdout")
            unique.add(key)
            jobs.extend((panel, arm, i, case.copy()) for arm in ARMS)
    if len(unique) != 24 or len(jobs) != 96:
        raise ValueError("unexpected allocation")
    return jobs
