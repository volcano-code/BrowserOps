"""Re-open a zero-step failure without a model. Never rewrite a study record."""

import argparse
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import actions29, audit29, planner26, replay29, run, run29, vision28


def capture(root: Path, study: Path) -> dict:
    panel = "fresh29"
    arms = [
        audit29.check_arm(study / panel / name, panel, name) for name in ("long28", "grounded29")
    ]
    header, starts, _, rows = arms[1]
    if run.preflight() != header["chromium"]:
        raise ValueError("unexpected Chromium version")
    url = run.html_url(root)
    results = {}
    for case, ref, observed, row in zip(header["cases"], arms[0][1], starts, rows, strict=True):
        if observed[1] is not None:
            continue
        task, seed = case["task"], case["seed"]
        env, flatten = run29.environment(url, task)
        try:
            obs, _ = env.reset(seed=seed)
            page, _ = planner26.observe(obs, flatten)
            goal = obs["goal"]
            points = actions29.locations(obs, page, goal, True)
            repeat = dict(
                task=task,
                seed=seed,
                goal=goal,
                page=page,
                points=points,
                scope={},
                initial_image_sha256=replay29.digest(vision28.frame(obs, [])[0]),
            )
            # Recompute the original domain in the common validator before accepting.
            audit29.verify_empty_domain(ref, observed, row, repeat)
            results[f"{task}-{seed}"] = repeat
        finally:
            env.close()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    output = args.study / "empty-domain.json"
    if output.exists():
        parser.error("reset already recorded")
    trace.write_json(output, capture(args.root, args.study))


if __name__ == "__main__":
    main()
