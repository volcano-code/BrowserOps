"""Ground typed form and scroll actions in the current visible accessibility tree.

The generic page summary can end midway through a long textarea or collapse
several roles of a native date input onto one ID. Keep a separate projection of
visible controls, including disabled scroll surfaces. Recompute after each step.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

_ROLES = {"date", "time", "textbox", "searchbox", "slider", "spinbutton", "button"}
_INTENT = re.compile(r'\b(?:press|hit|click|tap)\s+(?:the\s+)?(?:"([^"]+)"|([\w-]+))', re.I)


@dataclass(frozen=True)
class Control:
    bid: str
    role: str
    name: str
    value: str
    attrs: dict
    point: tuple[int, int]

    @property
    def editable(self) -> bool:
        return not self.attrs.get("disabled") and not self.attrs.get("readonly")

    def option(self, command: str, description: str, **facts: object) -> dict:
        return {
            "commands": [command],
            "description": description,
            "evidence": {
                "bid": self.bid,
                "role": self.role,
                "label": self.name[:96],
                "center": list(self.point),
                **facts,
            },
        }


def visible(obs: dict) -> list[Control]:
    """Never recover hidden nodes, root titles, DOM or off-screen controls."""
    tree = obs.get("axtree_object")
    if not isinstance(tree, dict) or obs.get("screenshot") is None:
        return []
    height, width = obs["screenshot"].shape[:2]
    live = {}
    for node in tree.get("nodes", []):
        bid = node.get("browsergym_id")
        if node.get("ignored") or not isinstance(bid, str) or not re.fullmatch(r"\d{1,8}", bid):
            continue
        role = node.get("role", {}).get("value", "").lower()
        if role == "inputtime":
            role = "time"
        if role not in _ROLES:
            continue
        # Subcomponent spinbuttons and picker buttons share the native input's ID.
        if bid in live and role not in {"time", "date"}:
            continue
        box = obs["extra_element_properties"].get(bid, {})
        rect = box.get("bbox")
        if not rect or len(rect) != 4 or (box.get("visibility") or 0) < 0.5:
            continue
        if not all(math.isfinite(v) for v in rect):
            continue
        x, y, w, h = rect
        cx, cy = int(x + w / 2), int(y + h / 2)
        if w < 2 or h < 2 or not (0 <= x + w / 2 < width and 0 <= y + h / 2 < height):
            continue
        attrs = {
            p["name"]: p["value"]["value"]
            for p in node.get("properties", [])
            if p["name"]
            in {"disabled", "readonly", "multiline", "valuemin", "valuemax", "hidden", "valuetext"}
            and "value" in p.get("value", {})
        }
        if attrs.get("hidden"):
            continue
        value = str(node.get("value", {}).get("value", ""))
        # Custom numeric widgets can expose a stale numeric value and a live
        # AX valuetext. Only prefer an explicitly numeric representation.
        shown = str(attrs.get("valuetext", ""))
        if role in {"spinbutton", "slider"} and re.fullmatch(r"-?\d+(?:\.\d+)?", shown):
            value = shown
        live[bid] = Control(
            bid,
            role,
            str(node.get("name", {}).get("value", "")),
            value,
            attrs,
            (cx, cy),
        )
    return list(live.values())


def _submit(controls: list[Control], goal: str, field: Control) -> list[dict]:
    requests = _INTENT.findall(goal)
    if not requests:
        return []
    name = (requests[-1][0] or requests[-1][1]).strip().casefold()
    matches = [v for v in controls if v.role == "button" and v.name.strip().casefold() == name]
    if len(matches) != 1 or matches[0].attrs.get("disabled"):
        return []
    button = matches[0]
    return [
        button.option(
            f"click({button.bid!r})",
            f"Click requested {button.name!r} after checking field {field.bid}.",
            confirmed_field=field.bid,
            confirmed_value=field.value[:160],
        )
    ]


def _set(
    controls: list[Control], goal: str, field: Control, value: str, **facts: object
) -> list[dict]:
    if not field.editable or not value or len(value) > 160 or not value.isprintable():
        return []
    if field.value == value:
        return _submit(controls, goal, field)
    return [
        field.option(
            f"fill({field.bid!r}, {value!r})",
            f"Set {field.role} {field.name[:64]!r} to {value!r}, then verify.",
            requested=value,
            **facts,
        )
    ]


def _scroll(
    controls: list[Control], goal: str, source: Control, executed: Sequence[str]
) -> list[dict]:
    bottom = bool(re.search(r"\b(?:bottom|last|end)\b", goal, re.I))
    if not bottom and not re.search(r"\b(?:first|top|start)\b", goal, re.I):
        return []
    direction = "bottom" if bottom else "top"
    x, y = source.point
    command = f"scroll_at({x}, {y}, 0, {16000 if bottom else -16000})"
    if command not in executed:
        return [
            source.option(command, f"Scroll the text area to the {direction}.", direction=direction)
        ]
    targets = [
        c
        for c in controls
        if c.role in {"textbox", "searchbox"} and not c.attrs.get("multiline") and c.editable
    ]
    if len(targets) != 1:
        return []
    name = re.search(r'\b(?:type|enter|fill in)\s+(?:the\s+)?(?:name\s+)?"([^"]+)"', goal, re.I)
    if name:
        return _set(controls, goal, targets[0], name[1], source=source.bid, position=direction)
    # Only inspect the requested edge of the public AX value after dispatching
    # the corresponding wheel action. Preserve punctuation in the copied token.
    position = re.search(r"\b(first|last|second[ -]to[ -]last|penultimate)\s+word\b", goal, re.I)
    if not position:
        return []
    token = position[1].lower()
    index = {"first": 0, "last": -1}.get(token, -2)
    words = source.value.split()
    if not words or len(words) < abs(index):
        return []
    return _set(controls, goal, targets[0], words[index], source=source.bid, position=token)


def _native(controls: list[Control], goal: str, field: Control) -> list[dict]:
    if field.role == "date":
        dates = re.findall(r"\b(?:\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})\b", goal)
        if len(dates) != 1:
            return []
        fmt = "%m/%d/%Y" if "/" in dates[0] else "%Y-%m-%d"
        try:
            value = datetime.strptime(dates[0], fmt).date().isoformat()
        except ValueError:
            return []
        return _set(controls, goal, field, value, source=dates[0])
    if field.role == "time":
        times = re.findall(r"\b\d{1,2}:\d{2}(?:\s*[aApP][mM])?\b", goal)
        if len(times) != 1:
            return []
        text = times[0].replace(" ", "").upper()
        try:
            value = datetime.strptime(text, "%I:%M%p" if text.endswith("M") else "%H:%M").strftime(
                "%H:%M"
            )
        except ValueError:
            return []
        return _set(controls, goal, field, value, source=times[0])
    if not re.search(r"\b(?:slider|spinner|number|value)\b", goal, re.I):
        return []
    numbers = re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?!\w)", goal)
    if len(numbers) != 1:
        return []
    number = float(numbers[0])
    low, high = field.attrs.get("valuemin"), field.attrs.get("valuemax")
    if not math.isfinite(number):
        return []
    if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low < high:
        if not low <= number <= high:
            return []
    if field.value and re.fullmatch(r"-?\d+(?:\.\d+)?", field.value):
        if float(field.value) == number:
            return _submit(controls, goal, field)
    return _set(controls, goal, field, numbers[0], minimum=low, maximum=high)


def candidates(obs: dict, page: str, goal: str, executed: Sequence[str] = ()) -> list[dict]:
    """Offer one grounded atomic next action, or abstain on an ambiguous form."""
    if re.search(r"\b(?:avoid|not|never|except|unless)\b", goal, re.I):
        return []
    controls = visible(obs)
    areas = [v for v in controls if v.role == "textbox" and v.attrs.get("multiline")]
    if len(areas) == 1 and re.search(r"\b(?:text ?area|scroll)\b", goal, re.I):
        return _scroll(controls, goal, areas[0], executed)
    typed = [v for v in controls if v.role in {"date", "time", "slider", "spinbutton"}]
    if len(typed) == 1 and not any(v.role in {"textbox", "searchbox"} for v in controls):
        return _native(controls, goal, typed[0])
    return []
