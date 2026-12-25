"""Constrained browser skills. A model can select a region, never emit coordinates."""

from __future__ import annotations

import importlib
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from evals.miniwob import planner27 as p
from evals.miniwob import policy

KEYS = ("Enter", "Escape", "Tab", "ArrowDown", "ArrowUp")
GRAPHICS = {"svgroot", "canvas", "image"}
type Scope = dict[str, list[str]]


class Action(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal[
        "fill",
        "select_option",
        "click",
        "focus",
        "press",
        "dblclick",
        "hover",
        "drag_and_drop",
        "click_part",
        "scroll_at",
    ]
    target: str = Field(pattern=r"^[0-9]{1,8}$")
    text: str = Field(max_length=160)

    def basic(self) -> policy.Action | None:
        if self.action in {"click", "focus", "select_option", "fill"}:
            return policy.Action.model_validate(self.model_dump())
        return None

    def command(self, page: str, scope: Scope, points: dict) -> str:
        live = p.snapshot(page)
        k, op, arg = self.target, self.action, self.text
        if k not in live or k not in scope.get(op, []) or not arg.isprintable():
            raise ValueError("operation outside current controls")
        action = self.basic()
        if action is not None:
            return action.command(list(live))
        if op == "press" and arg in KEYS:
            return f"press({k!r}, {arg!r})"
        if op in {"dblclick", "hover"} and not arg:
            return f"{op}({k!r})"
        if op == "drag_and_drop" and k != arg and arg in live and arg in scope[op]:
            return f"drag_and_drop({k!r}, {arg!r})"
        if op in {"click_part", "scroll_at"} and k in points and arg in points[k]:
            x, y = points[k][arg]["xy"]
            if not all(type(v) is int and 0 <= v < 4096 for v in (x, y)):
                raise ValueError("invalid coordinate")
            if (
                op == "click_part"
                and re.fullmatch(r"part[0-9]+", arg)
                and p.role(live[k]) in GRAPHICS
            ):
                return f"mouse_click({x}, {y})"
            if op == "scroll_at" and arg in {"up", "down"}:
                return f"scroll_at({x}, {y}, 0, {225 if arg == 'down' else -225})"
        raise ValueError("invalid bounded tool argument")


class Plan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan: list[Action] = Field(min_length=1, max_length=3)


def components(image, rect: tuple[int, int, int, int]) -> dict:
    """Extract connected visible ink on a flat background, within one graphic."""
    x0, y0, x1, y1 = rect
    size = (x1 - x0) * (y1 - y0)
    if not 16 <= size <= 180_000:
        return {}
    patch = image.crop(rect)
    dominant = max(patch.getcolors(size) or [(0, (0, 0, 0))])
    if dominant[0] < size * 0.55:
        return {}
    pixels = image.load()
    ink = {
        (x, y)
        for y in range(y0, y1)
        for x in range(x0, x1)
        if math.dist(pixels[x, y], dominant[1]) > 80
    }
    parts = []
    for start in sorted(ink):
        if start not in ink:
            continue
        stack = [start]
        ink.remove(start)
        xs, ys = [], []
        while stack:
            x, y = stack.pop()
            xs.append(x)
            ys.append(y)
            for other in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if other in ink:
                    ink.remove(other)
                    stack.append(other)
        left, top = min(xs), min(ys)
        w, h = max(xs) - left + 1, max(ys) - top + 1
        if min(w, h) < 4 or len(xs) < 12 or max(w, h) > max(x1 - x0, y1 - y0) * 0.96:
            continue
        cx, cy = left + w // 2, top + h // 2
        density = len(xs) / (w * h)
        shape = "symbol"
        if abs(w - h) <= max(2, 0.12 * w) and 0.68 <= density <= 0.88:
            shape = "circle"
        elif density > 0.93:
            shape = "rectangle"
        elif 0.43 <= density <= 0.59 and min(w, h) > 7:
            shape = "possible triangle"
        parts.append({"xy": [cx, cy], "wh": [w, h], "shape": shape, "rgb": list(pixels[cx, cy])})
        if len(parts) > 25:
            return {}
    return {f"part{i}": v for i, v in enumerate(parts)}


def locations(obs: dict, page: str, goal: str, vision: bool) -> dict:
    """Recomputed from each frame before a gesture, including on replay."""
    scroll = bool(re.search(r"\b(?:scroll|bottom|end of|read through)\b", goal, re.I))
    image = None
    height, width = obs["screenshot"].shape[:2]
    points = {}
    for k, v in p.snapshot(page).items():
        props = obs["extra_element_properties"].get(k, {})
        box = props.get("bbox")
        if not box or not props.get("visibility", 1) or "disabled=True" in v:
            continue
        x, y, w, h = box
        if not all(math.isfinite(n) for n in box):
            continue
        left, top, right, bottom = (
            max(0, math.ceil(x)),
            max(0, math.ceil(y)),
            min(width, math.floor(x + w)),
            min(height, math.floor(y + h)),
        )
        if right - left < 3 or bottom - top < 3:
            continue
        if scroll and bottom - top >= 40:
            points[k] = {
                s: {"xy": [(left + right) // 2, (top + bottom) // 2]} for s in ("up", "down")
            }
        if vision and p.role(v) in GRAPHICS:
            if image is None:
                image = (
                    importlib.import_module("PIL.Image").fromarray(obs["screenshot"]).convert("RGB")
                )
            parts = components(image, (left, top, right, bottom))
            if parts:
                points.setdefault(k, {}).update(parts)
    return points


def domain(page: str, goal: str, points: dict, facts: p.Evidence) -> Scope:
    live = p.snapshot(page)
    scope = p.actions(goal, page, facts)
    drag = bool(re.search(r"\b(?:drag|drop|reorder|move)\b", goal, re.I))
    for k, line in live.items():
        kind = p.role(line)
        if "disabled=True" in line:
            continue
        if kind in p.INPUTS | p.MENUS | {"slider"}:
            scope.setdefault("press", []).append(k)
        if kind in p.INPUTS and k not in facts.sources and k not in scope.get("fill", []):
            scope.setdefault("fill", []).append(k)
        if kind in {"label", "labeltext", "listitem", "generic", "cell"} and re.search(
            r"edit|double.click|rename", goal, re.I
        ):
            scope.setdefault("dblclick", []).append(k)
        if re.search(r"\b(?:hover|point at|mouse over)\b", goal, re.I):
            scope.setdefault("hover", []).append(k)
        if drag:
            scope.setdefault("drag_and_drop", []).append(k)
        if "down" in points.get(k, {}):
            scope.setdefault("scroll_at", []).append(k)
        if "part0" in points.get(k, {}):
            scope.setdefault("click_part", []).append(k)
    if len(scope.get("drag_and_drop", [])) < 2:
        scope.pop("drag_and_drop", None)
    return {
        op: [k for k in keys if "disabled=True" not in live[k]]
        for op, keys in scope.items()
        if any("disabled=True" not in live[k] for k in keys)
    }


def schema(scope: Scope, points: dict, limit: int) -> dict:
    variants = []
    for op, keys in scope.items():
        allowed = None
        if op == "press":
            allowed = list(KEYS)
        elif op == "click_part":
            allowed = sorted({part for k in keys for part in points[k] if part.startswith("part")})
        elif op == "scroll_at":
            allowed = ["up", "down"]
        elif op == "drag_and_drop":
            allowed = keys
        elif op not in ("fill", "select_option"):
            allowed = [""]
        text: dict[str, object] = {"type": "string"}
        if allowed:
            text["enum"] = allowed
        variants.append(
            {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": [op]},
                    "target": {"type": "string", "enum": keys},
                    "text": text,
                },
                "required": ["action", "target", "text"],
                "additionalProperties": False,
            }
        )
    return {
        "type": "object",
        "properties": {
            "plan": {
                "type": "array",
                "items": {"anyOf": variants},
                "minItems": 1,
                "maxItems": limit,
            }
        },
        "required": ["plan"],
        "additionalProperties": False,
    }
