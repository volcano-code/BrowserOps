"""Follow-up registration. Reuse the entire first two groups, regardless of score."""

from evals.miniwob import panels28, panels30

ARMS = {
    "repair30": ("precision30",),
    "hold30": ("grounded29", "agent30", "precision30"),
}
REPAIR = [c for c in panels30.NEW if c["group"] in ("geometry", "interaction")]
HOLDOUT = panels28.cases(
    {
        "sort": ["drag-items-grid", "drag-sort-numbers"],
        "select": ["drag-shapes", "highlight-text-2"],
    },
    (3061, 3062),
)


def cases(panel: str) -> list[dict]:
    if panel == "repair30":
        return REPAIR
    if panel != "hold30":
        raise ValueError("unknown follow-up set")
    prior = {c["task"] for c in panels30.NEW}
    prior.update(
        c["task"]
        for study in (panels30.panels26, panels28, panels30.panels29)
        for rows in study.PANELS.values()
        for c in rows
    )
    if prior.intersection(c["task"] for c in HOLDOUT):
        raise ValueError("repeated template")
    return HOLDOUT
