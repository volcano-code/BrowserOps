"""Post-study gestures from visible shapes, list labels and measured destinations."""

from __future__ import annotations

import math
import re
from typing import cast

from PIL import Image

from evals.miniwob import geometry30 as geo
from evals.miniwob import planner27 as p

DIRECTION = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def option(description: str, command: str, kind: str, **facts) -> list[dict]:
    return [dict(description=description, commands=[command], evidence=dict(kind=kind, **facts))]


def confirm(live: dict, goal: str, **evidence) -> list[dict]:
    buttons = [
        k
        for k, line in live.items()
        if p.role(line) == "button"
        and p.label(line).lower() in ("submit", "confirm", "done", "ok")
        and p.label(line).lower() in goal
    ]
    if len(buttons) != 1:
        return []
    k = buttons[0]
    return option(
        "Confirm the measured placement with the requested button.",
        f"click({k!r})",
        "confirm",
        button=k,
        **evidence,
    )


def reorder(img: Image.Image, items: list, goal: str) -> list[dict]:
    items.sort(key=lambda r: r[2][1])
    names = [name.casefold() for _, name, _ in items]
    if not all(names) or len(set(names)) != len(names):
        return []
    matched = [
        i
        for i, v in enumerate(names)
        if re.match(r"^(?:drag|move) (?:the )?[\"']?" + re.escape(v) + r"[\"']?\s", goal)
    ]
    if len(matched) != 1:
        return []
    i = matched[0]
    by = re.search(r"\b(up|down) (?:by )?(one|two|three|\d{1,2}) (?:place|slot|position|row)", goal)
    ordinal = re.search(
        r"\bto (?:the )?(\d{1,3})(?:st|nd|rd|th)? (?:place|position|slot|row)\b", goal
    )
    if ordinal:
        j = int(ordinal[1]) - 1
    elif by:
        word = by[2]
        count = int(word) if word.isdigit() else {"one": 1, "two": 2, "three": 3}[word]
        j = i + count * (1 if by[1] == "down" else -1)
    elif re.search(r"\bto (?:the )?(?:top|start|first)\b", goal):
        j = 0
    elif re.search(r"\bto (?:the )?(?:bottom|end|last)\b", goal):
        j = len(items) - 1
    else:
        relative = re.search(r"\b(above|below|before|after) (.+?)\.?$", goal)
        if not relative or relative[2].strip("\"'") not in names:
            return []
        anchor = names.index(relative[2].strip("\"'"))
        j = anchor - int(i < anchor) + int(relative[1] in {"below", "after"})
    if i == j or not 0 <= j < len(items):
        return []
    key, name, (x, y, w, h) = items[i]
    dst, _, (u, v, t, row_height) = items[j]
    # Look for the first isolated ink column group at the left of each row.
    band = img.crop(
        (round(x + w * 0.02), round(y + h * 0.18), round(x + w * 0.25), round(y + h * 0.82))
    ).convert("L")
    data = band.tobytes()
    columns = [
        a
        for a in range(band.width)
        if any(data[b * band.width + a] < 140 for b in range(band.height))
    ]
    if not columns:
        return []
    right = next((a for a, b in zip(columns, columns[1:], strict=False) if b - a >= 3), columns[-1])
    handle = round(x + w * 0.02 + (columns[0] + right) / 2)
    ratio = (handle - x) / w
    start = [handle, round(y + h / 2)]
    end = [round(u + t * ratio), round(v + row_height * (0.72 if j > i else 0.28))]
    return option(
        f"Drag the handle of {name!r} to position {j + 1}.",
        f"mouse_drag_and_drop({start[0]}, {start[1]}, {end[0]}, {end[1]})",
        "reorder",
        source=key,
        destination=dst,
        start_xy=start,
        xy=end,
    )


