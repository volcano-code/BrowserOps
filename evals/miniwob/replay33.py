"""Verify recorded R33 choices before dispatching bounded operations on a fresh browser."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import jsonschema

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit28,
    catalog31,
    inference33,
    layoutstudy33,
    native32,
    native33,
    planning33,
    replay31,
    run,
    run33,
    uirun33,
    wmreplay32,
)
from evals.miniwob import panels33 as p

check = replay31.check


class Tape(wmreplay32.Transcript):
    """Expose only the latest result page. Bind every replay to the recorded tool spans."""

    def __init__(self, row, arm):
        self.row = row
        self.arm = arm
        self.has_next = False
        self.executed = 0
        self.position = 1

    @property
    def used(self):
        return self.position - 1

    def search(self, shop, term):
        rows = super().search(shop, term)
        frame = self.row["trace"][self.position - 1]
        self.has_next = frame["has_next"]
        return rows

    def next_page(self, shop):
        check(self.has_next, "advancing a terminal listing")
        frames = self._span("next_page", [shop])
        check(
            [r["action"] for r in frames] in (["next_page"], ["return_results", "next_page"]),
            "invalid pagination",
        )
        last = frames[-1]
        check(
            last["shop"] == shop and last["url"].startswith(native32.SHOPS[shop] + "/"),
            "wrong next page",
        )
        self.has_next = last["has_next"]
        return last["items"]


class Decisions:
    def __init__(self, rows):
        self.rows = rows
        self.used = 0

    def __call__(self, req, stage, at, feedback):
        for attempt in range(2):
            if self.used >= p.CALL_LIMIT:
                raise ValueError("decision limit")
            check(self.used < len(self.rows), "absent response")
            entry = self.rows[self.used]
            self.used += 1
            check(
                (stage, at, feedback, attempt, inference33.fingerprint(req))
                == tuple(entry[k] for k in ("stage", "at", "feedback", "attempt", "request")),
                "unbound decision",
            )
            if entry.get("error"):
                check(
                    entry["error"] == "invalid_json_or_schema" and entry["reply"] == {},
                    "unexpected model failure",
                )
                continue
            jsonschema.Draft202012Validator(req.response_schema).validate(entry["reply"])
            return entry["reply"]
        raise ValueError("invalid model response")


def verify_web(folder, row, arm, decisions):
    frames = row["trace"]
    check(
        1 <= len(frames) <= p.ACTION_LIMIT + 1
        and frames[0]["url"] == native32.FRONTEND + "/"
        and frames[0]["action"] == "start",
        "start or budget",
    )
    for frame in frames:
        audit28.check_image(folder, frame["image"])
    tape = Tape(row, arm)
    try:
        planning33.research(row["goal"], arm, tape, decisions)
    except wmreplay32.RecordedFailure:
        check(row["outcome"].startswith(("browser_", "invalid_")), "spurious abort")
    except ValueError as exc:
        check(row["outcome"] == "invalid_" + str(exc)[:100], "error differs")
    else:
        check(
            row["outcome"] == ("success" if row["host"]["success"] else "rejected"),
            "verdict differs",
        )
    check(
        tape.executed == len(row["operations"]) and tape.position == len(frames), "extra operations"
    )


def read(folder):
    events = trace.verify_journal(folder / "events.jsonl")
    check(
        len(events) == 3
        and events[1]["event"] == "episode"
        and events[-1]["payload"] == {"episodes": 1},
        "incorrect event count",
    )
    h = events[0]["payload"]
    row = events[1]["payload"]
    if not isinstance(h, dict) or not isinstance(row, dict):
        raise ValueError("invalid journal")
    panel, arm, engine = h["panel"], h["arm"], h["engine"]
    ui = panel in ("repair", "layout")
    layout = panel == "layout"
    if layout:
        check(engine == "local14", "invalid layout cohort")
    arms = p.UI if layout else p.arms(panel)
    cases = layoutstudy33.benchmark().CASES if layout else p.cases(panel)
    sources = layoutstudy33.sources() if layout else run33.sources(ui)
    assets = "layout33" if layout else run.HTML if ui else catalog31.MANIFEST
    models = {"local": p.LOCAL, "local14": p.panels32.LARGE, "cloud": p.CLOUD}
    check(
        h["study"] == "R33" and h["model"] == models[engine] and arm in arms,
        "unknown experiment",
    )
    check(
        h["case"] in cases and all(row[k] == v for k, v in h["case"].items()),
        "task changed",
    )
    check(
        h["assets"] == assets and h["files"] == sources,
        "source or benchmark changed",
    )
    check(
        h["calls"] == p.CALL_LIMIT and h["actions"] == (uirun33.LIMIT if ui else p.ACTION_LIMIT),
        "limits changed",
    )
    for entry in row["decisions"]:
        if engine == "cloud":
            check(inference33._flash(entry["served"]) and h["thinking"] is True, "wrong provider")
            check(
                entry["cost_micro"]
                == entry["input_tokens"] * inference33.INPUT_RATE
                + entry["output_tokens"] * inference33.OUTPUT_RATE,
                "cost changed",
            )
        else:
            check(
                entry["cost_micro"] == 0
                and entry["served"] == h["model"]
                and h["thinking"] is False
                and len(h["digest"]) == 64,
                "local identity",
            )
    decisions = Decisions(row["decisions"])
    if ui:
        uirun33.verify(folder, row, arm, decisions)
    else:
        verify_web(folder, row, arm, decisions)
    check(len(row["decisions"]) == decisions.used <= p.CALL_LIMIT, "unbound model calls")
    return h, row, events[-1]["sha256"]


def coverage(row, required):
    """Rebuild the strict outcome from independent post-run references and executed URLs."""
    refs = set(required)
    check(bool(refs) and len(refs) == len(required), "missing or ambiguous answers")
    frames = row["trace"]
    visited = {r["url"].rstrip("/") for r in frames}
    opened = {r["item"]["url"] for r in frames if r["action"] == "inspect"}
    visible = {item["url"] for r in frames for item in r.get("items", [])}
    searched = [r["shop"] for r in frames if r["action"] == "search"]
    # Attribution by first appearance, never a counterfactual success score.
    initial = set()
    repeats = set()
    first_pages = set()
    for frame in frames:
        if frame["action"] not in ("search", "next_page"):
            continue
        site = frame["shop"]
        batch = {item["url"] for item in frame["items"]}
        if site not in first_pages:
            initial.update(batch)
            first_pages.add(site)
        else:
            repeats.update(batch)
    extra = (repeats - initial) & refs
    host = row["host"]
    submitted = host["submitted"]
    urls = [] if submitted in ("", "Done") else submitted.split("###")
    check(set(urls) <= opened and opened <= visible, "ungrounded link")
    check(host["searched"] == [native32.SHOPS[i] for i in searched], "shop history")
    strict = bool(
        frames[-1]["action"] == "submit"
        and set(searched) == {1, 2, 3, 4}
        and refs <= visited
        and sorted(urls) == sorted(refs)
    )
    expected = (0.8 * len(set(urls) & refs) + 0.2 * len(visited & refs)) / len(refs)
    check(abs(host["score"] - expected) < 1e-9, "checkpoint score mismatch")
    check(strict == host["success"], "independent strict verdict mismatch")
    return dict(
        required=len(refs),
        visible=len(visible & refs),
        initial_correct_visible=len(initial & refs),
        extra_correct_visible=len(extra),
        extra_correct_submitted=len(extra & set(urls)),
        turns=sum(f["action"] == "next_page" for f in frames),
        visited=len(visited & refs),
        opened=len(opened & refs),
        correct=len(set(urls) & refs),
        wrong=len(set(urls) - refs),
        shops=len(set(searched)),
        replans=len(searched)
        - len(set(searched))
        + sum(f["action"] == "next_page" for f in frames),
        strict=strict,
    )


def repeat(root, folder, row):
    halt = ""
    with native33.Session(root, row["task"], evidence=folder / "replay-images") as live:
        for op in row["operations"]:
            try:
                getattr(live, op["op"])(*op["args"])
            except Exception as exc:
                halt = type(exc).__name__
                break
            original = row["trace"][op["start"] : op.get("end")]
            actual = live.trace[op["start"] :]

            def text_only(frames):
                return [{k: v for k, v in frame.items() if k != "image"} for frame in frames]

            if text_only(original) != text_only(actual):
                halt = "site_changed"
                break
        return wmreplay32.compare(
            row, dict(goal=live.goal, host=live.audit(), trace=live.trace, halt=halt)
        )


def execute(folder, root):
    path = folder / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    h, row, digest = read(folder)
    check(run.preflight() == h["chromium"], "different browser")
    refs = []
    if h["panel"] == "layout":
        result = layoutstudy33.benchmark().replay(row, h["arm"])
    elif h["panel"] == "repair":
        result = uirun33.replay(root, row, h["arm"])
    else:
        result = repeat(root, folder, row)
        # The environment and its answer set stay on the grader side.
        spec = catalog31.tasks(root)[row["task"]]
        check(native32.local(spec["goal"]) == row["goal"], "unexpected user request")
        refs = [native32.local(a) for a in spec["answers"]]
        coverage(row, refs)
    trace.write_json(path, dict(journal=digest, replay=result, references=refs))
    print(h["engine"], h["panel"], h["arm"], row["task"], result["verdict_match"], flush=True)


def load(folder):
    h, row, digest = read(folder)
    data = json.loads((folder / "replay.json").read_text())
    check(data["journal"] == digest, "wrong replay")
    proof = data["replay"]
    if h["panel"] in ("repair", "layout"):
        check(proof == replay31.compare(row, proof), "modified UI replay")
        stats = {}
    else:
        check(proof == wmreplay32.compare(row, proof["actual"]), "modified shop replay")
        wmreplay32.verify_images(folder, proof["actual"])
        stats = coverage(row, data["references"])
    return h, row, proof, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    os.environ.pop("DEEPSEEK_API_KEY", None)
    root = args.root or Path(os.getenv("BROWSEROPS_WEBMALL_ROOT", "."))
    with gateway.without_model_api_key():
        execute(args.directory, root)


if __name__ == "__main__":
    main()
