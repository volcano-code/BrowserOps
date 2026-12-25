"""Run a paired R29 study arm on local, offline pages."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import logging
import multiprocessing
import os
import platform
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from importlib.metadata import version
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import panels29, planner28, run, run28, vision28


def hashes(*names: str) -> dict[str, str]:
    return {
        name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in names
    }


def sources() -> dict[str, str]:
    return {**run28.sources(), **hashes("run29.py", "panels29.py", "cpu29.py")}


def controller_sources(strategy: str) -> dict[str, str]:
    return {} if strategy == "long28" else hashes("actions29.py", "planner29.py", "vision29.py")


def todo_sources(panel: str) -> dict[str, str]:
    return hashes("todo29.py") if panel == "external29" else {}


def store_frame(directory: Path, png: bytes) -> str:
    digest = hashlib.sha256(png).hexdigest()
    images = directory / "images"
    images.mkdir(exist_ok=True)
    try:
        with (images / (digest + ".png")).open("xb") as f:
            f.write(png)
    except FileExistsError:
        pass
    return digest


class Captured:
    """Record the initial viewport independently, also in vision-off arms."""

    def __init__(self, env, directory: Path):
        self.env = env
        self.directory = directory
        self.step = env.step

    def reset(self, *, seed: int):
        obs, info = self.env.reset(seed=seed)
        self.initial = store_frame(self.directory, vision28.frame(obs, [])[0])
        return obs, info


def environment(url: str, task: str):
    if task in panels29.EXTERNAL:
        from evals.miniwob import todo29

        return todo29.make(task)
    logging.getLogger("browsergym.core.env").setLevel(logging.ERROR)
    importlib.import_module("browsergym.miniwob")
    actions = importlib.import_module("browsergym.core.action.highlevel").HighLevelActionSet(
        subsets=["bid", "coord"], strict=True, multiaction=False
    )
    tools = importlib.import_module("browsergym.utils.obs")
    flatten = partial(
        tools.flatten_axtree_to_str,
        ignored_properties=(*tools.IGNORED_AXTREE_PROPERTIES, "url"),
    )
    env = importlib.import_module("gymnasium").make(
        "browsergym/miniwob." + task,
        task_kwargs={"base_url": url},
        action_mapping=actions.to_python_code,
        slow_mo=0,
        pw_chromium_kwargs=run.chromium(),
        pw_context_kwargs={"offline": True},
    )

    return env, flatten


def episode(job: tuple[str, str, dict, str, Path]) -> dict:
    model, url, case, strategy, folder = job
    env, flatten = environment(url, case["task"])
    try:
        if strategy == "long28":
            controller = planner28
        else:
            from evals.miniwob import planner29

            controller = planner29
        captured = Captured(env, folder)
        result = controller.interact(captured, case["seed"], model, flatten, strategy, folder)
        return {**case, **result, "initial_image_sha256": captured.initial}
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="qwen3:8b-q4_K_M")
    parser.add_argument("--strategy", choices=panels29.STRATEGIES, required=True)
    parser.add_argument("--panel", choices=panels29.PANELS, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    if args.strategy not in panels29.ARMS[args.panel]:
        parser.error("arm not registered for this panel")
    cases = panels29.PANELS[args.panel]
    url = run.html_url(args.root)
    info = run.local_model(args.model)
    vision = vision28.local_model()
    protocol = {
        "strategy": args.strategy,
        "panel": args.panel,
        "cases": cases,
        "workers": args.workers,
        "chromium": run.preflight(),
        "html_sha256": run.HTML,
        "commit": run.COMMIT,
        "packages": {
            k: version(k)
            for k in (
                "browsergym-miniwob",
                "browsergym-core",
                "gymnasium",
                "playwright",
                "pydantic",
                "httpx",
                "pillow",
                "numpy",
            )
        },
        "python": platform.python_version(),
        "ollama": info["ollama"],
        "files": sources(),
        "controller_files": controller_sources(args.strategy),
        "todo": todo_sources(args.panel),
        "vision_model": vision["model"],
        "vision_digest": vision["digest"],
        "vision_ollama": vision["ollama"],
        "budgets": {s: panels29.budget(s) for s in panels29.STRATEGIES},
        "vision_limit": vision28.MAX_FRAMES,
        "vision_cpu_adapter": os.environ.get("BROWSEROPS_R29_VISION_CPU") == "1",
    }
    journal = trace.RunJournal(args.output)
    digest = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
    journal.append("run_started", {**protocol, **info, "protocol_sha256": digest})
    jobs = [(args.model, url, c, args.strategy, args.output) for c in cases]
    with (
        gateway.without_model_api_key(),
        ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool,
    ):
        for i, row in enumerate(pool.map(episode, jobs), 1):
            journal.append("episode", row)
            print(i, "/", len(cases), flush=True)
    if (
        info != run.local_model(args.model)
        or vision != vision28.local_model()
        or protocol["files"] != sources()
        or protocol["controller_files"] != controller_sources(args.strategy)
        or protocol["todo"] != todo_sources(args.panel)
    ):
        raise RuntimeError("Runtime changed during study")
    journal.append("run_finished", {"episodes": len(cases)})
    trace.verify_journal(journal.path)


if __name__ == "__main__":
    main()
