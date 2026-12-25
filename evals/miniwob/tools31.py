"""Goal-independent browser tools scoped to the current accessibility snapshot."""

from __future__ import annotations

import math
import re

from evals.miniwob import planner27 as ax

KEYS = ("Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "End", "Home")
_INPUTS = ax.INPUTS | {"inputtime", "datetime", "datetime-local"}
_CLICK = {
    "button",
    "link",
    "checkbox",
    "radio",
    "switch",
    "tab",
    "treeitem",
    "disclosuretriangle",
    "menuitem",
    "menuitemcheckbox",
    "menuitemradio",
    "togglebutton",
    "popupbutton",
    "summary",
    "listitem",
    "gridcell",
}
_EDIT = {"label", "labeltext", "cell", "listitem", "gridcell"}
_SCROLL = {"listbox", "tree", "grid", "region", "scrollbar"}
_ROW = re.compile(r"^\[([0-9]{1,8})\] (.+)$", re.MULTILINE)


def visible_page(page: str, obs: dict) -> str:
    """Keep contextual text and option names but remove non-visible action handles."""
    extra = obs.get("extra_element_properties", {})
    shape = getattr(obs.get("screenshot"), "shape", ())

    def visible(bid: str) -> bool:
        info = extra.get(bid, {})
        visibility = info.get("visibility")
        if not isinstance(visibility, (float, int)) or not 0.5 <= visibility <= 1:
            return False
        box = info.get("bbox")
        if box is None:
            return True
        if len(box) != 4 or not all(math.isfinite(v) for v in box):
            return False
        x, y, w, h = box
        if w <= 0 or h <= 0:
            return False
        return len(shape) < 2 or (0 <= x + w / 2 < shape[1] and 0 <= y + h / 2 < shape[0])

    # BrowserGym omits readonly and multiline from its text projection. Restore
    # these AX flags only, scoped to the same role and ID as the displayed row.
    tree = obs.get("axtree_object")
    flags = {}
    if isinstance(tree, dict):
        for node in tree.get("nodes", ()):
            key = (node.get("browsergym_id"), node.get("role", {}).get("value", "").lower())
            flags[key] = [
                prop["name"]
                for prop in node.get("properties", ())
                if prop.get("name") in {"readonly", "multiline"}
                and prop.get("value", {}).get("value") is True
            ]

    def render(m: re.Match) -> str:
        if not visible(m[1]):
            return m[2]
        attrs = _attributes(m[2])
        return m[0] + "".join(
            f", {name}=True" for name in flags.get((m[1], ax.role(m[2])), ()) if name not in attrs
        )

    return _ROW.sub(render, page)


def _attributes(line: str) -> set[str]:
    """Ignore attribute-like text inside quoted names or field values."""
    attrs = ax.QUOTED.sub("", line).lower().split(", ")[1:]
    return {attr.removesuffix("=true") for attr in attrs}


def options(page: str) -> dict[str, list[str]]:
    """Expose affordances of observed controls, without guessing task intent."""
    scope: dict[str, list[str]] = {}
    seen: set[str] = set()
    for bid, line in _ROW.findall(page):
        # The outer native picker owns its spinbuttons and popup button.
        if bid in seen:
            continue
        seen.add(bid)
        attrs = _attributes(line)
        role = ax.role(line)
        if attrs & {"hidden", "ignored", "disabled", "invisible", "visible=false"}:
            continue
        editable = "readonly" not in attrs
        clickable = role in _CLICK or bool(attrs & {"clickable", "expanded", "expanded=false"})
        if clickable:
            scope.setdefault("click", []).append(bid)
        if role in _INPUTS and editable:
            scope.setdefault("fill", []).append(bid)
        if role in ax.MENUS and editable:
            scope.setdefault("select_option", []).append(bid)
        if role in _INPUTS | ax.MENUS | {"slider", "treeitem", "tab"}:
            scope.setdefault("press", []).append(bid)
            scope.setdefault("focus", []).append(bid)
        if clickable or role in {"image", "svgroot", "canvas"}:
            scope.setdefault("hover", []).append(bid)
        if role in _EDIT or (role == "generic" and clickable):
            scope.setdefault("dblclick", []).append(bid)
        if role in _SCROLL or "multiline" in attrs:
            scope.setdefault("scroll_at", []).append(bid)
    return scope


def _check_option(page: str, target: str, text: str):
    """Constrain explicit option lists to the enabled labels of the current menu."""
    choices = []
    lines = iter(page.splitlines())
    next(line for line in lines if line.startswith(f"[{target}] "))
    for line in lines:
        item = _ROW.sub(r"\2", line)
        if ax.role(item) in {"menulistpopup", "group", "statictext"}:
            continue
        if ax.role(item) != "option":
            break
        choices.append(item)
    if not text or (
        choices
        and not any(
            ax.label(v) == text and not _attributes(v) & {"disabled", "hidden", "ignored"}
            for v in choices
        )
    ):
        raise ValueError("expected an enabled option label for this menu")


def command(page: str, action: str, target: str, text: str) -> str:
    """Validate against the current observation, then emit exactly one literal call."""
    if not all(type(x) is str for x in (action, target, text)):
        raise ValueError("expected string arguments")
    if target not in options(page).get(action, ()):
        raise ValueError("unavailable action or target")
    if len(text) > 160 or not text.isprintable():
        raise ValueError("invalid field text")
    if action == "scroll_at":
        # Snapshot IDs lack coordinates. Use a directed, target-bound page key.
        if text not in {"up", "down"}:
            raise ValueError("expected up or down")
        return f"press({target!r}, {'PageUp' if text == 'up' else 'PageDown'!r})"
    if action == "select_option":
        _check_option(page, target, text)
    if action == "press" and text not in KEYS:
        raise ValueError("unsupported key")
    if action in {"fill", "press", "select_option"}:
        return f"{action}({target!r}, {text!r})"
    if text:
        raise ValueError("unexpected text")
    return f"{action}({target!r})"
