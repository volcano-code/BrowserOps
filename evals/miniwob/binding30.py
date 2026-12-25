"""Separate follow-up for acknowledged field copies between synthetic sites.

This policy is deliberately limited to visible forms and explicit instructions.
Selected values are carried from observed labels; no grading state is inspected.
"""

from __future__ import annotations

import asyncio
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from browserops_agent import gateway
from evals.miniwob import agent30, panels30, planner26, planner27, run, run30


class BindingState(agent30.State):
    """The model chooses the destination. The host binds a single observed source."""

    def choices(self, obs, page, goal, digest, remaining):
        options = super().choices(obs, page, goal, digest, remaining)
        live = planner27.snapshot(page)
        result = {}
        for key, item in options.items():
            data = item["evidence"]
            if data.get("kind") != "fill" or not data.get("expected"):
                result[key] = item
                continue
            target = data["target"]
            name = agent30.clean(planner27.label(live[target]))
            if not name or name in self.memory.conflicts:
                continue
            # Public labels can include spaces and punctuation. Only explicitly
            # requested keys are eligible for automatic cross-document copying.
            if not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", agent30.clean(goal)):
                result[key] = item
                continue
            value, source = self.memory.facts[name]
            if value != data["expected"] or source >= len(self.executed) + 1:
                continue
            result[key] = agent30.option(
                f"Copy observed {name} = {value!r} into matching field [{target}]",
                f"fill({target!r}, {value!r})",
                "copy",
                target=target,
                label=name,
                value=value,
                source_step=source,
            )
        return result


def interact(env: Any, seed: int, model: str, flatten: Any, strategy: str, folder: Path) -> dict:
    if strategy != "bound30":
        raise ValueError("unexpected controller")
    started = time.monotonic()
    obs, _ = env.reset(seed=seed)
    goal = obs["goal"]
    state = BindingState(agent30.Ledger(True))
    llm = gateway.OpenAICompatibleGateway(
        gateway.GatewayConfig(
            base_url=run.BASE,
            model=model,
            protocol="ollama",
            response_format="json_schema",
            max_output_tokens=96,
            context_tokens=4096,
            timeout_seconds=90,
        )
    )
    steps: list[dict] = []
    reward, raw, terminated, truncated = 0, None, False, False
    outcome = "step_limit"
    with ThreadPoolExecutor(max_workers=1) as io:
        for i in range(panels30.LIMIT):
            frame = run30.frame(obs, flatten)
            page = frame["page"]
            options = state.choices(obs, page, goal, frame["image"], panels30.LIMIT - i)
            if not options:
                outcome = "no_actions"
                break
            entry: dict[str, Any] = dict(
                page=page,
                options=options,
                model_call=True,
                memory=state.memory.read(),
                feedback=state.feedback,
                input_tokens=None,
                output_tokens=None,
            )
            steps.append(entry)
            req = agent30.request(goal, page, options, state, {})
            try:
                reply = io.submit(asyncio.run, llm.complete(req)).result()
            except gateway.GatewayError as exc:
                outcome = "gateway_" + exc.code
                break
            entry.update(
                reply=reply.content,
                input_tokens=reply.usage.input_tokens,
                output_tokens=reply.usage.output_tokens,
            )
            try:
                commands = agent30.commands(reply.content, options)
            except ValueError:
                entry["verify"] = "invalid_proposal"
                outcome = "guard_stop"
                break
            if not commands:
                outcome = "model_stop"
                break
            (command,) = commands
            key = (frame["image"], command)
            if key in state.attempted:
                entry["verify"] = "repeated"
                outcome = "loop_stop"
                break
            state.attempted.add(key)
            entry.update(command=command, plan_index=0)
            obs, reward, terminated, truncated, info = env.step(command)
            raw = info["task_info"].get("RAW_REWARD_GLOBAL")
            error = bool(obs["last_action_error"])
            entry["action_error"] = error
            if terminated or truncated:
                outcome = "truncated" if truncated else "success" if reward == 1 else "rejected"
                break
            after = run30.frame(obs, flatten)
            state.feedback = (
                "action failed" if error else "changed" if frame != after else "unchanged"
            )
            entry["verify"] = state.feedback
            if not error:
                state.executed.append(command)
                picked = options[agent30.Decision.model_validate_json(reply.content).choice][
                    "evidence"
                ]
                if picked.get("kind") == "copy":
                    actual = planner27.snapshot(after["page"]).get(picked["target"], "")
                    if planner26.value(actual) != picked["value"]:
                        outcome = "unconfirmed_copy"
                        break
    return dict(
        goal=goal,
        steps=steps,
        outcome=outcome,
        reward=float(reward),
        raw_reward=raw,
        terminated=bool(terminated),
        truncated=bool(truncated),
        elapsed_s=round(time.monotonic() - started, 4),
    )
