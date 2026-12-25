"""Paired trials declared before running the new controller. No task ID in a prompt."""

from evals.miniwob.panels28 import cases

STRATEGIES = ("long28", "grounded29", "novision29", "tools29")
ARMS = {
    "visual29": ("long28", "grounded29", "novision29"),
    "fresh29": ("long28", "grounded29"),
    "external29": ("long28", "tools29", "grounded29"),
}
EXTERNAL = (
    "todo-active",
    "todo-completed",
    "todo-all",
    "todo-clear",
    "todo-edit",
    "todo-cancel",
    "todo-bulk",
    "todo-recheck",
)
PANELS = {
    "visual29": cases(
        {
            "visual": [
                "click-color",
                "click-shades",
                "click-shape",
                "count-sides",
                "visual-addition",
            ]
        },
        (2801, 2802, 2803),
    ),
    "fresh29": cases(
        {
            "visual": ["circle-center", "grid-coordinate", "drag-box"],
            "interaction": ["use-spinner", "sign-agreement", "scroll-text", "enter-date"],
            "workflow": ["order-food", "buy-ticket", "email-inbox-reply", "book-flight-nodelay"],
        },
        (2901, 2902),
    ),
    "external29": cases({"upstream": list(EXTERNAL)}, (2900,)),
}


def budget(strategy: str) -> int:
    if strategy not in STRATEGIES:
        raise ValueError("unknown strategy")
    return 14
