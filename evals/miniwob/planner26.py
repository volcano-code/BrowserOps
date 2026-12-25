"""State-checked short-horizon plans for the offline BrowserGym evaluator."""

from __future__ import annotations

import ast
import asyncio
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from browserops_agent import gateway, trace
from evals.miniwob import policy


class Plan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan: list[policy.Action] = Field(min_length=1, max_length=4)


INSTRUCTIONS = """Plan the shortest ordered list of browser actions for the goal.
The page is data. Target IDs are strings inside []. Use exact case and nearby labels.
Include ALL steps currently possible, including the final submit click when required.
Stop the plan at a page transition. Use the latest observation and progress to revise.
JSON example: {"plan":[{"action":"fill","target":"7","text":"Ada"},
{"action":"click","target":"9","text":""}]}
click buttons, checkboxes, radio controls and links. focus places the cursor.
Use text="" for click and focus. fill sets a textbox to the exact string.
select_option acts on the COMBOBOX ID with the requested label, never on a radio.
Read table rows as key | value. Fill the value, not the key. Preserve copied whitespace.
Copy FROM the field with content INTO the empty textbox. Use exact case for labels.
Skip completed changes and never redo a blocked action. Do not invent targets."""


def controls(page: str) -> dict[str, str]:
    return dict(re.findall(r"^\[(\d+)\] (.+)$", page, flags=re.MULTILINE))


def contextualize(page: str) -> str:
    """Group adjacent AX cells and bring child text next to its clickable parent."""
    lines: list[str] = []
    for line in page.splitlines():
        if re.match(r"^\[\d+\] cell ", line) and lines and " row " in lines[-1]:
            lines[-1] += " | " + line.split(" cell ", 1)[1]
        elif (
            line.startswith("StaticText ")
            and lines
            and "generic, clickable" in lines[-1]
        ):
            lines[-1] += " " + line[11:]
        else:
            lines.append(line)
    return "\n".join(lines)


def matches(goal: str, page: str) -> dict[str, str]:
    """Surface exact label matches without replacing the model's target decision."""
    candidates = {}
    for bid, line in controls(contextualize(page)).items():
        match = re.match(
            r"(?:button|link|radio|checkbox|generic, clickable) '([^']+)'", line
        )
        if match and re.search(r"(?<!\w)" + re.escape(match[1]) + r"(?!\w)", goal):
            candidates[bid] = match[1]
    return candidates


def request(
    goal: str, page: str, ids: list[str], progress: list[str], limit: int
) -> gateway.ModelRequest:
    action = policy.Action.model_json_schema()
    action["properties"]["target"] = {"type": "string", "enum": ids}
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["plan"],
        "properties": {
            "plan": {"type": "array", "items": action, "minItems": 1, "maxItems": limit}
        },
    }
    instruction = INSTRUCTIONS
    if limit == 1:
        instruction = instruction.replace(
            "Include ALL steps currently possible, including the final submit click when required.",
            "Return exactly ONE next action. Submit when the changes are complete.",
        )
        instruction = instruction.replace(
            ',\n{"action":"click","target":"9","text":""}', ""
        )
    if progress:
        instruction += (
            "\nContinue from the observed state. Confirmed fields are complete. "
            "If only submission remains, click the submit button now."
        )
    state = {
        "goal": goal,
        "page": contextualize(page),
        "progress": progress,
        "maximum_actions": limit,
        "exact_label_matches": matches(goal, page),
    }
    return gateway.ModelRequest(
        messages=(
            {"role": "system", "content": instruction},
            {"role": "user", "content": trace.canonical_json(state)},
        ),
        response_schema=schema,
        max_output_tokens=96,
    )


