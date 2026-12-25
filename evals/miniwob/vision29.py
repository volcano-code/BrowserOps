"""R29 read-only visual observations. All inferred values are advisory, never commands."""

from __future__ import annotations

import colorsys
import importlib
import io
import math
import re
from pathlib import Path
from typing import Any

from browserops_agent import trace
from evals.miniwob import planner27 as p
from evals.miniwob import vision28

MODEL = vision28.MODEL
MAX_FRAMES = vision28.MAX_FRAMES
Perception = vision28.Perception
endpoint = vision28.endpoint
local_model = vision28.local_model
relevant = vision28.relevant

type Box = tuple[int, int, int, int]
INTERACTIVE = (
    p.INPUTS
    | p.CHOICES
    | p.MENUS
    | {"button", "link", "tab", "menuitem", "slider", "treeitem", "option"}
)


def _controls(props: dict, ids: list[str], page: str, width: int, height: int) -> dict[str, Box]:
    """Restrict visual references to current controls with a visible centre."""
    live = p.snapshot(page)
    result = {}
    for bid in ids:
        item = props.get(bid, {})
        box = item.get("bbox")
        if not box or not item.get("visibility", 1) or not re.fullmatch(r"[0-9]{1,8}", bid):
            continue
        if page:
            line = live.get(bid, "")
            if ("clickable" not in line and p.role(line) not in INTERACTIVE) or (
                "disabled=True" in line
            ):
                continue
        x, y, w, h = map(float, box)
        if not all(map(math.isfinite, (x, y, w, h))) or min(w, h) < 1:
            continue
        if 0 <= x + w / 2 < width and 0 <= y + h / 2 < height:
            result[bid] = (round(x), round(y), round(x + w), round(y + h))
    return result


def _crop(image: Any, boxes: dict[str, Box]) -> Box:
    """Remove a constant exterior background, then blank bands. Include all targets."""
    image_lib = importlib.import_module("PIL.Image")
    ops = importlib.import_module("PIL.ImageChops")
    width, height = image.size
    full = (0, 0, width, height)
    base = image_lib.new("RGB", image.size, image.getpixel((width - 1, height - 1)))
    bounds = ops.difference(image, base).getbbox() or full
    part = image.crop(bounds)
    detail = ops.difference(part, ops.offset(part, 1, 0)).getbbox()
    if detail:
        bounds = (bounds[0], bounds[1] + detail[1], bounds[2], bounds[1] + detail[3])
    extents = [bounds, *boxes.values()]
    return (
        max(0, min(b[0] for b in extents) - 6),
        max(0, min(b[1] for b in extents) - 10),
        min(width, max(b[2] for b in extents) + 6),
        min(height, max(b[3] for b in extents) + 6),
    )


