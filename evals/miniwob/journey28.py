"""Two local, synthetic cross-document workflows. No MiniWoB scores or network access.

Chromium receives only the current screen. The reference stays in the host process.
The score compares submitted browser values and checkbox states with that reference.
"""

from __future__ import annotations

import ast
import importlib
import io
import random
import string
from dataclasses import dataclass
from html import escape
from typing import Any
from urllib.parse import quote

from evals.miniwob import policy, run

TASKS = ("journey-contact", "journey-stock")
GOALS = {
    "journey-contact": (
        "Remember Name, Team and City from the profile. Click Start, check Local and click "
        "Continue. Enter the three original values in their matching fields. Click Review, "
        "check Confirm and click Submit."
    ),
    "journey-stock": (
        "Remember Item, Lot and Bin from the inventory card. Click Reserve. Enter the original "
        "Item and click Allocate. Check Express and click Dispatch. Fill Lot and Bin with their "
        "original values. Click Preview, check Verified and click Submit."
    ),
}


@dataclass(frozen=True)
class Screen:
    title: str
    button: str
    fields: tuple[str, ...] = ()
    check: str = ""


def workflow(task: str, seed: int) -> tuple[dict[str, str], list[Screen]]:
    if task not in TASKS:
        raise ValueError("unknown local workflow")
    rng = random.Random(f"{task}/{seed}")
    contact = task == TASKS[0]
    keys = ["Name", "Team", "City"] if contact else ["Item", "Lot", "Bin"]
    values = {k: "".join(rng.choices(string.ascii_uppercase, k=4)) for k in keys}
    if contact:
        rng.shuffle(keys)
        screens = [
            Screen("Profile", "Start"),
            Screen("Choose directory", "Continue", check="Local"),
            Screen("Profile details", "Review", tuple(keys)),
            Screen("Review entry", "Submit", check="Confirm"),
        ]
    else:
        keys = keys[1:]
        rng.shuffle(keys)
        screens = [
            Screen("Inventory card", "Reserve"),
            Screen("Choose item", "Allocate", ("Item",)),
            Screen("Shipping", "Dispatch", check="Express"),
            Screen("Storage details", "Preview", tuple(keys)),
            Screen("Review shipment", "Submit", check="Verified"),
        ]
    return values, screens


