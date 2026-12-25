"""Model-selectable browser tools with observed preconditions and readback.

Only goal and projected accessibility text enter the controller. Each option is
bound to one observation and emits at most one browser command. The engine never
scores an episode. A caller must use a fresh instance at each reset.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import datetime

from evals.miniwob import agent30, planner26, replay31, tools31
from evals.miniwob import planner27 as ax

_COMMIT = {"submit", "done", "confirm", "save", "send", "finish", "ok", "apply"}
_ABSTAIN = re.compile(r"\b(?:avoid|never|except|not|without|unless)\b", re.I)
_ROW = re.compile(r"^\[(\d+)\] (.*)$")
_FOCUS = re.compile(r", focused(?:=True)?(?=,|$)", re.M)


def _semantic(page: str) -> str:
    """Ignore regenerated IDs and focus while preserving labels, values and order."""
    return re.sub(r"^\[\d+\] ", "", _FOCUS.sub("", page), flags=re.M)


def _labels(page: str) -> dict[str, str]:
    """A list item may own a marker or icon before its first accessible text."""
    result = {}
    lines = page.splitlines()
    for n, line in enumerate(lines):
        if m := _ROW.match(line):
            name = ax.label(m[2])
            if not name and ax.role(m[2]) in {"generic", "listitem", "labeltext", "menuitem"}:
                for child in lines[n + 1 : n + 5]:
                    if child.startswith("StaticText "):
                        name = ax.label(child)
                        break
                    if not re.match(r"^(?:\[\d+\] )?(?:image|ListMarker) ", child):
                        break
            result[m[1]] = name
    return result


def _value(line: str) -> str:
    value = planner26.value(line)
    if value is not None:
        return value
    number = re.search(r" value=(-?\d+(?:\.\d+)?)(?:,|$)", ax.QUOTED.sub("", line))
    return number[1] if number else ""


@dataclass(frozen=True)
class _Tool:
    verb: str
    target: str
    description: str
    argument: str | None = ""  # None denotes a manually supplied value.
    checked: bool | None = None

    def describe(self) -> str:
        suffix = " (supply text)" if self.argument is None else ""
        return f"{self.verb} [{self.target}] {self.description[:104]}{suffix}"


def _picker(goal: str, page: str, live: dict, clicks: list[str]) -> list[_Tool] | None:
    """Use the displayed month and year to choose a direction, including year wrap."""
    raw = re.findall(r"\b\d{1,2}/\d{1,2}/\d{4}\b", goal)
    if len(raw) != 1 or _ABSTAIN.search(goal):
        return None
    try:
        date = datetime.strptime(raw[0], "%m/%d/%Y")
    except ValueError:
        return None
    inputs = [k for k, v in live.items() if ax.role(v) in ax.INPUTS and "readonly=True" in v]
    if len(inputs) != 1:
        return None
    key = inputs[0]
    if _value(live[key]) in {raw[0], date.strftime("%m/%d/%Y")}:
        return None
    visible = " ".join(ax.label(v) for v in page.splitlines() if v.startswith("StaticText "))
    months = "|".join(calendar.month_name[1:])
    caption = re.findall(rf"\b({months})\s+(\d{{4}})\b", visible)
    if not caption:
        if key in clicks:
            return [_Tool("click", key, f"open date picker for {raw[0]}")]
        return None
    if len(caption) != 1:
        return None
    month, year = caption[0]
    delta = 12 * (date.year - int(year)) + date.month - list(calendar.month_name).index(month)
    targets = {"prev", "previous"} if delta < 0 else {"next"} if delta else {str(date.day)}
    for role in ("link", "button", "cell", "gridcell"):
        keys = [
            k for k in clicks if ax.role(live[k]) == role and ax.label(live[k]).lower() in targets
        ]
        if keys:
            return [
                _Tool("click", k, f"{ax.label(live[k])} in {month} {year}, goal {raw[0]}")
                for k in keys
            ]
    # A day may be below the viewport. Never pick a different day or submit.
    return []


def _complete(goal, live, names, scope):
    """Probe an explicit prefix and choose a visible match, preserving punctuation."""
    match = re.search(r'starts? with "([^"]+)" and ends? with "([^"]+)"', goal, re.I)
    if not match or _ABSTAIN.search(goal) or len(scope.get("fill", [])) != 1:
        return None
    (target,) = scope["fill"]

    def matches(v):
        return v.startswith(match[1]) and v.endswith(match[2])

    exact = [
        _Tool("click", k, "suggestion " + names[k])
        for k in scope.get("click", [])
        if ax.role(live[k]) in {"listitem", "menuitem", "option"} and matches(names[k])
    ]
    if exact:
        return exact
    current = _value(live[target])
    if not current:
        return [_Tool("fill", target, f"search prefix {match[1]!r}", match[1])]
    if not matches(current):
        return [_Tool("fill", target, "refine prefix to match both conditions", None)]
    return None


def _requested(goal, name):
    return bool(name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", goal, re.I))


def _menu(page: str, key: str) -> tuple[list[str], list[str]]:
    """Keep the available names and selection local to a single displayed menu."""
    enabled, selected = [], []
    rows = iter(page.splitlines())
    next(row for row in rows if row.startswith(f"[{key}] "))
    for row in rows:
        item = _ROW.sub(r"\2", row)
        if ax.role(item) in {"menulistpopup", "group", "statictext"}:
            continue
        if ax.role(item) != "option":
            break
        name = ax.label(item)
        attrs = tools31._attributes(item)
        if name and not attrs & {"disabled", "hidden", "ignored"}:
            enabled.append(name)
            if "selected" in attrs:
                selected.append(name)
    return enabled, selected


def _menu_goal(goal: str, enabled: list[str]) -> str | None:
    if _ABSTAIN.search(goal):
        return None
    # Match a complete label before the preposition, including units and spaces.
    match = re.search(
        r"\b(?:select|choose|pick)\s+(.+?)\s+from (?:the )?"
        r"(?:(?:scroll|drop[- ]?down) )?(?:list|menu|dropdown|drop-down)\b",
        goal,
        re.I,
    )
    if match:
        matches = [v for v in enabled if v.casefold() == match[1].strip('"').casefold()]
        if len(matches) == 1:
            return matches[0]
    return None


def _recipient(goal: str) -> str | None:
    """Only bind explicitly named single recipients in a forwarding request."""
    if _ABSTAIN.search(goal):
        return None
    patterns = (
        r"\bforward\b.*?\bto ([\w@+-]+(?:\.[\w@+-]+)*)[.]?$",
        r"\bsend to ([\w@+-]+(?:\.[\w@+-]+)*) the (?:email|message)\b",
    )
    for pattern in patterns:
        if m := re.search(pattern, goal, re.I):
            return m[1]
    return None


def _checked(line: str) -> bool | None:
    line = re.sub(r"^[^ ]+ " + ax.QUOTED.pattern, "", line)
    hit = re.search(r", checked='?(true|false)'?(?:,|$)", line, re.I)
    return hit[1].lower() == "true" if hit else None


@dataclass
class Hybrid:
    """Disable binding to let the model type previous-page values from the same memory."""

    binding: bool = True
    progress: bool = True
    ledger: agent30.Ledger = field(default_factory=lambda: agent30.Ledger(True))
    recent: list[str] = field(default_factory=list)
    feedback: str = ""
    visited: set[str] = field(default_factory=set)
    tried: set[tuple] = field(default_factory=set)
    page: str = ""
    offers: dict[str, _Tool] = field(default_factory=dict)
    pending: tuple[str, _Tool, str] | None = None

    def _form(self, goal, live, names, scope, hints):
        facts = ax.infer(goal, self.page)
        hints.extend(facts.hints[:2])
        normalized = agent30.clean(goal)
        required, optional = [], []
        blocked = False
        for verb in ("fill", "select_option"):
            for key in scope.get(verb, []):
                if key in facts.sources:
                    continue
                label = names[key] or facts.labels.get(key, "")
                name = agent30.clean(label)
                expected = facts.values.get(key)
                origin = ""
                selected = []
                if verb == "select_option":
                    enabled, selected = _menu(self.page, key)
                    if len(scope[verb]) == 1:
                        expected = _menu_goal(goal, enabled) or expected
                    if expected and enabled and expected not in enabled:
                        hints.append("Requested option is unavailable.")
                        blocked = True
                        continue
                elif name in {"to", "recipient"}:
                    expected = _recipient(goal) or expected
                mentioned = _requested(normalized, name)
                if self.binding and mentioned and name in self.ledger.conflicts:
                    hints.append(f"Conflicting source values for {label}. No automatic copy.")
                    blocked = True
                    continue
                prior = self.ledger.facts.get(name)
                if (
                    expected is None
                    and mentioned
                    and prior
                    and prior[1] <= len(self.recent)
                    and not _ABSTAIN.search(goal)
                ):
                    expected, step = prior
                    origin = f" from observation {step}"
                current = selected[0] if len(selected) == 1 else _value(live[key])
                if expected is not None:
                    if current == expected or (current and origin and not self.binding):
                        continue
                    if origin and not self.binding:
                        required.append(_Tool(verb, key, f"{label}{origin}", None))
                    else:
                        required.append(
                            _Tool(verb, key, f"{label} = {expected!r}{origin}", expected)
                        )
                elif (
                    not current
                    or verb == "select_option"
                    or re.search(r"\b(change|edit|replace|guess|rewrite)\b", goal, re.I)
                ):
                    optional.append(_Tool(verb, key, f"{ax.role(live[key])} {label!r}", None))

        for key in scope.get("click", []):
            line = live[key]
            if ax.role(line) not in ax.CHOICES:
                continue
            wanted = facts.checked.get(key)
            label = names[key]
            if wanted is None and label and not _ABSTAIN.search(goal):
                match = re.search(
                    r"""\b(uncheck|untick|disable|check|tick|enable|select|mark)\s+(?:the )?["']?"""
                    + re.escape(label)
                    + r"(?!\w)",
                    goal,
                    re.I,
                )
                if match:
                    # "Check Read later" does not also instruct us to check "Read".
                    follows = goal[match.end() :].casefold()
                    longer = any(
                        len(names[other]) > len(label)
                        and names[other].casefold().startswith(label.casefold())
                        and follows.startswith(names[other][len(label) :].casefold())
                        for other in scope.get("click", [])
                        if ax.role(live[other]) in ax.CHOICES
                    )
                    if longer:
                        continue
                    wanted = match[1].lower() not in {"uncheck", "untick", "disable"}
            if wanted is not None:
                if _checked(line) != wanted and (wanted or ax.role(line) != "radio"):
                    required.append(
                        _Tool("click", key, f"set {label} checked={wanted}", checked=wanted)
                    )
                continue
            optional.append(
                _Tool("click", key, f"{ax.role(line)} {label} checked={_checked(line)}")
            )
        return required, optional, blocked

    def _choices(self, goal, hints):
        live = planner26.controls(self.page)
        names = _labels(self.page)
        scope = tools31.options(self.page)
        clicks = scope.get("click", [])
        date = _picker(goal, self.page, live, clicks)
        if date is not None:
            return date
        suggestions = _complete(goal, live, names, scope)
        if suggestions is not None:
            return suggestions
        required, options, blocked = self._form(goal, live, names, scope, hints)
        if required or blocked:
            return required

        buttons = {names[k].lower() for k in clicks if ax.role(live[k]) == "button"}
        tabs = [k for k in clicks if ax.role(live[k]) in {"tab", "treeitem", "disclosuretriangle"}]
        for k in tabs:
            if "expanded=True" in live[k]:
                self.visited.add(names[k])
        if re.search(r"\b(find|locate|look for)\b", goal, re.I) and tabs:
            narrow = ax.narrow_search(
                goal, self.page, {(k, names[k]) for k in tabs if names[k] in self.visited}
            )
            if narrow:
                return [_Tool("click", k, names[k]) for k in clicks if k in narrow]
        for k in clicks:
            role, name = ax.role(live[k]), names[k]
            if (
                role in ax.CHOICES
                or k in scope.get("fill", [])
                or k in scope.get("select_option", [])
            ):
                continue
            if role in {"labeltext", "tablist", "list"} and len(clicks) > 1:
                continue
            if k in tabs and self.progress:
                if "expanded=True" in live[k] and not re.search(
                    r"\b(close|collapse|hide)\b", goal, re.I
                ):
                    continue
                if name.lower() in buttons & _COMMIT and "tab" not in goal.lower():
                    continue
            if "readonly=True" in live[k] and _value(live[k]):
                continue
            options.append(_Tool("click", k, f"{role} {name!r}"))
        for verb, pattern in (
            ("focus", r"\bfocus\b"),
            ("hover", r"\b(hover|mouse over)\b"),
            ("dblclick", r"\bdouble[ -]?click\b"),
        ):
            if re.search(pattern, goal, re.I):
                options.extend(_Tool(verb, k, names[k]) for k in scope.get(verb, []))
        for key in tools31.KEYS:
            if _requested(goal, key) and re.search(r"\b(?:press|key|hit)\b", goal, re.I):
                options.extend(
                    _Tool("press", k, f"{key} on {names[k]}", key) for k in scope.get("press", [])
                )
        return options

    def _identity(self, tool: _Tool, arg: str):
        # Position disambiguates identical labels after remounting with new IDs.
        pos = list(planner26.controls(self.page)).index(tool.target)
        return _semantic(self.page), pos, tool.verb, arg

    def prepare(self, goal: str, page: str) -> dict:
        if self.pending:
            raise ValueError("observe the previous action before preparing another")
        self.page = page
        self.ledger.observe(page, len(self.recent) + 1)
        hints: list[str] = []
        active = [
            tool
            for tool in self._choices(goal, hints)
            if not self.progress
            or tool.argument is None
            or self._identity(tool, tool.argument) not in self.tried
        ]
        self.offers = {str(i): t for i, t in enumerate(active, 1)}
        return dict(
            options={k: t.describe() for k, t in self.offers.items()},
            memory=self.ledger.read(),
            feedback=self.feedback,
            recent=self.recent[-4:],
            hints=hints,
        )

    def decide(self, key: str, text: str = "") -> str:
        if not isinstance(key, str) or not isinstance(text, str):
            raise ValueError("expected string choice and argument")
        if self.pending or key not in self.offers:
            raise ValueError("unavailable proposal")
        tool = self.offers[key]
        arg = text if tool.argument is None else tool.argument
        if tool.argument is None and not arg:
            raise ValueError("expected text")
        cmd = tools31.command(self.page, tool.verb, tool.target, arg)
        replay31.check_command(cmd, self.page, "hybrid32")
        token = self._identity(tool, arg)
        if self.progress and token in self.tried:
            self.feedback = "Repeated action on an equivalent screen. Revise the value or target."
            raise ValueError("repeated action")
        self.pending = cmd, tool, arg
        return cmd

    def observe(self, command: str, after_page: str, error: bool) -> str:
        if not self.pending or self.pending[0] != command:
            raise ValueError("dispatch mismatch")
        _, tool, arg = self.pending
        self.pending = None
        self.offers = {}
        self.tried.add(self._identity(tool, arg))
        row = planner26.controls(after_page).get(tool.target, "")
        if error:
            status = "browser error, replan"
        elif tool.verb in {"fill", "select_option"}:
            actual = _value(row)
            if row and tool.verb == "select_option":
                _, selected = _menu(after_page, tool.target)
                if len(selected) == 1:
                    actual = selected[0]
            status = "confirmed readback" if row and actual == arg else "readback mismatch, replan"
        elif tool.checked is not None:
            status = (
                "confirmed toggle" if _checked(row) == tool.checked else "toggle mismatch, replan"
            )
        elif _semantic(self.page) == _semantic(after_page):
            status = "unchanged screen, replan"
        else:
            status = "screen changed"
        self.feedback = f"{command[:120]}: {status}"
        self.recent.append(self.feedback)
        return self.feedback
