"""Locked study declarations. Task identities are private to the experiment runner."""

from importlib import import_module

from evals.miniwob import panels26, panels28, panels29

HISTORICAL = [dict(c) for c in panels29.PANELS["fresh29"]]
NEW = panels28.cases(
    {
        "geometry": ["find-midpoint", "drag-circle", "drag-single-shape", "drag-items"],
        "interaction": ["use-slider", "use-slider-2", "scroll-text-2", "highlight-text"],
        "workflow": [
            "choose-date-medium",
            "email-inbox-forward",
            "click-collapsible-nodelay",
            "social-media-all",
        ],
    },
    (3001, 3002),
)
ARMS = {
    "history30": ("grounded29", "agent30"),
    "fresh30": ("grounded29", "agent30"),
    "cross30": ("grounded29", "agent30", "stateless30"),
}
LIMIT = 14


def cases(panel: str) -> list[dict]:
    if panel == "cross30":
        return list(import_module("evals.miniwob.cross30").CASES)
    if panel == "history30":
        return HISTORICAL
    if panel != "fresh30":
        raise ValueError("unknown panel")
    used = {
        c["task"]
        for study in (panels26.PANELS, panels28.PANELS, panels29.PANELS)
        for rows in study.values()
        for c in rows
    }
    if used.intersection(c["task"] for c in NEW):
        raise ValueError("reused public template")
    return NEW
