"""Development follow-up for visible sliders, whole paragraphs and scroll surfaces."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

from PIL import Image

from evals.miniwob import interaction30, planner27


def boxes(obs: dict) -> dict:
    height, width = obs["screenshot"].shape[:2]
    result = {}
    for key, props in obs["extra_element_properties"].items():
        b = props.get("bbox")
        if (
            not b
            or len(b) != 4
            or (props.get("visibility") or 0) < 0.75
            or not all(math.isfinite(v) for v in b)
        ):
            continue
        x, y, w, h = b
        if w > 1 and h > 1 and x >= 0 and y >= 0 and x + w <= width and y + h <= height:
            result[key] = b
    return result


def action(command: str, description: str, kind: str, **facts) -> list[dict]:
    return [dict(description=description, commands=[command], evidence=dict(kind=kind, **facts))]


def submit(button: str, **facts) -> list[dict]:
    return action(
        f"click({button!r})", "Submit after the requested interaction.", "confirm", **facts
    )


def slider(page: str, goal: str, visible: dict, button: str, executed: Sequence[str]) -> list[dict]:
    targets = [int(n) for n in re.findall(r"(?<![\w.])-?\d{1,6}(?!\w|\.\d)", goal)]
    tracks = []
    for bid, value in re.findall(
        r"(?m)^\[(\d+)\] generic, clickable\n(?:\[\d+\] generic, focused\n)?StaticText '(-?\d+)'",
        page,
    ):
        if bid not in visible:
            return []
        x, y, w, h = visible[bid]
        if w < 4 * h:
            return []
        handles = [
            u + sw / 2
            for u, v, sw, sh in visible.values()
            if h * 0.75 <= sw <= h * 2
            and abs(sw - sh) < 3
            and x <= u + sw / 2 <= x + w
            and abs(v + sh / 2 - y - h / 2) < 2
        ]
        if len(handles) != 1:
            return []
        tracks.append((bid, int(value), x, w, round(y + h / 2), handles[0]))
    if not tracks or len(targets) != len(tracks):
        return []
    for i, ((bid, shown, x, w, y, thumb), target) in enumerate(zip(tracks, targets, strict=True)):
        if target == shown:
            continue
        # Estimate a shared zero-based linear scale from visible peer handles.
        # Verify the result at every step. If the scale is unknown or inaccurate,
        # shrink the search interval using the observed direction of each drag.
        estimates = [
            (u - left) / value / w0
            for _, value, left, w0, _, u in tracks
            if value > 0 and u - left > 2
        ]
        low, high = math.ceil(x + 1), math.floor(x + w - 1)
        history = []
        for cmd in executed:
            m = re.fullmatch(r"mouse_drag_and_drop\((\d+), (\d+), (\d+), (\d+)\)", cmd)
            if m and int(m[2]) == int(m[4]) == y:
                history.append(int(m[3]))
        prior = history[1:] + [high + 1 if shown < target else low - 1] if history else []
        for old, nxt in zip(history, prior, strict=True):
            if nxt > old:
                low = max(low, old + 1)
            else:
                high = min(high, old - 1)
        if shown < target:
            low = max(low, round(thumb) + 1)
        else:
            high = min(high, round(thumb) - 1)
        if high < low:
            return []
        end = (low + high) // 2
        if not history and estimates and target >= 0:
            estimate = min(estimates)
            end = max(low, min(high, round(x + w * estimate * target)))
        cmd = f"mouse_drag_and_drop({round(thumb)}, {y}, {end}, {y})"
        return action(
            cmd,
            f"Adjust slider {i + 1} from {shown} toward {target}.",
            "range",
            bid=bid,
            value=shown,
            target=target,
            interval=[low, high],
            thumb=thumb,
        )
    return submit(button, values=targets)


def highlight(
    obs: dict, page: str, visible: dict, button: str, executed: Sequence[str]
) -> list[dict]:
    if len(re.findall(r"(?m)^StaticText ", page)) != 1:
        return []
    _, top, _, h = visible[button]
    # A visible text block below the button has no AX target ID. Its box supplies
    # clipping limits only. Measure glyphs from the actual pixels inside the box.
    blocks = [b for b in visible.values() if b[1] >= top + h and b[2] > b[3] and b[3] >= 8]
    if len(blocks) != 1:
        return []
    x, y, w, height = blocks[0]
    rect = (math.floor(x), math.floor(y), math.floor(x + w), math.floor(y + height))
    image = Image.fromarray(obs["screenshot"]).convert("RGB").crop(rect)
    if any(cmd.startswith("mouse_drag_and_drop(") for cmd in executed):
        pixels = image.tobytes()
        blue = sum(
            b > r + 75 and b > g + 45
            for r, g, b in zip(pixels[::3], pixels[1::3], pixels[2::3], strict=True)
        )
        if blue > image.width * 2:
            return submit(button, highlight_pixels=blue)
        return []
    ink = image.convert("L").point([255] * 150 + [0] * 106).getbbox()
    if not ink:
        return []
    left = max(0, rect[0] + ink[0] - 3)
    top = rect[1] + ink[1]
    bottom = rect[1] + ink[3]
    right = min(rect[2], rect[0] + ink[2] + 4)
    cmd = f"mouse_drag_and_drop({left}, {top}, {right}, {bottom})"
    return action(cmd, "Drag across the entire visible paragraph.", "highlight", region=list(rect))


def candidates(obs: dict, page: str, goal: str, executed: Sequence[str] = ()) -> list[dict]:
    """Return one next step. Never submit an unmatched slider value."""
    text = goal.casefold()
    if re.search(r"\b(?:not|avoid|never|except)\b", text) or "submit" not in text:
        return []
    sliders = bool(re.search(r"\bsliders?\b", text))
    select = "highlight" in text and "paragraph" in text
    scroll = "scroll" in text and bool(re.search(r"\b(?:bottom|top)\b", text))
    if not (sliders or select or scroll):
        return []
    visible = boxes(obs)
    buttons = [
        k
        for k, v in planner27.snapshot(page).items()
        if k in visible
        and planner27.role(v) == "button"
        and planner27.label(v).casefold() == "submit"
        and "disabled=True" not in v
    ]
    if len(buttons) != 1:
        return []
    button = buttons[0]
    if sliders:
        return slider(page, goal, visible, button, executed)
    if select:
        return highlight(obs, page, visible, button, executed)
    controls = interaction30.visible(obs)
    areas = [v for v in controls if v.role == "textbox" and v.attrs.get("multiline")]
    if len(areas) != 1 or any(
        c.role in {"textbox", "searchbox"} and c != areas[0] for c in controls
    ):
        return []
    target = areas[0]
    x, y = target.point
    delta = -16000 if "top" in text else 16000
    command = f"scroll_at({x}, {y}, 0, {delta})"
    if command in executed:
        return submit(button, scrolled=target.bid)
    return action(
        command, "Scroll the text area to the requested endpoint.", "wheel", bid=target.bid
    )
