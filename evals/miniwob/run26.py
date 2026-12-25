"""Run blinded panels. The original model gateway, environment and reward are unchanged."""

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
from evals.miniwob import panels26, policy, run


def episode(job: tuple[str, str, dict, str]) -> dict:
    model, url, case, strategy = job
    if strategy == "legacy":
        return run.episode((model, url, case))
    if strategy == "adaptive":
        from evals.miniwob.planner27 import interact
    else:
        from evals.miniwob.planner26 import interact

    logging.getLogger("browsergym.core.env").setLevel(logging.ERROR)
    importlib.import_module("browsergym.miniwob")
    actions = importlib.import_module("browsergym.core.action.highlevel").HighLevelActionSet(
        subsets=["bid"], strict=True, multiaction=False
    )
    obs_tools = importlib.import_module("browsergym.utils.obs")
    flatten = partial(
        obs_tools.flatten_axtree_to_str,
        ignored_properties=(*obs_tools.IGNORED_AXTREE_PROPERTIES, "url"),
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
        return {
            **case,
            **interact(env, case["seed"], model, flatten, strategy),
        }
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--strategy", choices=panels26.STRATEGIES, required=True)
    parser.add_argument("--panel", choices=panels26.PANELS, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    cases = panels26.PANELS[args.panel]
    url = run.html_url(args.root)
    info = run.local_model(args.model)
    files = [
        Path(panels26.__file__),
        Path(run.__file__),
        Path(policy.__file__),
        Path(trace.__file__),
        Path(gateway.__file__),
    ]
    files.extend([Path(__file__), Path(__file__).with_name("requirements.txt")])
    if args.strategy != "legacy":
        files.append(Path(__file__).with_name("planner26.py"))
    if args.strategy == "adaptive":
        files.append(Path(__file__).with_name("planner27.py"))
    protocol = {
        "strategy": args.strategy,
        "panel": args.panel,
        "cases": cases,
        "workers": args.workers,
        "chromium": run.preflight(),
        "html_sha256": run.HTML,
        "commit": run.COMMIT,
        "packages": {
            p: version(p)
            for p in (
                "browsergym-miniwob",
                "browsergym-core",
                "gymnasium",
                "playwright",
                "pydantic",
                "httpx",
            )
        },
        "python": platform.python_version(),
        "ollama": info["ollama"],
        "files": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
    }
    journal = trace.RunJournal(args.output)
    digest = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
    journal.append("run_started", {**protocol, **info, "protocol_sha256": digest})
    jobs = [(args.model, url, case, args.strategy) for case in cases]
    with (
        gateway.without_model_api_key(),
        ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool,
    ):
        for i, result in enumerate(pool.map(episode, jobs), 1):
            journal.append("episode", result)
            print(
                i,
                "/",
                len(cases),
                result["outcome"] if args.panel not in {"transfer", "fresh27", "adapt27"} else "",
                flush=True,
            )
    if run.local_model(args.model) != info or any(
        protocol["files"][f.name] != hashlib.sha256(f.read_bytes()).hexdigest() for f in files
    ):
        raise RuntimeError("Runtime changed during the experiment")
    journal.append("run_finished", {"episodes": len(cases)})
    trace.verify_journal(journal.path)


if __name__ == "__main__":
    main()
