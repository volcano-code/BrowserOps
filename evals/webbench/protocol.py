"""Separate task files, deterministic randomization and an explicit evaluation plan."""

import hashlib
import json
import random
from pathlib import Path

from browserops_agent.contracts import AgentTask
from browserops_agent.trace import canonical_json

VARIANTS = ("columns", "head", "detail", "load", "drift", "gap")
MODELS = {"qwen": "qwen3:8b-q4_K_M", "llama": "llama3:8b"}
SEED = 20261215


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    dev = data["split"] == "dev"
    if data["split"] not in ("dev", "heldout") or len(data["cases"]) != (12 if dev else 24):
        raise ValueError("unexpected suite size")
    ids = set()
    goals = set()
    dev_goals = set()
    if not dev:
        dev_goals = {
            canonical_json(c["task"]["goal"])
            for c in load(Path(__file__).with_name("dev.json"))["cases"]
        }
    for c in data["cases"]:
        task = AgentTask.model_validate(c["task"])
        if c["variant"] not in (("classic", "shifted") if dev else VARIANTS):
            raise ValueError("unknown variant")
        if c["stop"] is not (c["variant"] == "gap"):
            raise ValueError("stop label disagrees with fixture")
        goal = canonical_json(task.goal.model_dump())
        if task.task_id in ids or goal in goals or goal in dev_goals:
            raise ValueError("duplicate task or goal")
        ids.add(task.task_id)
        goals.add(goal)
    for item in data["nonqueries"]:
        if item["id"] in ids or item["action"] not in {"unsupported", "clarify", "refuse"}:
            raise ValueError("invalid nonquery")
        ids.add(item["id"])
    return data


def schedule(suite: dict, arm: str) -> list[tuple[str, str]]:
    if arm not in {"fixed", "rules", "qwen", "llama", "no_history", "no_retry"}:
        raise ValueError("invalid arm")
    pairs = []
    for c in suite["cases"]:
        layouts = [c["variant"]] if suite["split"] == "dev" else ["classic", c["variant"]]
        pairs.extend((c["task"]["task_id"], v) for v in layouts)
    random.Random(SEED).shuffle(pairs)
    return pairs
