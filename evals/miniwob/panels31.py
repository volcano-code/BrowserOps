"""Fixed evaluation cohorts. Never pass task identifiers to the controller."""

from evals.miniwob import hold30, panels28, panels30, variant30

CONTROL = "precision30"
CANDIDATE = "plan31"
ARMS = (CONTROL, CANDIDATE, "react31")
CASES = {
    "workflow31": [dict(c) for c in panels30.NEW if c["group"] == "workflow"],
    "fresh31": panels28.cases(
        {
            "navigation": ["click-tab-2", "click-pie-nodelay", "use-autocomplete"],
            "messaging": ["email-inbox", "email-inbox-forward-nl", "social-media"],
            "state": ["guess-number", "text-editor", "daily-calendar", "choose-date-nodelay"],
        },
        (3101, 3102),
    ),
    "transfer31": [dict(c) for c in variant30.CASES],
    "mall31": [
        {"task": f"Webmall_Find_{group}_Task{index}", "seed": 0, "group": group}
        for group, indices in (("Specific_Product", (1, 4, 5)), ("Cheapest_Offer", (1, 3, 4)))
        for index in indices
    ],
}
STRATEGIES: dict[str, tuple[str, ...]] = {name: ARMS for name in CASES}
STRATEGIES["transfer31"] = (*ARMS, "no_memory31")
STRATEGIES["mall31"] = (*ARMS, "no_memory31")


def limit(panel: str) -> int:
    if panel not in CASES:
        raise ValueError("unknown panel")
    return 26 if panel == "mall31" else 14


def cases(panel: str) -> list[dict]:
    prior = {c["task"] for c in panels30.NEW + hold30.HOLDOUT}
    prior.update(
        c["task"]
        for study in (panels30.panels26, panels28, panels30.panels29)
        for block in study.PANELS.values()
        for c in block
    )
    if prior.intersection(c["task"] for c in CASES["fresh31"]):
        raise ValueError("overlap with earlier public evaluations")
    return [dict(c) for c in CASES[panel]]
