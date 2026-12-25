"""Diagnostic controller with explicit state changes and a role-aware commit guard."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import planner26, planner27, planner29, run, tools31
from evals.miniwob import planner31 as base


def literals(goal):
    dates = []
    for raw in re.findall(r"\b\d{1,2}/\d{1,2}/\d{4}\b", goal):
        try:
            dates.append(datetime.strptime(raw, "%m/%d/%Y"))
        except ValueError:
            pass
    return dates


def names(page):
    """Read an unnamed container with the adjacent visible child label."""
    labels = {}
    parts = page.splitlines()
    for index, line in enumerate(parts):
        m = re.match(r"\[(\d+)\] (.*)", line)
        if not m:
            continue
        name = planner27.label(m[2])
        if not name and planner27.role(m[2]) == "generic":
            for after in parts[index + 1 : index + 4]:
                if after.startswith("StaticText "):
                    name = planner27.label(after)
                    break
                if "image ''" not in after:
                    break
        labels[m[1]] = f"{planner27.role(m[2])} {name}"[:90]
    return labels


@dataclass
class Progress(base.Planner):
    confirmed: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)

    def scope(self, page: str, goal: str = ""):
        scope = super().scope(page, goal)
        controls = planner26.controls(page)
        buttons = {
            planner27.label(line).lower()
            for k, line in controls.items()
            if k in scope.get("click", ()) and planner27.role(line) == "button"
        }
        hide = set()
        self.constraints = []
        dates = literals(goal)
        if len(dates) == 1:
            expected = dates[0].strftime("%m/%d/%Y")
            self.constraints.append("Required date: " + dates[0].strftime("%B %d, %Y"))
            if expected not in page:
                self.constraints.append("Not yet confirmed. Use month navigation before the day.")
                hide.update(
                    k
                    for k, v in controls.items()
                    if planner27.role(v) == "button"
                    and planner27.label(v).lower() in {"submit", "done", "confirm", "save"}
                )
        for k, line in controls.items():
            if planner27.role(line) not in {"tab", "treeitem", "disclosuretriangle"}:
                continue
            label = planner27.label(line).lower()
            if (
                "expanded=True" in line
                and re.search(r"\b(expand|open|show)\b", goal, re.I)
                and not re.search(r"\b(collapse|close|hide)\b", goal, re.I)
            ):
                hide.add(k)
                self.constraints.append(f"Already expanded [{k}]. Do not reverse this step.")
            if (
                label in buttons
                and label in {"submit", "done", "confirm", "save"}
                and "tab" not in goal.lower()
            ):
                hide.add(k)
        actions = {}
        for verb, ids in scope.items():
            valid = [k for k in ids if k not in hide]
            if verb in ("hover", "dblclick", "focus", "press", "scroll_at") and not re.search(
                r"\b(hover|double|focus|keyboard|type|scroll|enter|press|key)\b", goal, re.I
            ):
                continue
            if valid:
                actions[verb] = valid
        return actions or scope

    def observe(self, page, after, error, command, choice):
        change = super().observe(page, after, error, command, choice)
        if change.startswith("changed") and not error:
            target = choice.tool.partition(":")[2]
            self.confirmed.append(f"{choice.tool} {names(page).get(target, '')} => {change[:110]}")
            # New affordances invalidate any pending target assumptions.
            if planner26.controls(page).keys() != planner26.controls(after).keys():
                self.revise = True
        return change

    def request(self, goal, page, scope, hint, remaining):
        req = super().request(goal, page, scope, hint, remaining)
        data = json.loads(req.messages[1]["content"])
        labels = names(page)
        data["observed_changes"] = self.confirmed[-4:]
        data["constraints"] = self.constraints
        data["offered"] = {f"{verb}:{k}": labels[k] for verb, ids in scope.items() for k in ids}
        data["request"] = goal
        system = (
            req.messages[0]["content"]
            + """
