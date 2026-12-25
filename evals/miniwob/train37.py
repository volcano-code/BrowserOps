"""Rebuild two independent discovery models from R33–35 traces or ESCI train only.

The target is at least one new correct product on the very next page.
Only executed historical WebMall probes are labelled. The ESCI training stream
is replayed to exhaustion without a stopping policy to avoid missing labels.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

from evals.miniwob import yield37
from evals.miniwob.gate34 import normalize

# Pin the complete source manifests (audit plus per-trajectory reference sets).
SOURCES = {
    "BrowserOps_R33_20261222": "670f55612a10a863607fe41dc6111154e3b35639a91af4147617c3e07d5fca07",
    "BrowserOps_R34_20261223": "943f68b523dbfb98f23027e9d249d385043accf3345df86c1fd44d27ccc8ecbb",
    "BrowserOps_R35_20261223": "5114375ad267b600eae335c703fcd5164e0e5cb56f7fef5f4dd856928e6ee94d",
}
RIDGE = 2.0
PAGE_SIZE = 8
TARGET_RECALL = 0.95


def _solve(matrix, rhs):
    """Eliminate a small positive-definite regularized Hessian."""
    n = len(rhs)
    for i in range(n):
        pivot = matrix[i][i]
        if pivot <= 0:
            raise ValueError("singular information matrix")
        for j in range(i + 1, n):
            ratio = matrix[j][i] / pivot
            for k in range(i + 1, n):
                matrix[j][k] -= ratio * matrix[i][k]
            rhs[j] -= ratio * rhs[i]
    for i in reversed(range(n)):
        rhs[i] -= sum(matrix[i][k] * rhs[k] for k in range(i + 1, n))
        rhs[i] /= matrix[i][i]
    return rhs


def fit(samples, *, domain="webmall") -> dict:
    """Newton fit for binary logistic loss plus 0.5 * RIDGE * ||slopes||²."""
    if domain not in ("webmall", "esci") or not samples:
        raise ValueError("missing training data or unknown domain")
    keys = yield37.MALL_FIELDS if domain == "webmall" else yield37.ESCI_FIELDS
    data = []
    for sample in samples:
        x, y = sample["features"], sample["gain"]
        if x.keys() != set(keys) or y not in (0, 1) or not all(0 <= v <= 1 for v in x.values()):
            raise ValueError("invalid feature or label")
        data.append(([1.0, *(x[k] for k in keys)], y))
    rate = sum(y for _, y in data) / len(data)
    if not 0 < rate < 1:
        raise ValueError("require both labels")
    n = len(keys) + 1
    coef = [math.log(rate / (1 - rate))] + [0.0] * len(keys)
    for _ in range(24):
        g = [0.0] + [RIDGE * b for b in coef[1:]]
        h = [[0.0] * n for _ in range(n)]
        for i in range(1, n):
            h[i][i] = RIDGE
        for row, y in data:
            p = yield37.sigmoid(sum(a * b for a, b in zip(row, coef, strict=True)))
            for i, v in enumerate(row):
                g[i] += (p - y) * v
                weight = p * (1 - p) * v
                for j, other in enumerate(row):
                    h[i][j] += weight * other
        delta = _solve(h, g)
        coef = [a - b for a, b in zip(coef, delta, strict=True)]
        if max(map(abs, delta)) < 1e-9:
            break
    else:
        raise ValueError("logistic fit failed to converge")
    return dict(
        domain=domain,
        intercept=round(coef[0], 10),
        weights={k: round(b, 10) for k, b in zip(keys, coef[1:], strict=True)},
        threshold=round(rate, 10),
    )


def probes(frames, references, task):
    """Group prior pages by shop even when the controller leaves and returns."""
    prefix: dict[str, list[dict]] = defaultdict(list)
    seen: set[str] = set()
    for i, frame in enumerate(frames):
        if frame["action"] not in ("search", "next_page"):
            continue
        site, term = str(frame["shop"]), frame["query"]
        prior = prefix[site]
        urls = {c["url"] for c in frame["items"]}
        novel = urls - seen
        page = frame["action"] == "next_page"
        if page and (not prior or not prior[-1]["has_next"] or term != prior[-1]["term"]):
            raise ValueError("unobserved continuation")
        if prior:
            move = "next_page" if page else "retry"
            has_next = prior[-1]["has_next"]
            # Generate from the prior prefix. Only the label uses current results.
            x = yield37.features(prior, site, term, move, has_next)
            yield dict(
                task=task,
                site=site,
                move=move,
                before=normalize(prior[-1]["term"]),
                term=normalize(term),
                features=x,
                gain=int(bool(novel & references)),
                at=i,
            )
        seen.update(urls)
        prior.append(dict(shop=site, term=term, cards=len(urls), has_next=frame["has_next"]))


def _verified(root, filename, manifest):
    content = (root / filename).read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest[filename]:
        raise ValueError("source checksum mismatch")
    return json.loads(content)


def historical(outputs):
    from evals.miniwob import panels36

    reserved = {r["task"] for p in ("specific", "vague") for r in panels36.CASES[p]}
    samples, counts = {}, {}
    answers = {}
    for name, checksum in SOURCES.items():
        root = outputs / name
        data = (root / "SHA256SUMS").read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError("unregistered manifest")
        manifest = {f: d for d, f in (s.split("  ", 1) for s in data.decode().splitlines())}
        rows = _verified(root, "audit.json", manifest)["rows"]
        stats = counts[name] = dict(episodes=0, raw=0, repeated_query=0, duplicates=0, kept=0)
        for row in rows:
            if row["suite"] != "webmall":
                continue
            task = row["task"]
            if task in reserved or not row["verdict_match"]:
                raise ValueError("reserved task or unverified run")
            stats["episodes"] += 1
            proof = _verified(root, row["directory"] + "/replay.json", manifest)
            refs = set(proof["references"])
            if refs != answers.setdefault(task, refs) or len(refs) != row["required"]:
                raise ValueError("reference mismatch")
            moves = list(probes(row["trace"], refs, task))
            if len(moves) != row["replans"]:
                raise ValueError("incomplete trajectory")
            for item in moves:
                stats["raw"] += 1
                if item["move"] == "retry" and item["term"] == item["before"]:
                    stats["repeated_query"] += 1
                    continue
                key = tuple(item[k] for k in ("task", "site", "move", "before", "term"))
                # Keep the first operation, independently of its label and arm.
                if key in samples:
                    stats["duplicates"] += 1
                    continue
                samples[key] = dict(**item, source=name + "/" + row["directory"])
                stats["kept"] += 1
    return list(samples.values()), counts


def esci_samples(rows, labels):
    by_task = {r["id"] for r in rows}
    if by_task != labels.keys() or len(by_task) != len(rows):
        raise ValueError("unpaired or duplicate ESCI query")
    result = []
    for row in rows:
        task, term, items = row["id"], row["query"], row["items"]
        ids = {c["id"] for c in items}
        if (
            not items
            or len(items) != len(ids)
            or ids != labels[task].keys()
            or not set(labels[task].values()) <= {"E", "S", "C", "I"}
        ):
            raise ValueError("unpaired, invalid or duplicate ESCI product")
        prefix = []
        for start in range(0, len(items), PAGE_SIZE):
            batch = items[start : start + PAGE_SIZE]
            if start:
                x = yield37.esci_features(prefix, term)
                y = any(labels[task][c["id"]] == "E" for c in batch)
                result.append(dict(task=task, at=len(prefix) + 1, features=x, gain=int(y)))
            prefix.append(
                dict(shop="1", term=term, cards=len(batch), titles=[c["title"] for c in batch])
            )
    return result


def crossfit(samples, domain):
    """Leave one task out for WebMall. Use five query-level folds for ESCI."""
    tasks = sorted({s["task"] for s in samples}, key=lambda t: hashlib.sha256(t.encode()).digest())
    folds = len(tasks) if domain == "webmall" else min(len(tasks), 5)
    groups = {t: i % folds for i, t in enumerate(tasks)}
    scores = []
    for fold in range(folds):
        training = [s for s in samples if groups[s["task"]] != fold]
        model = fit(training, domain=domain)
        for s in samples:
            if groups[s["task"]] == fold:
                scores.append(
                    dict(
                        **s,
                        fold=fold,
                        prior=model["threshold"],
                        prediction=yield37.predict(model, s["features"]),
                    )
                )
    return scores


def _report(scores) -> dict:
    n = len(scores)
    gains = sum(s["gain"] for s in scores)
    result: dict = dict(
        n=n,
        positive=gains,
        tasks=len({s["task"] for s in scores}),
        tasks_with_gain=len({s["task"] for s in scores if s["gain"]}),
        folds=len({s["fold"] for s in scores}),
    )
    for field in ("prior", "prediction"):
        brier = sum((s[field] - s["gain"]) ** 2 for s in scores) / n
        loss = -sum(math.log(s[field] if s["gain"] else 1 - s[field]) for s in scores) / n
        result[field] = dict(brier=round(brier, 8), log_loss=round(loss, 8))
    return result


def tune(scores):
    """Account for stopping; all later pages are unreachable after the first rejection."""
    low: dict[str, float] = {}
    sequence = []
    for row in sorted(scores, key=lambda r: (r["task"], r["at"])):
        task = row["task"]
        low[task] = min(low.get(task, 1.0), row["prediction"])
        sequence.append((low[task], row["gain"]))
    needed = sorted((p for p, gain in sequence if gain), reverse=True)
    if not needed:
        raise ValueError("no useful continuations")
    threshold = needed[math.ceil(len(needed) * TARGET_RECALL) - 1]
    kept = [gain for p, gain in sequence if p >= threshold]
    return dict(threshold=threshold, pages=len(kept), useful=sum(kept), target=TARGET_RECALL)


def train(samples, domain) -> tuple[dict, dict]:
    model = fit(samples, domain=domain)
    scores = crossfit(samples, domain)
    report = _report(scores)
    if domain == "esci":
        report["tuning"] = tune(scores)
        model["threshold"] = report["tuning"]["threshold"]
    else:
        admitted = [r for r in scores if r["prediction"] >= r["prior"]]
        report["above_fold_prior"] = dict(n=len(admitted), useful=sum(r["gain"] for r in admitted))
    return model, dict(summary=report, scores=scores)


def fit_esci(rows, labels):
    """Return a standalone model suitable for yield37.forecast(..., model=model)."""
    return train(esci_samples(rows, labels), "esci")[0]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("domain", choices=("webmall", "esci"))
    cli.add_argument("source", type=Path, help="R33–35 outputs parent or ESCI train directory")
    cli.add_argument("dest", type=Path)
    args = cli.parse_args()
    if args.domain == "webmall":
        samples, counts = historical(args.source)
        provenance = dict(manifests=SOURCES, counts=counts)
    else:
        inputs = {}
        for name in ("train.jsonl", "train-labels.json"):
            inputs[name] = (args.source / name).read_bytes()
        rows = [json.loads(row) for row in inputs["train.jsonl"].splitlines()]
        labels = json.loads(inputs["train-labels.json"])
        samples = esci_samples(rows, labels)
        provenance = dict(
            hashes={k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()},
            queries=len(rows),
            page_size=PAGE_SIZE,
        )
    model, audit = train(samples, args.domain)
    audit.update(provenance=provenance, ridge=RIDGE)
    args.dest.mkdir(parents=True, exist_ok=True)
    for suffix, obj in [(".json", model), ("-audit.json", audit)]:
        with (args.dest / (args.domain + suffix)).open("x") as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.write("\n")
    print(model, audit["summary"])


if __name__ == "__main__":
    main()
