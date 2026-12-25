"""R30: offline Chromium, identical action budgets, observation capture even on zero-step exits."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import platform
from importlib.metadata import version
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import panels30, planner26, planner29, run, run29, vision28

MODEL = "qwen3:8b-q4_K_M"


def sources(panel: str, strategy: str) -> dict:
    extra = ["run30.py", "panels30.py"]
    if panel == "cross30":
        extra += ["cross30.py"]
    if strategy != "grounded29":
        extra += ["agent30.py", "interaction30.py", "geometry30.py"]
    return {**run29.sources(), **run29.controller_sources("grounded29"), **run29.hashes(*extra)}


def environment(url: str, panel: str, task: str) -> tuple:
    if panel == "cross30":
        return importlib.import_module("evals.miniwob.cross30").make(task)
    return run29.environment(url, task)


def frame(obs, flatten, directory: Path | None = None) -> dict:
    page, _ = planner26.observe(obs, flatten)
    image = vision28.frame(obs, [])[0]
    digest = (
        run29.store_frame(directory, image)
        if directory is not None
        else hashlib.sha256(image).hexdigest()
    )
    return {"page": page, "image": digest}


class Capture:
    """Record what both controllers actually saw and every dispatched primitive."""

    def __init__(self, env, flatten, where):
        self.env, self.flatten, self.where = env, flatten, where
        self.frames: list[dict] = []

    def capture(self, obs, command=None):
        self.frames.append(dict(**frame(obs, self.flatten, self.where), command=command))

    def reset(self, *, seed):
        obs, info = self.env.reset(seed=seed)
        self.capture(obs)
        return obs, info

    def step(self, command):
        if len(self.frames) > panels30.LIMIT:
            raise ValueError("primitive budget exceeded")
        result = self.env.step(command)
        self.capture(result[0], command)
        return result


def protocol(panel, strategy, info, visual) -> dict:
    if strategy not in panels30.ARMS[panel]:
        raise ValueError("unregistered strategy")
    return dict(
        panel=panel,
        strategy=strategy,
        cases=panels30.cases(panel),
        limit=panels30.LIMIT,
        commit=run.COMMIT,
        html_sha256=run.HTML,
        files=sources(panel, strategy),
        python=platform.python_version(),
        chromium=run.preflight(),
        workers=1,
        packages={
            k: version(k)
            for k in (
                "browsergym-core",
                "browsergym-miniwob",
                "gymnasium",
                "playwright",
                "numpy",
                "pillow",
                "httpx",
                "pydantic",
            )
        },
        ollama=info["ollama"],
        vision_model=visual["model"],
        vision_digest=visual["digest"],
        vision_ollama=visual["ollama"],
        vision_limit=vision28.MAX_FRAMES,
    )


def execute(root: Path, directory: Path, panel: str, strategy: str, model: str):
    info, visual = run.local_model(model), vision28.local_model()
    url = run.html_url(root)
    spec = protocol(panel, strategy, info, visual)
    controller = (
        planner29 if strategy == "grounded29" else importlib.import_module("evals.miniwob.agent30")
    )
    journal = trace.RunJournal(directory)
    digest = hashlib.sha256(trace.canonical_json(spec).encode()).hexdigest()
    journal.append("run_started", {**spec, **info, "protocol_sha256": digest})
    with gateway.without_model_api_key():
        for i, case in enumerate(spec["cases"], 1):
            env, flatten = environment(url, panel, case["task"])
            try:
                captured = Capture(env, flatten, directory)
                result = controller.interact(
                    captured, case["seed"], model, flatten, strategy, directory
                )
                if len(result["steps"]) > panels30.LIMIT:
                    raise ValueError("step budget exceeded")
                row = {
                    **case,
                    **result,
                    "frames": captured.frames,
                    "initial_image_sha256": captured.frames[0]["image"],
                }
                if panel == "cross30":
                    row["host"] = env.audit()
                journal.append("episode", row)
                print(i, "/", len(spec["cases"]), flush=True)
            finally:
                env.close()
    if (
        info != run.local_model(model)
        or visual != vision28.local_model()
        or spec["files"] != sources(panel, strategy)
        or url != run.html_url(root)
    ):
        raise ValueError("runtime changed")
    journal.append("run_finished", {"episodes": len(spec["cases"])})
    trace.verify_journal(journal.path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--panel", choices=panels30.ARMS, required=True)
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()
    execute(args.root, args.output, args.panel, args.strategy, args.model)


if __name__ == "__main__":
    main()
