"""Predeclared paired studies. Only the runner receives case names and seeds."""

STRATEGIES = ("adaptive", "long28", "short28", "no_plan28", "no_memory28", "no_vision28")
ARMS = {
    "diagnostic28": STRATEGIES,
    "fresh28": ("adaptive", "long28", "no_vision28"),
    "journey28": STRATEGIES[:-1],
}


def budget(strategy: str) -> int:
    if strategy not in STRATEGIES:
        raise ValueError("Unknown strategy")
    return 6 if strategy in {"adaptive", "short28"} else 14


def cases(groups: dict[str, list[str]], seeds: tuple[int, ...]) -> list[dict]:
    return [
        {"task": task, "seed": seed, "group": group}
        for seed in seeds
        for group, tasks in groups.items()
        for task in tasks
    ]


PANELS = {
    "diagnostic28": cases(
        {
            "sequence": ["click-checkboxes-large", "odd-or-even", "form-sequence-3"],
            "navigation": ["navigate-tree", "click-menu-2", "phone-book"],
            "perception": ["number-checkboxes", "email-inbox-important", "ascending-numbers"],
        },
        (2711, 2712, 2713),
    ),
    "fresh28": cases(
        {
            "appearance": ["click-color", "click-shape", "click-shades"],
            "reasoning": ["count-shape", "count-sides", "visual-addition", "identify-shape"],
            "navigation": ["click-tab-2-hard", "click-collapsible-2", "choose-date-easy"],
            "sequence": ["email-inbox-star-reply", "social-media-some"],
        },
        (2801, 2802, 2803),
    ),
    "journey28": cases({"synthetic": ["journey-contact", "journey-stock"]}, (2811, 2812, 2813)),
}
