"""Bounded geometry actions derived exclusively from rendered, visible controls."""

from __future__ import annotations

import math
import re
from typing import Any, cast

from PIL import Image

from evals.miniwob import planner27

type Box = tuple[int, int, int, int]
type Point = tuple[int, int]


def _box(points: set[Point]) -> Box:
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs) + 1, max(ys) + 1


def _center(box: Box) -> list[float]:
    return [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]


def _click(kind: str, desc: str, key: str, box: Box, aim: list[float], **facts: Any) -> list[dict]:
    x, y = map(math.ceil, aim)
    if not (box[0] <= x < box[2] and box[1] <= y < box[3]):
        return []
    return [
        dict(
            description=desc,
            commands=[f"mouse_click({x}, {y})"],
            evidence=dict(kind=kind, control=key, bounds=list(box), xy=[x, y], **facts),
        )
    ]


def _parts(points: set[Point]) -> list[Box]:
    remaining = points.copy()
    result = []
    while remaining:
        start = remaining.pop()
        stack = [start]
        cluster = {start}
        while stack:
            x, y = stack.pop()
            for p in (
                (x + 1, y),
                (x - 1, y),
                (x, y + 1),
                (x, y - 1),
                (x + 1, y + 1),
                (x + 1, y - 1),
                (x - 1, y + 1),
                (x - 1, y - 1),
            ):
                if p in remaining:
                    remaining.remove(p)
                    cluster.add(p)
                    stack.append(p)
        if len(cluster) >= 6:
            result.append(_box(cluster))
            if len(result) > 300:
                return []
    return sorted(result)


def _circle(key: str, box: Box, ink: set[Point], color: set[Point]) -> list[dict]:
    if len(ink) < 25:
        return []
    # Unrelated controls may overlap an edge of the drawing surface.
    rings = [
        r
        for r in _parts(ink)
        if min(r[2] - r[0], r[3] - r[1]) >= 12 and abs((r[2] - r[0]) - (r[3] - r[1])) <= 2
    ]
    if len(rings) != 1:
        return []
    outline = rings[0]
    ink = {(x, y) for x, y in ink if outline[0] <= x < outline[2] and outline[1] <= y < outline[3]}
    cx, cy = _center(outline)
    w, h = outline[2] - outline[0], outline[3] - outline[1]
    radius = (w + h) / 4
    if radius < 6 or abs(w - h) > max(2, radius * 0.1):
        return []
    rim = [math.hypot(x + 0.5 - cx, y + 0.5 - cy) for x, y in ink]
    if sum(abs(d - radius) <= max(2.5, radius * 0.08) for d in rim) < 0.88 * len(rim):
        return []
    evidence: dict[str, Any] = dict(target_xy=[cx, cy], outline=list(outline), refine=False)
    aim = [cx, cy]
    description = "Place the marker at the measured center of the circular outline."
    if color:
        # The first click may render a few pixels from the pointer. Invert
        # that observed displacement once. No assumption about page zoom.
        marks = _parts(color)
        if len(marks) != 1:
            return []
        mark = marks[0]
        mx, my = _center(mark)
        if max(mark[2] - mark[0], mark[3] - mark[1]) > radius or not 0.6 < math.hypot(
            mx - cx, my - cy
        ) <= min(radius, 12):
            return []
        aim = [2 * cx - mx, 2 * cy - my]
        evidence.update(marker_xy=[mx, my], refine=True)
        description = "Recenter the visible marker by compensating for its measured displacement."
    return _click("center", description, key, box, aim, **evidence)


def _axis(values: list[float]) -> list[float]:
    groups: list[list[float]] = []
    for v in sorted(values):
        if not groups or v - groups[-1][0] > 2:
            groups.append([])
        groups[-1].append(v)
    axis = [sum(g) / len(g) for g in groups]
    if len(axis) < 3:
        return []
    step = (axis[-1] - axis[0]) / (len(axis) - 1)
    if step < 6 or any(abs(b - a - step) > 2 for a, b in zip(axis, axis[1:], strict=False)):
        return []
    return axis


def _grid(
    key: str, box: Box, ink: set[Point], color: set[Point], match: re.Match[str]
) -> list[dict]:
    dots = [_center(b) for b in _parts(color) if abs((b[2] - b[0]) - (b[3] - b[1])) <= 2]
    xs = _axis([p[0] for p in dots])
    ys = _axis([p[1] for p in dots])
    if not xs or not ys or len(xs) * len(ys) != len(dots):
        return []

    # Locate the two axes independently from the dark horizontal and vertical rules.
    def origin(axis: list[float], dim: int) -> int | None:
        scores = [sum(abs(p[dim] + 0.5 - c) <= 1 for p in ink) for c in axis]
        best = max(scores)
        if best < 8 or sorted(scores)[-2] > 0.7 * best:
            return None
        return scores.index(best)

    x0, y0 = origin(xs, 0), origin(ys, 1)
    if x0 is None or y0 is None:
        return []
    dx, dy = map(int, match.groups())
    ix, iy = x0 + dx, y0 - dy
    if not (0 <= ix < len(xs) and 0 <= iy < len(ys)):
        return []
    target = [p for p in dots if abs(p[0] - xs[ix]) <= 1 and abs(p[1] - ys[iy]) <= 1]
    if len(target) != 1:
        return []
    return _click(
        "grid",
        f"Select the visible grid point at ({dx}, {dy}).",
        key,
        box,
        target[0],
        requested=[dx, dy],
        origin=[xs[x0], ys[y0]],
        columns=xs,
        rows=ys,
    )


