"""Fixed WebMall allocation. Never pool fresh upstream IDs with derived relation probes."""

from evals.miniwob import held31, panels31, panels32, panels33, panels34, panels35

ENGINE = "local14"
MODEL = panels32.LARGE
ACTION_LIMIT = panels35.ACTION_LIMIT
CALL_LIMIT = panels35.CALL_LIMIT
OLD = panels35.NEW
NEW = "focus36"
ARMS = (OLD, NEW, "coupled36", "simple36", "no_gate36")
CASES: dict[str, list[dict]] = {
    "review": [dict(c) for c in panels35.CASES["relation"]],
    "specific": [
        dict(panels35.shop(family, i))
        for family, ids in (
            ("Products_Fulfilling_Specific_Requirements", (10, 11)),
            ("Cheapest_Offer_Specific_Requirements", (9, 10)),
        )
        for i in ids
    ],
    "vague": [
        dict(panels35.shop(family, i))
        for family, ids in (
            ("Products_Satisfying_Vague_Requirements", (7, 8)),
            ("Cheapest_Offer_Vague_Requirements", (6,)),
        )
        for i in ids
    ],
    "extension": [
        dict(
            task=f"Extension36_Task{i}", seed=0, group="compatibility" if i <= 3 else "substitution"
        )
        for i in range(1, 7)
    ],
}


def previous():
    used = {c["task"] for *_, c in (*panels34.registry(), *panels35.registry())}
    for rows in [panels31.cases("mall31"), held31.NEW, panels32.cases("external")]:
        used.update(r["task"] for r in rows)
    for panel in ("review", "fresh", "transfer"):
        used.update(r["task"] for r in panels33.cases(panel))
    used.add(panels35.shop(panels33.SPECIFIC, 7)["task"])
    return used


def registry():
    used = previous()
    allocated = set()
    jobs = []
    for panel, rows in CASES.items():
        for i, c in enumerate(rows, 1):
            task = c["task"]
            if task in allocated or (task in used) != (panel == "review"):
                raise ValueError("invalid holdout assignment")
            allocated.add(task)
            jobs.extend((panel, arm, i, c.copy()) for arm in ARMS)
    if len(allocated) != 19 or len(jobs) != 95:
        raise ValueError("incomplete allocation")
    return jobs


def check_upstream(ids):
    selected = {row["task"] for k in ("specific", "vague") for row in CASES[k]}
    if set(ids) - previous() != selected:
        raise ValueError("unexpected upstream task pool")


def allocation(bridge=False):
    """8B bridge and primary 14B comparison share only the upstream unseen pair."""
    if not bridge:
        return registry()
    return [
        (panel, arm, i, c)
        for panel, arm, i, c in registry()
        if panel in ("specific", "vague") and arm in (OLD, NEW)
    ]


def engine(bridge=False):
    return panels35.ENGINE if bridge else ENGINE
