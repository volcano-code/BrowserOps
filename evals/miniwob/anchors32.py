"""Anchor visible actions to repeated accessibility rows and a rendered scrollbar.

The projection ignores DOM data, titles and image resources. Offscreen geometry
may establish overflow but never provides text or an action handle. Without a
visible thumb this module does not propose wheel actions. Dispatchers still
have to verify the resulting screen, as an application can consume the wheel.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from itertools import groupby

from PIL import Image

from evals.miniwob import tools31


@dataclass(frozen=True)
class _Box:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    @property
    def center(self):
        return self.x + self.w / 2, self.y + self.h / 2

    def contains(self, other):
        x, y = other.center
        return self.x <= x < self.right and self.y <= y < self.bottom


def _box(prop: dict) -> _Box | None:
    rect = prop.get("bbox")
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        return None
    if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in rect):
        return None
    if not all(math.isfinite(x + w) for x, w in zip(rect[:2], rect[2:], strict=True)):
        return None
    if rect[2] <= 0 or rect[3] <= 0:
        return None
    return _Box(*rect)


def _visible(prop: dict):
    fraction = prop.get("visibility")
    return isinstance(fraction, (float, int)) and 0.5 <= fraction <= 1


def _thumb(screen, box, edge):
    """Find one long thumb contrasting with both rails, ignoring end-cap arrows."""
    x0, x1 = math.ceil(edge), math.floor(box.right)
    y0, y1 = math.ceil(box.y), math.floor(box.bottom)
    width = x1 - x0
    if not (4 <= width <= box.w / 4 and width * 3 < box.h):
        return False
    if x0 < 0 or x1 > screen.width or y0 < 0 or y1 > screen.height:
        return False
    track = screen.crop((x0, y0, x1, y1)).convert("L")
    margin = width // 2
    center = width // 2

    def contrast(y):
        left, right = track.getpixel((0, y)), track.getpixel((width - 1, y))
        mid = track.getpixel((center, y))
        return abs(left - right) < 16 and abs(mid - (left + right) / 2) > 24

    # A scrollbar can have an arrow at either end. Reject small contrasting
    # fragments and a full-height border, neither of which locates a thumb.
    marks = (contrast(y) for y in range(margin, track.height - margin))
    runs = [sum(1 for _ in part) for active, part in groupby(marks) if active]
    height = track.height - 2 * margin
    return sum(width <= n < min(height, 0.85 * track.height) for n in runs) == 1


def _wheel(screen, viewport, boxes):
    edge = max(b.right for b in boxes)
    if not _thumb(screen, viewport, edge):
        return {}
    below = max(b.bottom for b in boxes) - viewport.bottom
    above = viewport.y - min(b.y for b in boxes)
    x = math.floor((viewport.x + edge) / 2)
    y = math.floor(viewport.center[1])
    if not (0 <= x < min(screen.width, 4096) and 0 <= y < min(screen.height, 4096)):
        return {}
    # Retain enough of the last row to keep visual continuity.
    cap = min(16000, int(viewport.h * 2 / 3))
    return {
        name: [x, y, 0, sign * min(cap, math.ceil(remaining))]
        for name, sign, remaining in (("down", 1, below), ("up", -1, above))
        if remaining > max(1, viewport.h * 0.01)
    }


def _hidden(node):
    return node.get("ignored") or any(
        p.get("name") in {"hidden", "invisible"} and p.get("value", {}).get("value") is True
        for p in node.get("properties", [])
    )


def _row_content(root, nodes, properties, screen, viewport, clicks, page):
    """Bind each StaticText to its own nearest measured ancestor, not the next row."""
    pending = [(root, False)]
    row = _box(properties.get(nodes[root].get("browsergym_id"), {}))
    seen = set()
    names = []
    controls = {}
    while pending:
        key, shown = pending.pop()
        if key in seen or key not in nodes:
            continue
        seen.add(key)
        node = nodes[key]
        if _hidden(node):
            continue
        bid = node.get("browsergym_id")
        role = node.get("role", {}).get("value", "").lower()
        if bid:
            prop = properties.get(bid, {})
            box = _box(prop)
            shown = bool(box and _visible(prop) and viewport.contains(box) and screen.contains(box))
            if shown and box and bid in clicks:
                controls[bid] = (box, role)
        # A cropped title must not be silently replaced by body text.
        if role == "statictext" and not shown and not names and row and row.y < viewport.y:
            return [], {}
        if shown and role in {"statictext", "heading", "link"}:
            value = node.get("name", {}).get("value", "")
            if (
                isinstance(value, str)
                and value.strip()
                and value.isprintable()
                and repr(value) in page
            ):
                names.append(value.strip()[:64])
        pending.extend((child, shown) for child in reversed(node.get("childIds", [])))
    return names, controls


def _describe(names, controls, root, goal):
    handle = next((n for n in names if re.fullmatch(r"@[\w.-]+", n)), "")
    title = names[0]
    if handle and handle != title:
        title += f" ({handle})"
    match = any(
        n and re.search(r"(?<![\w@])" + re.escape(n) + r"(?!\w)", goal, re.I)
        for n in (names[0], handle)
    )
    labels = {}
    for bid, (box, role) in controls.items():
        if root == bid:
            where = "row body"
        else:
            # Count only visible controls in the same visual line. AX traversal
            # order can be the reverse of painted order for floated controls.
            band = sorted(
                (other.center[0], k)
                for k, (other, _) in controls.items()
                if k != root and abs(box.center[1] - other.center[1]) <= min(other.h, box.h) / 2
            )
            index = band.index((box.center[0], bid)) + 1
            where = f"{'icon' if role == 'image' else role} {index} of {len(band)} from left"
        labels[bid] = f"row {title!r}, {where}"
    return labels, match


def project(obs: dict, page: str, goal: str) -> dict:
    """Return bounded action labels, optional physical wheel deltas and a planning cue."""
    empty = {"labels": {}, "scroll": {}, "hint": ""}
    tree = obs.get("axtree_object")
    shot = obs.get("screenshot")
    if not isinstance(tree, dict) or shot is None:
        return empty
    try:
        image = shot if isinstance(shot, Image.Image) else Image.fromarray(shot)
    except (TypeError, ValueError, AttributeError):
        return empty
    screen = _Box(0, 0, image.width, image.height)
    props = obs.get("extra_element_properties", {})
    nodes = {n["nodeId"]: n for n in tree.get("nodes", []) if "nodeId" in n}
    clicks = set(tools31.options(page).get("click", []))
    if not clicks:
        return empty
    results = []
    for parent in nodes.values():
        prop = props.get(parent.get("browsergym_id"), {})
        viewport = _box(prop)
        if not viewport or not _visible(prop) or not screen.contains(viewport) or _hidden(parent):
            continue
        rows = []
        for key in parent.get("childIds", []):
            n = nodes.get(key, {})
            box = _box(props.get(n.get("browsergym_id"), {}))
            if (
                box
                and not _hidden(n)
                and 0.55 * viewport.w <= box.w <= viewport.w
                and box.h < viewport.h
            ):
                rows.append((key, box))
        if len(rows) < 2:
            continue
        rows.sort(key=lambda pair: pair[1].y)
        boxes = [box for _, box in rows]
        if any(abs(b.x - boxes[0].x) > 0.06 * viewport.w for b in boxes):
            continue
        if any(
            a.bottom > b.y + 0.1 * min(a.h, b.h) for a, b in zip(boxes, boxes[1:], strict=False)
        ):
            continue
        labels = {}
        anchored = 0
        hits = []
        partial = False
        for key, box in rows:
            if box.y < viewport.y - box.h / 3 or box.y >= viewport.bottom:
                continue
            names, controls = _row_content(key, nodes, props, screen, viewport, clicks, page)
            if not names:
                continue
            desc, match = _describe(names, controls, nodes[key].get("browsergym_id"), goal)
            anchored += bool(desc)
            labels.update(desc)
            if match:
                hits.extend(desc)
                partial |= not desc and box.bottom > viewport.bottom
        if not labels:
            continue
        scroll = _wheel(image, viewport, boxes)
        # Do not mistake an outer page wrapper containing one list for
        # a single row. A cropped list may have only one complete row.
        if anchored < 2 and not scroll:
            continue
        if hits:
            hint = "Visible matching row controls: " + ", ".join(f"[{k}]" for k in hits)
        elif partial and "down" in scroll:
            hint = "A matching row is clipped. Scroll down before choosing its controls."
        elif scroll:
            hint = "No exact row-label match in view. Scroll to inspect additional rows."
        else:
            hint = ""
        results.append((hits, partial, dict(labels=labels, scroll=scroll, hint=hint)))
    if not results:
        return empty
    return max(
        results, key=lambda r: (bool(r[0]), r[1], bool(r[2]["scroll"]), len(r[2]["labels"]))
    )[2]
