"""Additional UI holdout after seeing primary results. Never pool those samples."""

from evals.miniwob import hold30, panels28, panels30, panels31

PRIOR = panels31.cases("workflow31")
FRESH = panels28.cases(
    {
        "navigation": ["click-test-transfer", "email-inbox-delete"],
        "input": ["book-flight", "choose-date"],
    },
    (3191,),
)
ARMS = {"ui_repair": ("progress31",), "ui_new": ("plan31", "progress31")}


def cases(name: str):
    if name == "ui_repair":
        return PRIOR
    old = {case["task"] for case in hold30.HOLDOUT + panels30.NEW + panels31.cases("fresh31")}
    old.update(
        c["task"]
        for study in (panels30.panels26, panels28, panels30.panels29)
        for group in study.PANELS.values()
        for c in group
    )
    if name != "ui_new" or old.intersection(c["task"] for c in FRESH):
        raise ValueError("unknown or overlapping cohort")
    return FRESH