def decode(command: str, ids: list[str]) -> policy.Action:
    """Accept only a canonical command emitted by a validated action, never evaluate code."""
    if not isinstance(command, str) or len(command) > 512:
        raise ValueError("invalid command length")
    try:
        node = ast.parse(command, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid command syntax") from exc
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.keywords:
        raise ValueError("expected an action")
    if not 1 <= len(node.args) <= 2 or not all(isinstance(x, ast.Constant) for x in node.args):
        raise ValueError("expected literal strings")
    args = [arg.value for arg in node.args if isinstance(arg, ast.Constant)]
    action = policy.Action.model_validate(
        {"action": node.func.id, "target": args[0], "text": args[1] if len(args) == 2 else ""}
    )
    if action.command(ids) != command:
        raise ValueError("command differs from canonical representation")
    return action


STYLE = """
body{font:18px system-ui;background:#f1f5f7;color:#173540;margin:0;padding:28px}
main{margin:auto;padding:22px;background:white;max-width:480px;border-top:5px solid #17746a}
h1{font-size:23px;margin:0 0 18px}p,label{display:block;margin:10px 0}
input,button{font:inherit;padding:7px 10px;border:1px solid #668087;border-radius:4px}
input[type=text]{width:220px;margin-left:12px}input[type=checkbox]{width:20px;height:20px}
button{margin-top:12px;background:#09665d;color:white;padding:9px 22px}
"""


def document(screen: Screen, values: dict[str, str], start: int) -> str:
    """Only source documents receive values. No hidden inputs, future pages, or scripts."""
    html = [
        "<!doctype html><html lang=en><meta charset=utf-8>",
        """<meta http-equiv="Content-Security-Policy" content="default-src 'none';
           style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">""",
        f"<style>{STYLE}</style><main><h1>{escape(screen.title)}</h1>",
    ]
    for key, value in values.items():
        html.append(f"<p>{escape(key)}: {escape(value)}</p>")
    bid = start
    for name in screen.fields:
        html.append(
            f"<label>{escape(name)}:<input type=text data-bid='{bid}' "
            f"aria-label='{escape(name)}' autocomplete=off></label>"
        )
        bid += 1
    if screen.check:
        html.append(
            f"<label><input type=checkbox data-bid='{bid}' "
            f"aria-label='{escape(screen.check)}'> {escape(screen.check)}</label>"
        )
        bid += 1
    html.append(f"<button data-bid='{bid}'>{escape(screen.button)}</button></main></html>")
    return "".join(html)


# Read public browser state in document order. Only this fixed script runs in the page.
READ = """() => Array.from(document.querySelectorAll('h1,p,input,button'), node => {
    const {x, y, width, height} = node.getBoundingClientRect();
    const kind = ({H1:'heading',P:'StaticText',BUTTON:'button'})[node.tagName]
        || (node.type === 'checkbox' ? 'checkbox' : 'textbox');
    return {bid:node.dataset.bid || '', role:kind, name:node.ariaLabel || node.innerText,
        value:node.value, checked:node.checked, focused:node===document.activeElement,
        bbox:[x,y,width,height]};
})"""


def flatten(tree: list[dict], **_: Any) -> str:
    lines = []
    for control in tree:
        role = control["role"]
        name = control["name"]
        if not control["bid"]:
            lines.append(f"{role} {name!r}")
            continue
        line = f"[{control['bid']}] {role} {name!r}"
        if role == "textbox":
            lines.append(f"StaticText {name + ':'!r}")
            if control["value"]:
                line += f" value={control['value']!r}"
        line += ", clickable"
        if control["focused"]:
            line += ", focused"
        if role == "checkbox":
            line += f", checked='{str(control['checked']).lower()}'"
        lines.append(line)
    return "\n".join(lines)


class Journey:
    def __init__(self, task: str):
        if task not in TASKS:
            raise ValueError("unknown local workflow")
        self.task = task
        self.done = True
        self.driver = importlib.import_module("playwright.sync_api").sync_playwright().start()
        try:
            self.browser = self.driver.chromium.launch(**run.chromium())
            self.page = self.browser.new_page(offline=True, viewport={"width": 580, "height": 440})
            self.page.set_default_timeout(4000)
        except BaseException:
            self.driver.stop()
            raise

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self.driver.stop()

    def _open(self) -> None:
        html = document(
            self.screens[self.index], self.values if self.index == 0 else {}, 10 * (1 + self.index)
        )
        self.page.goto("data:text/html;charset=utf-8," + quote(html))

    def _observe(self) -> dict:
        tree = self.page.evaluate(READ)
        self.live = {node["bid"]: node for node in tree if node["bid"]}
        extra = {
            bid: {"bbox": item["bbox"], "visibility": 1.0, "clickable": True}
            for bid, item in self.live.items()
        }
        png = self.page.screenshot()
        # Use the BrowserGym observation format when its optional packages are present.
        try:
            image = importlib.import_module("PIL.Image")
            numpy = importlib.import_module("numpy")
        except ImportError:
            screenshot = png
        else:
            screenshot = numpy.asarray(image.open(io.BytesIO(png)).convert("RGB"))
        return {
            "goal": GOALS[self.task],
            "axtree_object": tree,
            "extra_element_properties": extra,
            "screenshot": screenshot,
            "last_action_error": "",
        }

    def reset(self, *, seed: int) -> tuple[dict, dict]:
        self.values, self.screens = workflow(self.task, seed)
        self.index = 0
        self.done = False
        self.entries: dict[str, str] = {}
        self.checked: set[str] = set()
        self._open()
        return self._observe(), {}

    def step(self, command: str) -> tuple[dict, float, bool, bool, dict]:
        if self.done:
            raise ValueError("no active episode")
        act = decode(command, list(self.live))
        locator = self.page.locator(f"[data-bid='{act.target}']")
        role = self.live[act.target]["role"]
        if act.action == "fill" and role == "textbox":
            locator.fill(act.text)
        elif act.action == "focus":
            locator.focus()
        elif act.action == "click":
            locator.click()
        else:
            raise ValueError("action does not match control")
        raw = 0
        if role == "button" and act.action == "click":
            for item in self.page.evaluate(READ):
                if item["role"] == "textbox":
                    self.entries[item["name"]] = item["value"]
                if item["role"] == "checkbox" and item["checked"]:
                    self.checked.add(item["name"])
            self.index += 1
            if self.index < len(self.screens):
                self._open()
            else:
                self.done = True
                expected = {s.check for s in self.screens if s.check}
                raw = 1 if self.entries == self.values and self.checked == expected else -1
                self.page.goto("data:text/html,<p>Submission%20received</p>")
        return (
            self._observe(),
            float(raw == 1),
            self.done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": raw}},
        )


def make(task: str):
    return Journey(task), flatten
