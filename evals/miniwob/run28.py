"""Run a single paired R28 study arm on local, offline pages."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import logging
import multiprocessing
import platform
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from importlib.metadata import version
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import panels28, planner27, run, vision28


def sources() -> dict[str, str]:
    names = (
        "requirements.txt",
        "run.py",
        "run28.py",
        "panels28.py",
        "policy.py",
        "planner26.py",
        "planner27.py",
        "planner28.py",
        "vision28.py",
        "journey28.py",
    )
    files = [Path(__file__).with_name(n) for n in names] + [
        Path(trace.__file__),
        Path(gateway.__file__),
    ]
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def episode(job: tuple[str, str, dict, str, Path]) -> dict:
    model, url, case, strategy, folder = job
    if case["task"] in {"journey-contact", "journey-stock"}:
        from evals.miniwob import journey28

        env, flatten = journey28.make(case["task"])
    else:
        logging.getLogger("browsergym.core.env").setLevel(logging.ERROR)
        importlib.import_module("browsergym.miniwob")
        actions = importlib.import_module("browsergym.core.action.highlevel").HighLevelActionSet(
            subsets=["bid"], strict=True, multiaction=False
        )
        tools = importlib.import_module("browsergym.utils.obs")
        flatten = partial(
            tools.flatten_axtree_to_str,
            ignored_properties=(*tools.IGNORED_AXTREE_PROPERTIES, "url"),
        )
        env = importlib.import_module("gymnasium").make(
            "browsergym/miniwob." + case["task"],
            task_kwargs={"base_url": url},
            action_mapping=actions.to_python_code,
            slow_mo=0,
            pw_chromium_kwargs=run.chromium(),
            pw_context_kwargs={"offline": True},
        )
    try:
        if strategy == "adaptive":
            result = planner27.interact(env, case["seed"], model, flatten)
        else:
            from evals.miniwob import planner28

            result = planner28.interact(env, case["seed"], model, flatten, strategy, folder)
        return {**case, **result}
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="qwen3:8b-q4_K_M")
    parser.add_argument("--strategy", choices=panels28.STRATEGIES, required=True)
    parser.add_argument("--panel", choices=panels28.PANELS, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    if args.strategy not in panels28.ARMS[args.panel]:
        parser.error("arm not registered for this panel")
    cases = panels28.PANELS[args.panel]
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
        "vision_model": vision["model"],
        "vision_digest": vision["digest"],
        "vision_ollama": vision["ollama"],
        "budgets": {s: panels28.budget(s) for s in panels28.STRATEGIES},
        "vision_limit": vision28.MAX_FRAMES,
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
    ):
        raise RuntimeError("Runtime changed during study")
    journal.append("run_finished", {"episodes": len(cases)})
    trace.verify_journal(journal.path)


if __name__ == "__main__":
    main()