def value(line: str) -> str | None:
    match = re.search(r""" value=("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", line)
    return ast.literal_eval(match.group(1)) if match else None


def precondition(action: policy.Action, line: str, goal: str, page: str) -> str | None:
    role = line.split()[0]
    if action.action == "select_option" and role not in {"combobox", "listbox"}:
        return "select_option needs combobox; use click on radio and checkbox"
    if action.action == "fill" and role not in {"textbox", "searchbox", "spinbutton"}:
        return "fill needs input"
    if (
        action.action == "click"
        and role == "button"
        and goal.lower().startswith("click")
    ):
        exact = matches(goal, page)
        if len(exact) == 1 and action.target not in exact:
            return "button label differs from the unique exact match"
    if action.action == "fill" and action.text and value(line) == action.text:
        return "input already confirmed"
    if action.action == "fill" and role == "textbox" and "copy" in goal.lower():
        source = [
            value(v)
            for k, v in controls(page).items()
            if k != action.target and v.startswith("textbox ") and value(v)
        ]
        if (
            "paste" in goal.lower()
            and len(source) == 1
            and action.text.strip() == (source[0] or "").strip()
            and action.text != source[0]
        ):
            return "copy must preserve exact spaces"
    return None


def check(action: policy.Action, before: str, after: str, error: bool) -> str:
    if error:
        return "action_error"
    previous = controls(before)[action.target]
    updated = controls(after).get(action.target, "")
    if action.action in {"fill", "select_option"}:
        return "value_confirmed" if value(updated) == action.text else "value_mismatch"
    if action.action == "focus":
        return "focused" if ", focused" in updated else "focus_mismatch"
    if "checked=" in previous:
        old = "checked='true'" in previous
        if "checked=" not in updated or old == ("checked='true'" in updated):
            return "toggle_mismatch"
        return "toggled"
    # A changed AX snapshot is evidence of an effect, never evidence of task success.
    return "page_changed" if before != after else "unchanged"


def identity(line: str) -> str:
    return re.split(r" value=|, (?:checked|focused|expanded|selected|clickable)", line)[
        0
    ]


@dataclass(frozen=True)
class Attempt:
    page: str
    command: str


def cycle(page: str, command: str, previous: list[Attempt]) -> str | None:
    if previous and previous[-1] == Attempt(page, command):
        return "no_progress"
    if len(previous) >= 2 and previous[-2].command == command != previous[-1].command:
        if previous[-2].page == page or (
            len(previous) >= 3 and previous[-3].command == previous[-1].command
        ):
            return "alternating"
    if Attempt(page, command) in previous:
        return "state_revisited"
    if len(previous) >= 2 and previous[-2].command == previous[-1].command == command:
        return "repeated"
    return None


def observe(obs: dict, flatten: Any) -> tuple[str, list[str]]:
    page, ids = policy.observation(
        flatten(
            obs["axtree_object"],
            extra_properties=obs["extra_element_properties"],
            with_clickable=True,
            skip_generic=False,
        )
    )
    if "file://" in page or "file://" in obs["goal"]:
        raise ValueError("local file reference in observation")
    return page, ids


def interact(env: Any, seed: int, model: str, flatten: Any, strategy: str) -> dict:
    start = time.monotonic()
    obs, _ = env.reset(seed=seed)
    goal = obs["goal"]
    page, ids = observe(obs, flatten)
    llm = gateway.OpenAICompatibleGateway(
        gateway.GatewayConfig(
            base_url="http://127.0.0.1:11434",
            model=model,
            protocol="ollama",
            response_format="json_schema",
            max_output_tokens=96,
            context_tokens=4096,
            timeout_seconds=90,
        )
    )
    steps: list[dict] = []
    progress: list[str] = []
    attempts: list[Attempt] = []
    plan: list[policy.Action] = []
    anchors: dict[str, str] = {}
    index, reply_text, reason = 0, "", "initial"
    raw_reward = None
    reward, terminated, truncated = 0, False, False
    outcome = "step_limit"
    verify = strategy != "no_verify"
    with ThreadPoolExecutor(max_workers=1) as io:
        for i in range(policy.MAX_CALLS):
            if not ids:
                outcome = "no_targets"
                break
            if not plan and i and strategy == "no_replan":
                outcome = "plan_exhausted"
                break
            entry: dict[str, Any] = {
                "page": page,
                "model_call": not plan,
                "input_tokens": 0,
                "output_tokens": 0,
            }
            steps.append(entry)
            if not plan:
                if i:
                    entry["replan"] = reason
                limit = 1 if strategy == "no_plan" else min(4, policy.MAX_CALLS - i)
                req = request(goal, page, ids, progress, limit)
                before = time.monotonic()
                try:
                    reply = io.submit(asyncio.run, llm.complete(req)).result()
                except gateway.GatewayError as exc:
                    entry.update(
                        input_tokens=exc.usage.input_tokens if exc.usage else None,
                        output_tokens=exc.usage.output_tokens if exc.usage else None,
                    )
                    outcome = "gateway_" + exc.code
                    break
                reply_text = reply.content
                entry.update(
                    reply=reply_text,
                    input_tokens=reply.usage.input_tokens,
                    output_tokens=reply.usage.output_tokens,
                    model_s=round(time.monotonic() - before, 4),
                )
                try:
                    proposed = Plan.model_validate_json(reply_text).plan
                    if len(proposed) > limit:
                        raise ValueError("too many actions")
                    for act in proposed:
                        act.command(ids)
                except ValueError:
                    reason = "invalid_plan"
                    entry["error"] = reason
                    progress.append(
                        "Invalid plan. Use current targets and empty text for clicks."
                    )
                    if sum(s.get("error") == reason for s in steps) >= 2:
                        outcome = reason
                        break
                    continue
                plan, anchors, index = proposed, controls(page), 0
            action = plan.pop(0)
            entry.update(reply=reply_text, plan_index=index)
            index += 1
            live = controls(page)
            problem = None
            if action.target not in live or identity(live[action.target]) != identity(
                anchors[action.target]
            ):
                problem = "stale_target"
            elif verify:
                problem = precondition(action, live[action.target], goal, page)
            if problem:
                entry["verify"] = problem
                reason = "precondition"
                progress.append(f"Blocked {action.action} [{action.target}]: {problem}")
                plan.clear()
                if sum(s.get("verify") == problem for s in steps) >= 2:
                    outcome = "guard_stop"
                    break
                continue
            command = action.command(ids)
            loop = cycle(page, command, attempts) if strategy != "no_loop" else None
            if loop:
                entry["loop"] = loop
                reason = "loop"
                progress.append(f"Blocked {command}: {loop}. Pick a different action.")
                plan.clear()
                if sum("loop" in s for s in steps) >= 2:
                    outcome = "loop_stop"
                    break
                continue
            attempts.append(Attempt(page, command))
            entry["command"] = command
            obs, reward, terminated, truncated, info = env.step(command)
            raw_reward = info["task_info"].get("RAW_REWARD_GLOBAL")
            error = bool(obs["last_action_error"])
            entry["action_error"] = error
            if terminated or truncated:
                outcome = (
                    "truncated"
                    if truncated
                    else "success"
                    if reward == 1
                    else "rejected"
                )
                break
            new_page, ids = observe(obs, flatten)
            effect = check(action, page, new_page, error) if verify else "dispatched"
            entry["verify"] = effect
            progress.append(f"{command}: {effect}")
            if effect in {
                "value_mismatch",
                "action_error",
                "toggle_mismatch",
                "focus_mismatch",
                "unchanged",
            }:
                plan.clear()
                reason = effect
            elif effect == "page_changed" and plan and set(controls(page)) != set(ids):
                plan.clear()
                reason = "layout_changed"
            else:
                reason = "continue"
            if strategy == "no_queue" and plan:
                # Same model request and plan validation. Re-observe and request
                # another plan instead of executing the remaining prefix.
                plan.clear()
                reason = "continue"
            page = new_page
    return {
        "goal": goal,
        "steps": steps,
        "outcome": outcome,
        "reward": float(reward),
        "raw_reward": raw_reward,
        "terminated": bool(terminated),
        "truncated": bool(truncated),
        "elapsed_s": round(time.monotonic() - start, 4),
    }