On each new screen write only the unfinished milestones. Observed changes
override old plans. A section that is open is complete. Prefer the submit BUTTON
when asked to submit. Check visible values, including month and year. Use Prev
or Next to reach the requested month before choosing a day. Fill the recipient
field before sending. A label or icon next to a field is not the field itself."""
        )
        schema = req.response_schema
        props = schema["properties"]
        if isinstance(props, dict):
            order = ["plan", "effect", "tool", "text"]
            schema["properties"] = {k: props[k] for k in order if k in props}
            schema["required"] = [k for k in order if k in props]
        return gateway.ModelRequest(
            messages=(
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
            ),
            response_schema=schema,
            max_output_tokens=base.MAX_TOKENS,
        )


def interact(env: Any, seed: int, model: str, flatten: Any, strategy: str, folder: Path) -> dict:
    if strategy != "progress31":
        raise ValueError("unexpected strategy")
    state = Progress(base.Memory(True), True)
    start = time.monotonic()
    obs, _ = env.reset(seed=seed)
    goal = obs["goal"]
    llm = gateway.OpenAICompatibleGateway(
        gateway.GatewayConfig(
            base_url=run.BASE,
            model=model,
            protocol="ollama",
            response_format="json_schema",
            max_output_tokens=base.MAX_TOKENS,
            context_tokens=4096,
            timeout_seconds=90,
        )
    )
    steps: list[dict] = []
    outcome = "step_limit"
    reward, raw, terminated, truncated = 0, None, False, False
    cache: dict = {}
    failures = 0
    with ThreadPoolExecutor(max_workers=1) as executor:
        for i in range(14):
            displayed, ids = planner26.observe(obs, flatten)
            page = tools31.visible_page(displayed, obs)
            state.memory.record(page, len(state.events) + 1)
            scope = state.scope(page, goal)
            if not scope:
                outcome = "no_actions"
                break
            step: dict[str, Any] = dict(
                page=page,
                scope=scope,
                memory=state.memory.view(),
                feedback=state.feedback,
                model_call=True,
                input_tokens=None,
                output_tokens=None,
                revision=state.planning and state.revise,
                plan=state.plan,
            )
            steps.append(step)
            hint = planner29.visual_hint(obs, displayed, ids, folder, cache, step)
            if hint:
                step["advice"] = hint
            req = state.request(goal, page, scope, hint, 14 - i)
            step["request_sha256"] = hashlib.sha256(
                trace.canonical_json([req.messages, req.response_schema]).encode()
            ).hexdigest()
            try:
                reply = executor.submit(asyncio.run, llm.complete(req)).result()
            except gateway.GatewayError as exc:
                outcome = "gateway_" + exc.code
                break
            step.update(
                reply=reply.content,
                input_tokens=reply.usage.input_tokens,
                output_tokens=reply.usage.output_tokens,
            )
            try:
                choice, command = state.decide(reply.content, page, scope)
            except ValueError as exc:
                failures += 1
                state.feedback = "Invalid action. Use a different offered tool or valid value."
                state.revise = True
                step.update(verify="invalid_proposal", issue=str(exc).splitlines()[0][:90])
                if failures >= 3:
                    outcome = "guard_stop"
                    break
                continue
            if not command:
                outcome = "model_stop"
                break
            failures = 0
            step.update(command=command, plan=state.plan, tool=choice.tool)
            obs, reward, terminated, truncated, info = env.step(command)
            raw = info["task_info"].get("RAW_REWARD_GLOBAL")
            error = bool(obs["last_action_error"])
            step["action_error"] = error
            after = tools31.visible_page(planner26.observe(obs, flatten)[0], obs)
            step["verify"] = state.observe(page, after, error, command, choice)
            if terminated or truncated:
                outcome = "truncated" if truncated else "success" if reward == 1 else "rejected"
                break
    return dict(
        goal=goal,
        steps=steps,
        outcome=outcome,
        reward=float(reward),
        raw_reward=raw,
        terminated=bool(terminated),
        truncated=bool(truncated),
        elapsed_s=round(time.monotonic() - start, 4),
    )
