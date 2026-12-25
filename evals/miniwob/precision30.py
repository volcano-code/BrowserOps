"""Post-study controller with measured gestures and origin-to-field binding."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from browserops_agent import gateway
from evals.miniwob import (
    agent30,
    binding30,
    gesture30,
    panels30,
    planner26,
    planner29,
    range30,
    run,
    run30,
)


class PrecisionState(binding30.BindingState):
    def choices(self, obs, page, goal, digest, remaining):
        self.memory.observe(page, len(self.executed) + 1)
        offers = gesture30.candidates(obs, page, goal, self.executed) or range30.candidates(
            obs, page, goal, self.executed
        )
        if not offers:
            return super().choices(obs, page, goal, digest, remaining)
        return {
            str(i): o
            for i, o in enumerate(offers, 1)
            if len(o["commands"]) == 1 and (digest, o["commands"][0]) not in self.attempted
        }


def interact(env: Any, seed: int, model: str, flatten: Any, strategy: str, folder: Path) -> dict:
    if strategy != "precision30":
        raise ValueError("expected precision30")
    start = time.monotonic()
    obs, _ = env.reset(seed=seed)
    goal = obs["goal"]
    state = PrecisionState(agent30.Ledger(True))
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
    reward, raw, terminated, truncated = 0, None, False, False
    steps: list[dict] = []
    cache: dict = {}
    outcome = "step_limit"
    with ThreadPoolExecutor(max_workers=1) as executor:
        for i in range(panels30.LIMIT):
            page, ids = planner26.observe(obs, flatten)
            frame = run30.frame(obs, flatten)
            options = state.choices(obs, page, goal, frame["image"], panels30.LIMIT - i)
            if not options:
                outcome = "no_actions"
                break
            step: dict[str, Any] = dict(
                page=page,
                memory=state.memory.read(),
                options=options,
                model_call=True,
                feedback=state.feedback,
                input_tokens=None,
                output_tokens=None,
            )
            steps.append(step)
            hint = planner29.visual_hint(obs, page, ids, folder, cache, step)
            if hint:
                step["advice"] = hint
            req = agent30.request(goal, page, options, state, hint)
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
                commands = agent30.commands(reply.content, options)
            except ValueError:
                outcome = "guard_stop"
                step["verify"] = "invalid_proposal"
                break
            if not commands:
                outcome = "model_stop"
                break
            (command,) = commands
            key = (frame["image"], command)
            if key in state.attempted:
                step["verify"] = "repeated"
                outcome = "loop_stop"
                break
            state.attempted.add(key)
            step.update(command=command, plan_index=0)
            obs, reward, terminated, truncated, info = env.step(command)
            raw = info["task_info"].get("RAW_REWARD_GLOBAL")
            error = bool(obs["last_action_error"])
            step["action_error"] = error
            if terminated or truncated:
                outcome = "truncated" if truncated else "success" if reward == 1 else "rejected"
                break
            after = run30.frame(obs, flatten)
            state.feedback = (
                "action failed" if error else "changed" if frame != after else "unchanged"
            )
            step["verify"] = state.feedback
            if not error:
                state.executed.append(command)
                evidence = options[agent30.Decision.model_validate_json(reply.content).choice][
                    "evidence"
                ]
                kind = evidence.get("kind")
                if kind in {"center", "midpoint", "contain", "grid"}:
                    state.visual_actions.append(kind)
                if (
                    kind == "copy"
                    and planner26.value(
                        planner26.controls(after["page"]).get(evidence["target"], "")
                    )
                    != evidence["value"]
                ):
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
        elapsed_s=round(time.monotonic() - start, 4),
    )
