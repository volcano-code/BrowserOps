"""Frozen before model runs. Do not import task metadata into the controller."""

from evals.miniwob import run

STRATEGIES = (
    "legacy",
    "full",
    "no_plan",
    "no_verify",
    "no_loop",
    "no_replan",
    "no_queue",
    "adaptive",
)
TRANSFER_GROUPS = {
    "target": ["focus-text", "click-widget", "click-dialog"],
    "input": ["copy-paste-2", "multi-layouts", "text-transform"],
    "reason": ["simple-algebra", "odd-or-even", "number-checkboxes"],
    "sequence": ["click-collapsible", "navigate-tree", "email-inbox-noscroll"],
}
PANELS = {
    "smoke": run.SMOKE,
    "regression": run.PANEL,
    "ablation": run.PANEL[:40],
    "transfer": [
        {"task": task, "seed": seed, "group": group}
        for seed in (2601, 2602, 2603)
        for group, tasks in TRANSFER_GROUPS.items()
        for task in tasks
    ],
}

# R27: reuse every R26 transfer case as known data, alongside two seeds of
# every R25 template. No cases selected by outcome.
PANELS["regression27"] = PANELS["ablation"] + PANELS["transfer"]
FRESH_GROUPS = {
    "navigation": ["click-tab-2-easy", "click-collapsible-2-nodelay", "click-menu"],
    "input": ["unicode-test", "enter-time", "use-autocomplete-nodelay"],
    "choice": ["click-checkboxes-transfer", "click-checkboxes-soft", "generate-number"],
    "sequence": ["form-sequence-2", "phone-book", "multi-orderings"],
}
PANELS["fresh27"] = [
    {"task": task, "seed": seed, "group": group}
    for seed in (2701, 2702, 2703)
    for group, tasks in FRESH_GROUPS.items()
    for task in tasks
]

# Follow-up only: new seeds for the six diagnostic templates and a separate
# six-template holdout. Never pool the two, or replace the primary R27 panel.
ADAPT_GROUPS = {
    "diagnostic": [
        "focus-text-2",
        "multi-layouts",
        "multi-orderings",
        "click-collapsible-2-nodelay",
        "click-tab-2-easy",
        "read-table-2",
    ],
    "holdout": [
        "click-tab-2-medium",
        "click-menu-2",
        "click-scroll-list",
        "form-sequence-3",
        "click-checkboxes-large",
        "ascending-numbers",
    ],
}
PANELS["adapt27"] = [
    {"task": task, "seed": seed, "group": group}
    for seed in (2711, 2712, 2713)
    for group, tasks in ADAPT_GROUPS.items()
    for task in tasks
]