def _drag(controls: dict[str, Box]) -> list[dict]:
    if len(controls) != 2:
        return []
    source, target = sorted(
        controls,
        key=lambda k: (controls[k][2] - controls[k][0]) * (controls[k][3] - controls[k][1]),
    )
    a, b = controls[source], controls[target]
    if any(a[i + 2] - a[i] >= b[i + 2] - b[i] for i in (0, 1)):
        return []
    if all(b[i] <= a[i] and a[i + 2] <= b[i + 2] for i in (0, 1)):
        return []
    x, y = map(round, _center(a))
    u, v = map(round, _center(b))
    return [
        dict(
            description="Drag the smaller object into the center of the larger one.",
            commands=[f"mouse_drag_and_drop({x}, {y}, {u}, {v})"],
            evidence=dict(
                kind="contain",
                control=source,
                destination=target,
                bounds=list(a),
                destination_bounds=list(b),
                start_xy=[x, y],
                xy=[u, v],
            ),
        )
    ]


def candidates(obs: dict, page: str, goal: str) -> list[dict]:
    """Return semantic gesture candidates. No hidden element or free-form position."""
    goal = goal.casefold()
    if re.search(r"\b(?:not|avoid|except|outside|never)\b", goal):
        return []
    drag = bool(
        re.search(r"\b(?:drag|move)\b", goal) and re.search(r"\b(?:inside|into|within)\b", goal)
    )
    match = (
        re.search(r"\(\s*(-?\d{1,3})\s*,\s*(-?\d{1,3})\s*\)", goal)
        if re.search(r"grid|coordinate", goal)
        else None
    )
    center = bool(re.search(r"\bcent(?:er|re)\b", goal) and "circl" in goal)
    midpoint = bool(re.search(r"\b(?:midpoint|middle point|halfway)\b", goal))
    if not any((drag, match, center, midpoint)):
        return []
    src = obs["screenshot"]
    img = (src if isinstance(src, Image.Image) else Image.fromarray(src)).convert("RGB")
    controls = {}
    for key, line in planner27.snapshot(page).items():
        props = obs["extra_element_properties"].get(key, {})
        if not props.get("visibility", 1) or re.search(r"(?:disabled|hidden|ignored)=True", line):
            continue
        bbox = props.get("bbox")
        if not bbox or len(bbox) != 4 or not all(math.isfinite(v) for v in bbox):
            continue
        x, y, w, h = bbox
        if (
            min(w, h) < 5
            or x < 0
            or y < 0
            or x + w > img.width
            or y + h > img.height
            or w * h > 300_000
        ):
            continue
        role = planner27.role(line)
        if role in {"image", "svgroot", "canvas"} or (
            drag and role == "generic" and "clickable" in line
        ):
            controls[key] = (math.floor(x), math.floor(y), math.ceil(x + w), math.ceil(y + h))
    if drag and len(controls) != 1:
        return _drag(controls)
    if len(controls) != 1:
        return []
    key, box = next(iter(controls.items()))
    pixels = img.load()
    assert pixels is not None
    ink: set[Point] = set()
    color: set[Point] = set()
    for x in range(box[0], box[2]):
        for y in range(box[1], box[3]):
            rgb = cast(tuple[int, int, int], pixels[x, y])
            if max(rgb) - min(rgb) > 100:
                color.add((x, y))
            elif max(rgb) < 165:
                ink.add((x, y))
    if drag:
        pieces = _parts(color | ink)
        if len(pieces) != 2:
            return []
        result = _drag({str(i): b for i, b in enumerate(pieces)})
        if result:
            result[0]["evidence"].update(control=key, destination=key, surface=list(box))
        return result
    if match:
        return _grid(key, box, ink, color, match)
    if center:
        return _circle(key, box, ink, color)
    dots = _parts(color) or _parts(ink)
    if midpoint and len(dots) == 1 and len(ink) >= 10:
        # A thin line may join the endpoints. Accept only a near-linear stroke.
        def farthest(origin: Point) -> Point:
            return max(ink, key=lambda p: (math.dist(p, origin), p))

        start = farthest(min(ink))
        end = farthest(start)
        length = math.dist(start, end)
        if length > 12:
            dx, dy = end[0] - start[0], end[1] - start[1]
            residual = max(abs((x - start[0]) * dy - (y - start[1]) * dx) for x, y in ink) / length
            if residual <= max(3, length * 0.05):
                dots = [(x, y, x + 1, y + 1) for x, y in (start, end)]
    if midpoint and len(dots) == 2:
        a, b = map(_center, dots)
        return _click(
            "midpoint",
            "Click halfway between the two visible markers.",
            key,
            box,
            [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2],
            endpoints=[a, b],
        )
    return []