def candidates(obs: dict, page: str, goal: str, executed: list[str]) -> list[dict]:
    """At most one command per choice. Re-read the next frame after any drag."""
    goal = goal.strip().casefold()
    if re.search(r"\b(?:never|not|avoid|except|without)\b", goal):
        return []
    drag = re.search(r"\b(?:drag|move)\b", goal)
    midpoint = re.search(r"\bmid[ -]?point\b", goal)
    if not (drag or midpoint):
        return []
    source = obs["screenshot"]
    image = (source if isinstance(source, Image.Image) else Image.fromarray(source)).convert("RGB")
    live = {}
    surfaces = {}
    rows = []
    for key, line in p.snapshot(page).items():
        prop = obs["extra_element_properties"].get(key, {})
        rect = prop.get("bbox")
        if (
            not rect
            or not prop.get("visibility", 1)
            or re.search(r"(?:disabled|hidden|ignored)=True", line)
        ):
            continue
        if len(rect) != 4 or not all(math.isfinite(x) for x in rect):
            continue
        x, y, w, h = rect
        if min(w, h) < 5 or x < 0 or y < 0 or x + w / 2 >= image.width or y + h / 2 >= image.height:
            continue
        live[key] = line
        if x + w > image.width or y + h > image.height:
            continue
        if p.role(line) == "listitem":
            name = p.label(line)
            if not name:
                m = re.search(
                    r"(?m)^\[" + re.escape(key) + r"\] listitem .*\n(StaticText .+)$", page
                )
                if m:
                    name = p.label(m[1])
            rows.append((key, name, rect))
        elif p.role(line) in {"image", "canvas", "svgroot"} and w * h < 300000:
            surfaces[key] = (math.ceil(x), math.ceil(y), math.floor(x + w), math.floor(y + h))
    if drag and len(rows) > 1:
        return (
            []
            if any(cmd.startswith("mouse_drag") for cmd in executed)
            else reorder(image, rows, goal)
        )
    if len(surfaces) != 1:
        return []
    key, box = next(iter(surfaces.items()))
    pixels = image.load()
    assert pixels is not None
    ink = set()
    colored = set()
    for x in range(box[0], box[2]):
        for y in range(box[1], box[3]):
            rgb = cast(tuple[int, int, int], pixels[x, y])
            if max(rgb) - min(rgb) > 68:
                colored.add((x, y))
            elif max(rgb) < 135:
                ink.add((x, y))

    def objects(points):
        return [
            b
            for b in geo._parts(points)
            if min(b[2] - b[0], b[3] - b[1]) >= 4
            and max(b[2] - b[0], b[3] - b[1]) <= 3 * min(b[2] - b[0], b[3] - b[1])
        ]

    if midpoint:
        ends = objects(ink)
        if len(ends) != 2:
            return []
        a, b = map(geo._center, ends)
        target = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
        core = {
            (a, b)
            for a, b in colored
            if all((a + dx, b + dy) in colored for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2)))
        }
        marks = objects(core)
        evidence = dict(target_xy=target, endpoints=[a, b], refine=False)
        aim = target
        if executed:
            if len(marks) != 1:
                return []
            marker = geo._center(marks[0])
            distance = math.dist(marker, target)
            if distance < 1.1:
                return confirm(live, goal, target_xy=target, observed=marker, residual=distance)
            if distance > 12:
                return []
            if len(executed) >= 2:
                return (
                    confirm(live, goal, target_xy=target, observed=marker, residual=distance)
                    if distance < 2
                    else []
                )
            evidence.update(marker_xy=marker, refine=True)
            aim = [2 * q - m for q, m in zip(target, marker, strict=True)]
        return geo._click(
            "bisect",
            "Align the marker with the midpoint of both visible points.",
            key,
            box,
            aim,
            **evidence,
        )
    directions = re.findall(r"\b(up|down|left|right)\b", goal)
    if len(directions) != 1:
        return []
    direction = directions[0]
    dx, dy = DIRECTION[direction]
    parts = objects(colored) or objects(ink)
    if len(parts) != 1:
        return []
    rect = parts[0]
    x0, y0, x1, y1 = rect
    points = [(x, y) for x, y in (colored or ink) if x0 <= x < x1 and y0 <= y < y1]
    cx, cy = [round(sum(a) / len(a)) for a in zip(*points, strict=True)]
    if executed:
        prior = re.fullmatch(r"mouse_drag_and_drop\((\d+), (\d+), (\d+), (\d+)\)", executed[-1])
        if not prior:
            return []
        x, y, u, v = map(int, prior.groups())
        delta = (cx - x) * dx + (cy - y) * dy
        planned = (u - x) * dx + (v - y) * dy
        if planned > 0 and delta >= planned * 0.5:
            return confirm(live, goal, observed=[cx, cy], direction=direction, displacement=delta)
        return []
    if (cx, cy) not in points:
        cx, cy = min(points, key=lambda r: (math.dist(r, (cx, cy)), r))
    margin = {"left": x0 - box[0], "right": box[2] - x1, "up": y0 - box[1], "down": box[3] - y1}[
        direction
    ]
    step = min(round((box[2] - box[0] if dx else box[3] - box[1]) * 0.42), margin - 2)
    if step < 5:
        return []
    u, v = cx + dx * step, cy + dy * step
    return option(
        f"Drag the visible shape {direction} within the drawing region.",
        f"mouse_drag_and_drop({cx}, {cy}, {u}, {v})",
        "directional",
        control=key,
        shape=list(rect),
        start_xy=[cx, cy],
        xy=[u, v],
        direction=direction,
    )