def _swatches(image: Any, boxes: dict[str, Box], page: str) -> dict[str, list[int]]:
    """Require an array of similarly sized, unlabelled controls with flat interiors."""
    live = p.snapshot(page)
    swatches = {}
    dims = []
    for bid, (x0, t, r, b) in boxes.items():
        w, h = r - x0, b - t
        if p.label(live.get(bid, "")) or min(w, h) < 6 or not 0.6 <= w / h <= 1.6:
            continue
        if x0 < 0 or t < 0 or r > image.width or b > image.height:
            continue
        interior = image.crop((x0 + w // 4, t + h // 4, r - w // 4, b - h // 4))
        colors = interior.getcolors(2)
        if not colors or len(colors) != 1:
            continue
        swatches[bid] = list(colors[0][1])
        dims.extend((w, h))
    if len(swatches) < 2 or len({tuple(c) for c in swatches.values()}) < 2:
        return {}
    return swatches if min(dims) >= 0.7 * max(dims) else {}


def _tiles(image: Any) -> list[list[int]]:
    """Detect a single family of repeated solid, coloured square interiors.

    Count only congruent components, not text, outlines, or unequal chart bars.
    Return source pixel rectangles so the count can be independently inspected.
    """
    colors = image.getcolors(4096)
    if not colors or image.width * image.height > 500_000:
        return []
    # Ignore grey type and thin antialiasing fragments. Bound CPU on busy pages.
    candidates = {
        c for n, c in colors if max(c) - min(c) >= 32 and 50 <= n <= image.width * image.height // 3
    }
    if not candidates or len(candidates) > 16:
        return []
    pixels = image.load()
    squares = []
    families = set()
    for y in range(image.height):
        for x in range(image.width):
            c = pixels[x, y]
            if (
                c not in candidates
                or (x and pixels[x - 1, y] == c)
                or (y and pixels[x, y - 1] == c)
            ):
                continue
            right, bottom = x + 1, y + 1
            while right < image.width and pixels[right, y] == c:
                right += 1
            while bottom < image.height and pixels[x, bottom] == c:
                bottom += 1
            w, h = right - x, bottom - y
            if min(w, h) < 5 or abs(w - h) > 1:
                continue
            if not image.crop((x, y, right, bottom)).getcolors(1):
                continue
            squares.append([x, y, right, bottom])
            families.add((c, w, h))
            if len(families) > 1 or len(squares) > 64:
                return []
    return squares if len(squares) >= 2 else []


def _tags(
    patch: Any, targets: dict[str, Box], centres: dict[str, list[int]]
) -> dict[str, list[int]]:
    """Place IDs beside the target, never over another control or its own centre."""
    draw = importlib.import_module("PIL.ImageDraw").Draw(patch)
    font = importlib.import_module("PIL.ImageFont").load_default(size=13)
    placed: dict[str, list[int]] = {}
    occupied = list(targets.values())
    for bid, (_, top, _, bottom) in targets.items():
        x = centres[bid][0]
        w, h = math.ceil(draw.textlength(bid, font=font)) + 6, 17
        left = min(max(x - w // 2, 0), patch.width - w)
        if left < 0:
            continue
        for y in (top - h - 1, bottom + 1):
            if y < 0 or y + h > patch.height:
                continue
            if any(left < r and left + w > x0 and y < b and y + h > t for x0, t, r, b in occupied):
                continue
            rect = (left, y, left + w - 1, y + h - 1)
            draw.rectangle(rect, fill="#13233f")
            draw.text((left + 3, y + 1), bid, font=font, fill="white")
            placed[bid] = list(rect)
            occupied.append(rect)
            break
    return placed


def frame(obs: dict, ids: list[str], page: str = "") -> tuple[bytes, dict]:
    """Use the screenshot and rendered control bounds, never task internals."""
    lib = importlib.import_module("PIL.Image")
    data = obs["screenshot"]
    image = (data if isinstance(data, lib.Image) else lib.fromarray(data)).convert("RGB")
    width, height = image.size
    if not 0 < width * height <= 2_000_000:
        raise ValueError("unexpected viewport")
    boxes = _controls(obs["extra_element_properties"], ids, page, width, height)
    crop = _crop(image, boxes)
    region = image.crop(crop)
    scale = min(2.5, 768 / max(region.size))
    size = (max(1, round(region.width * scale)), max(1, round(region.height * scale)))
    patch = region.resize(size, lib.Resampling.LANCZOS)
    sx, sy = patch.width / region.width, patch.height / region.height
    viewport, points, scaled = {}, {}, {}
    for bid, (x0, t, r, b) in boxes.items():
        x, y = (x0 + r) / 2, (t + b) / 2
        viewport[bid] = [x, y]
        points[bid] = [
            max(0, min(size[0] - 1, round((x - crop[0]) * sx))),
            max(0, min(size[1] - 1, round((y - crop[1]) * sy))),
        ]
        scaled[bid] = (
            round((x0 - crop[0]) * sx),
            round((t - crop[1]) * sy),
            round((r - crop[0]) * sx),
            round((b - crop[1]) * sy),
        )
    geo = {
        "image_wh": list(size),
        "centres_xy": points,
        "viewport_wh": list(image.size),
        "viewport_xy": viewport,
        "crop_xyxy": list(crop),
        "scale_xy": [sx, sy],
        "id_tags": _tags(patch, scaled, points),
        "swatches_rgb": _swatches(image, boxes, page),
        "repeated_tiles": _tiles(image),
    }
    buf = io.BytesIO()
    patch.save(buf, format="PNG")
    return buf.getvalue(), geo


def _matches(goal: str, swatches: dict[str, list[int]]) -> list[str]:
    if not swatches or re.search(r"\b(?:except|avoid|not|other than|exclude)\b", goal, re.I):
        return []
    color = importlib.import_module("PIL.ImageColor")
    names = set(re.findall(r"[a-z]+", goal.casefold())).intersection(color.colormap)
    if len(names) != 1:
        return []
    rgb = color.getrgb(names.pop())
    shades = bool(re.search(r"\b(?:shades?|tones?|tints?)\b", goal, re.I))
    if not shades:
        hits = [k for k, v in swatches.items() if math.dist(v, rgb) < 10]
        return hits if len(hits) == 1 else []
    hue, sat, _ = colorsys.rgb_to_hsv(*rgb)
    if sat < 0.1:
        return []
    result = []
    for k, v in swatches.items():
        h, s, _ = colorsys.rgb_to_hsv(*v)
        if s > 0.05 and min(abs(h - hue), 1 - abs(h - hue)) < 0.04:
            result.append(k)
    return sorted(result, key=int)


def ground(goal: str, page: str, geometry: dict, reply: str) -> dict:
    """Preserve the VLM response separately. Resolve conflicting advice from observations."""
    hint = Perception.model_validate_json(reply).model_dump()
    visible = geometry["centres_xy"]
    if hint["target"] and hint["target"] not in visible:
        raise ValueError("unbound visual target")
    live = p.snapshot(page)
    if not set(geometry["swatches_rgb"]) <= set(visible) <= set(live):
        raise ValueError("visual evidence not bound to current controls")
    names = {k: p.label(v).strip().casefold() for k, v in live.items() if k in visible}
    answer = hint["answer"].strip().casefold()
    matching = [k for k, text in names.items() if text and text == answer]
    if len(matching) == 1:
        hint["target"] = hint["label_match"] = matching[0]
    elif answer and (
        len(matching) > 1 or (answer.isdecimal() and names.get(hint["target"], "").isdecimal())
    ):
        hint["target"] = ""
    pixels = _matches(goal, geometry["swatches_rgb"])
    if pixels:
        hint.update(
            pixel_targets=pixels,
            target=pixels[0],
            answer="",
            observation="Matching solid colour samples at these visible control IDs.",
        )
        hint.pop("label_match", None)
    blocks = geometry["repeated_tiles"]
    if (
        blocks
        and not pixels
        and not set(re.findall(r"[a-z]+", goal.casefold())).intersection(
            importlib.import_module("PIL.ImageColor").colormap
        )
        and re.search(r"\b(?:blocks?|tiles?|cubes?|squares?)\b", goal, re.I)
        and re.search(r"\b(?:total|how many|number of|sum|count)\b", goal, re.I)
        and not re.search(r"\b(?:except|only|minus|not|excluding)\b", goal, re.I)
    ):
        hint.update(
            pixel_count=len(blocks),
            answer=str(len(blocks)),
            target="",
            observation="Count of equal-size solid square interiors in the screenshot.",
        )
        hint.pop("label_match", None)
    return hint


def perceive(
    model: str,
    goal: str,
    page: str,
    png: bytes,
    geometry: dict,
    ids: list[str],
    folder: Path,
    entry: dict,
) -> str | None:
    points = geometry["centres_xy"]
    live = p.snapshot(page)
    allowed = [k for k in points if k in ids and k in live]
    if len(allowed) != len(points):
        raise ValueError("visual references must come from the current page")
    entry["visual_geometry"] = geometry
    # Only transformed coordinates go to the VLM to avoid mixing coordinate spaces.
    visual = {
        "image_wh": geometry["image_wh"],
        "centres_xy": points,
        "legend": "Navy tags with white numbers are control IDs, not part of the task or answer.",
    }
    raw = vision28.perceive(model, goal, page, png, visual, allowed, folder, entry)
    if raw is None:
        return None
    hint = ground(goal, page, geometry, raw)
    entry["visual_hint"] = hint
    return trace.canonical_json(hint)
