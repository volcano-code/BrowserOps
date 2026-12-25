"""R34 allocation frozen from upstream identifiers, before evaluating any new goals."""

from evals.miniwob import held31, panels31, panels32, panels33

OLD = "plan33"
NEW = "verify34"
ARMS = (OLD, NEW, "no_gate34", "no_verify34")
ENGINE = "local"
MODEL = panels33.LOCAL
ACTION_LIMIT = panels33.ACTION_LIMIT
CALL_LIMIT = panels33.CALL_LIMIT
shop = panels33.shop

# Regression only: a grouping failure, a successful rewrite, an omission, a false submission.
CASES = {
    "review": [
        panels33.cases("review")[1],
        panels33.cases("review")[2],
        panels33.cases("fresh")[2],
        panels33.cases("transfer")[1],
    ],
    "fresh": [
        shop(family, i)
        for family, indices in (
            (panels33.SPECIFIC, (10, 11, 12)),
            (panels33.CHEAPEST, (9, 10)),
            ("Products_Fulfilling_Specific_Requirements", (2, 3, 4, 5)),
            ("Cheapest_Offer_Specific_Requirements", (3, 4, 5)),
        )
        for i in indices
    ],
    "transfer": [
        shop(family, i)
        for family, indices in (
            ("Products_Satisfying_Vague_Requirements", (1, 2)),
            ("Cheapest_Offer_Vague_Requirements", (1, 2)),
            ("Find_Compatible_Products", (1, 2)),
            ("Find_Substitutes", (2, 3)),
        )
        for i in indices
    ],
}


def validate():
    old = panels31.cases("mall31") + held31.NEW + panels32.cases("external")
    for panel in ("review", "fresh", "transfer"):
        old.extend(panels33.cases(panel))
    previous = {r["task"] for r in old} | {shop(panels33.SPECIFIC, 7)["task"]}
    families = {key.rsplit("_Task", 1)[0] for key in previous}
    ids = [row["task"] for cases in CASES.values() for row in cases]
    if len(ids) != 24 or len(set(ids)) != len(ids):
        raise ValueError("unexpected or duplicate allocation")
    for panel, cases in CASES.items():
        for row in cases:
            task = row["task"]
            if (task in previous) != (panel == "review"):
                raise ValueError("reused holdout")
            if (task.rsplit("_Task", 1)[0] in families) == (panel == "transfer"):
                raise ValueError("wrong family split")


def registry():
    validate()
    for panel, cases in CASES.items():
        for i, case in enumerate(cases, 1):
            for arm in ARMS:
                yield panel, arm, i, case.copy()
