"""Single-decision navigation probes, never new episodes or end-to-end wins.

ROOT/followup/{external29,transfer29}/sequence29 are the immutable inputs.
--offline checks prior dispatches without contacting a model.
"""

import argparse
import re
from pathlib import Path

from browserops_agent import gateway, trace
from evals.miniwob import actions29 as a
from evals.miniwob import followup29, planner27, run, run29, sequence29
from evals.miniwob.sequence29 import Intent

MODEL = "qwen3:8b-q4_K_M"


def norm(text: str) -> str:
    return " ".join(text.casefold().split())


def scope(stage: Intent, page: str) -> a.Scope:
    """Match the entire destination. Never fall back from navigation to mutations."""
    text = norm(stage.text.strip(" .;"))
    live = {
        k: v
        for k, v in planner27.snapshot(page).items()
        if not re.search(r"(?:disabled|hidden|ignored)=True|visible=False", v, re.I)
    }
    if stage.entry or re.match(
        r"(?:double[ -]?click|dblclick|press|hit|replace|type|fill|change|rename|mark|uncheck|"
        r"check|tick|untick|toggle)\b",
        text,
    ):
        return {
            k: [i for i in ids if i in live]
            for k, ids in sequence29.eligible(stage, page).items()
            if any(i in live for i in ids)
        }
    click = re.fullmatch(r"""click\s+(["'])(.+)\1""", text)
    if click:
        name = click[2]
        roles = {"button", "link", "checkbox", "radio"}
    else:
        name = re.sub(
            r"^(?:visit|show|open|view|(?:return|go|navigate|switch) to)\s+(?:the\s+)?", "", text
        )
        name = re.sub(r"\s+(?:view|page|link)$", "", name)
        if len(name) > 1 and name[0] == name[-1] and name[0] in {"'", '"'}:
            name = name[1:-1]
        roles = {"link"}
    ids = [
        k
        for k, line in live.items()
        if name and planner27.role(line) in roles and norm(planner27.label(line)) == name
    ]
    return {"click": ids} if len(ids) == 1 else {}


def rejected(panel: str, rows: list[dict]) -> list[dict]:
    result = []
    for row in rows:
        stages = sequence29.instructions(row["goal"])
        for index, step in enumerate(row["steps"], 1):
            if not step.get("command"):
                continue
            sub = step["subgoal"]
            stage = Intent(sub["instruction"], sub["entry"])
            if not 0 <= sub["index"] < len(stages) or stages[sub["index"]] != stage:
                raise ValueError("inconsistent recorded instruction")
            plan = a.Plan.model_validate_json(step["reply"]).plan
            act = plan[step["plan_index"]]
            allowed = scope(stage, step["page"])
            if act.target in allowed.get(act.action, []):
                continue
            result.append(
                dict(
                    panel=panel,
                    task=row["task"],
                    seed=row["seed"],
                    step=index,
                    command=step["command"],
                    page=step["page"],
                    subgoal=sub,
                    prior_scope=step["scope"],
                    scope=allowed,
                    feedback=step["feedback"],
                    prior_reply=step["reply"],
                    limit=step["limit"],
                )
            )
    return result


def probe(item: dict) -> dict:
    sub = item["subgoal"]
    stage = Intent(sub["instruction"], sub["entry"])
    page = item["page"]
    allowed = scope(stage, page)
    targets = allowed.get("click", [])
    if (
        allowed != item["scope"]
        or len(targets) != 1
        or planner27.role(planner27.snapshot(page)[targets[0]]) != "link"
        or item["limit"] != 1
    ):
        return {"called": False, "reason": "no unambiguous single-link decision"}
    result: dict = dict(called=True, matching_link=False)
    try:
        reply = sequence29.decide(MODEL, stage, page, allowed, 1, item["feedback"])
    except gateway.GatewayError as exc:
        return {
            **result,
            "error": exc.code,
            "input_tokens": exc.usage.input_tokens if exc.usage else None,
            "output_tokens": exc.usage.output_tokens if exc.usage else None,
        }
    result.update(
        reply=reply.content,
        input_tokens=reply.usage.input_tokens,
        output_tokens=reply.usage.output_tokens,
    )
    try:
        plan = a.Plan.model_validate_json(reply.content).plan
        result["proposal"] = [act.model_dump() for act in plan]
        if len(plan) != 1:
            raise ValueError("invalid count")
        command = plan[0].command(page, allowed, {})
        if sequence29.validate(stage, plan[0], page):
            raise ValueError("inconsistent action")
        result.update(command=command, matching_link=True)
    except ValueError:
        result["error"] = "invalid_proposal"
    return result


def evaluate(root: Path, offline: bool) -> dict:
    root = root / "followup" if (root / "followup").is_dir() else root
    items = []
    journals = {}
    identity = None
    for panel in ("external29", "transfer29"):
        folder = root / panel / "sequence29"
        rows = followup29.check(folder)
        header, digest, verified = followup29.read(folder)
        if header["panel"] != panel or header["strategy"] != "sequence29" or rows != verified:
            raise ValueError("invalid original trial")
        model = {k: header[k] for k in ("model", "digest", "ollama")}
        if model["model"] != MODEL or (identity and identity != model):
            raise ValueError("incompatible recorded models")
        identity = model
        journals[panel] = digest
        items.extend(rejected(panel, rows))
    if not offline:
        if run.local_model(MODEL) != identity:
            raise ValueError("local model differs from recorded controller")
        seen = set()
        with gateway.without_model_api_key():
            for item in items:
                key = (item["panel"], item["task"])
                if key not in seen:
                    item["probe"] = probe(item)
                    seen.add(key)
        if run.local_model(MODEL) != identity:
            raise ValueError("model changed during decision checks")
    samples = [i["probe"] for i in items if i.get("probe", {}).get("called")]
    return dict(
        study="offline_single_decision",
        browser_actions=0,
        offline_only=offline,
        model=identity,
        files=run29.hashes("view29.py", "sequence29.py"),
        journals=journals,
        rejected=items,
        rejected_count=len(items),
        model_calls=len(samples),
        matching_links=sum(p["matching_link"] for p in samples),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a fresh output")
    data = evaluate(args.root, args.offline)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    trace.write_json(args.output, data)
    print(
        trace.canonical_json(
            {k: data[k] for k in ("rejected_count", "model_calls", "matching_links")}
        )
    )


if __name__ == "__main__":
    main()
