"""Run a frozen MiniWoB++ panel via BrowserGym and the BrowserOps Ollama gateway."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import logging
import multiprocessing
import os
import platform
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx

from browserops_agent import gateway, trace
from evals.miniwob import policy

COMMIT = "7fd85d71a4b60325c6585396ec4f48377d049838"
HTML = "d5693b72ec82bae9041e40f5c9ae3c3c50201849d10c92ea6439967fd73529c8"
BASE = "http://127.0.0.1:11434"
GROUPS = {
    "target": ["click-button", "click-link", "click-option", "focus-text-2", "click-tab"],
    "input": ["enter-text", "enter-text-2", "copy-paste", "form-sequence", "choose-list"],
    "reason": ["simple-arithmetic", "find-greatest", "read-table", "read-table-2", "find-word"],
    "sequence": [
        "click-button-sequence",
        "click-checkboxes",
        "click-dialog-2",
        "search-engine",
        "email-inbox-important",
    ],
}
PANEL = [
    {"task": task, "seed": seed, "group": group}
    for seed in (2511, 2512, 2513, 2514, 2515)
    for group, tasks in GROUPS.items()
    for task in tasks
]
SMOKE = [
    {"task": task, "seed": 42, "group": "smoke"} for task in ("click-test-2", "enter-text-dynamic")
]


def html_url(root: Path) -> str:
    directory = root.resolve() / "miniwob/html"
    digest = hashlib.sha256()
    for file in sorted(directory.rglob("*")):
        if file.is_file():
            digest.update(file.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    if digest.hexdigest() != HTML:
        raise ValueError(f"Expected unchanged MiniWoB++ HTML at {COMMIT}")
    return (directory / "miniwob").as_uri() + "/"


def chromium() -> dict[str, str]:
    path = os.environ.get("BROWSEROPS_CHROMIUM_EXECUTABLE")
    return {"executable_path": str(Path(path).resolve(strict=True))} if path else {}


def preflight() -> str:
    with (
        gateway.without_model_api_key(),
        importlib.import_module("playwright.sync_api").sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(**chromium())
        try:
            page = browser.new_page(offline=True)
            page.set_content("<input>")
            field = page.locator("input")
            field.fill("readback-25")
            if field.input_value() != "readback-25":
                raise RuntimeError("Input readback failed; set BROWSEROPS_CHROMIUM_EXECUTABLE")
            return browser.version
        finally:
            browser.close()


def local_model(model: str) -> dict[str, str]:
    with httpx.Client(base_url=BASE, trust_env=False) as client:
        models = client.get("/api/tags").raise_for_status().json()["models"]
        digest = next((m["digest"] for m in models if m["name"] == model), None)
        if not digest or model.lower().endswith((":cloud", "-cloud")):
            raise ValueError("Expected an installed local Ollama model with exact tag")
        return {
            "model": model,
            "digest": digest,
            "ollama": client.get("/api/version").raise_for_status().json()["version"],
        }


def interact(env: Any, case: dict, model: str, flatten: Any) -> dict:
    started = time.monotonic()
    obs, _ = env.reset(seed=case["seed"])
    goal = obs["goal"]
    steps: list[dict] = []
    history: list[str] = []
    outcome = "step_limit"
    raw_reward = None
    reward, terminated, truncated = 0, False, False
    llm = gateway.OpenAICompatibleGateway(
        gateway.GatewayConfig(
            base_url=BASE,
            model=model,
            protocol="ollama",
            response_format="json_schema",
            max_output_tokens=96,
            context_tokens=4096,
            timeout_seconds=90,
        )
    )
    # Sync Playwright owns this thread's event loop.
    with ThreadPoolExecutor(max_workers=1) as io:
        for _ in range(policy.MAX_CALLS):
            page, ids = policy.observation(
                flatten(
                    obs["axtree_object"],
                    extra_properties=obs["extra_element_properties"],
                    with_clickable=True,
                    skip_generic=False,
                )
            )
            if "file://" in page or "file://" in goal:
                raise ValueError("local file reference in observation")
            if not ids:
                outcome = "no_targets"
                break
            entry: dict[str, Any] = {"page": page, "input_tokens": None, "output_tokens": None}
            steps.append(entry)
            req = policy.request(goal, page, ids, history)
            before = time.monotonic()
            try:
                reply = io.submit(asyncio.run, llm.complete(req)).result()
            except gateway.GatewayError as exc:
                outcome = "gateway_" + exc.code
                if exc.usage:
                    entry.update(
                        input_tokens=exc.usage.input_tokens, output_tokens=exc.usage.output_tokens
                    )
                break
            entry.update(
                input_tokens=reply.usage.input_tokens,
                output_tokens=reply.usage.output_tokens,
                reply=reply.content,
                model_s=round(time.monotonic() - before, 4),
            )
            try:
                command = policy.Action.model_validate_json(reply.content).command(ids)
            except ValueError:
                entry["error"] = "invalid_action"
                history.append('invalid action; use current id, click and focus require text=""')
                if history.count(history[-1]) >= 2:
                    outcome = "invalid_action"
                    break
                continue
            if len(history) >= 2 and history[-2:] == [command, command]:
                outcome = "repetition"
                break
            entry["command"] = command
            obs, reward, terminated, truncated, info = env.step(command)
            raw_reward = info["task_info"].get("RAW_REWARD_GLOBAL")
            entry["action_error"] = bool(obs["last_action_error"])
            history.append(command + (" failed" if entry["action_error"] else ""))
            if terminated or truncated:
                outcome = "truncated" if truncated else "success" if reward == 1 else "rejected"
                break
    return {
        **case,
        "goal": goal,
        "steps": steps,
        "outcome": outcome,
        "reward": float(reward),
        "raw_reward": raw_reward,
        "terminated": bool(terminated),
        "truncated": bool(truncated),
        "elapsed_s": round(time.monotonic() - started, 4),
    }


def episode(args: tuple[str, str, dict]) -> dict:
    model, url, case = args
    logging.getLogger("browsergym.core.env").setLevel(logging.ERROR)
    importlib.import_module("browsergym.miniwob")
    gym = importlib.import_module("gymnasium")
    actions = importlib.import_module("browsergym.core.action.highlevel").HighLevelActionSet(
        subsets=["bid"],
        strict=True,
        multiaction=False,
    )
    obs_tools = importlib.import_module("browsergym.utils.obs")
    flatten = partial(
        obs_tools.flatten_axtree_to_str,
        ignored_properties=(*obs_tools.IGNORED_AXTREE_PROPERTIES, "url"),
    )
    env = gym.make(
        "browsergym/miniwob." + case["task"],
        task_kwargs={"base_url": url},
        action_mapping=actions.to_python_code,
        slow_mo=0,
        pw_chromium_kwargs=chromium(),
        pw_context_kwargs={"offline": True},
    )
    try:
        return interact(env, case, model, flatten)
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    url = html_url(args.root)
    cases = SMOKE if args.smoke else PANEL
    info = local_model(args.model)
    files = [
        Path(__file__),
        Path(policy.__file__),
        Path(gateway.__file__),
        Path(trace.__file__),
        Path(__file__).with_name("requirements.txt"),
    ]
    protocol = {
        "cases": cases,
        "workers": args.workers,
        "chromium": preflight(),
        "html_sha256": HTML,
        "commit": COMMIT,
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
    digest = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
    journal = trace.RunJournal(args.output)
    journal.append("run_started", {**info, **protocol, "protocol_sha256": digest})
    with (
        gateway.without_model_api_key(),
        ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool,
    ):
        jobs = [(args.model, url, case) for case in cases]
        for i, result in enumerate(pool.map(episode, jobs), 1):
            journal.append("episode", result)
            print(i, result["task"], result["outcome"], result["elapsed_s"], flush=True)
    if local_model(args.model) != info:
        raise RuntimeError("Local model or Ollama version changed during run")
    journal.append("run_finished", {"episodes": len(cases)})
    trace.verify_journal(journal.path)


if __name__ == "__main__":
    main()
