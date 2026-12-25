"""Offline scoring for frozen Amazon ESCI candidate groups.

Only all37 sees complete lists. Its forecasts are measured on every continuation,
including those unreachable after the first denial in the gated policy. This
evaluator neither runs models nor infers outcomes for incomplete rankings.
"""

from __future__ import annotations

import math
from statistics import fmean

from evals.miniwob import panels37 as p
from evals.miniwob import rank37

# Number of useful continuations / all continuations on the frozen train split,
# reproduced by train37.esci_samples. The deployment cutoff is a different value.
PRIOR = 378 / 408
# Upstream train.py and the integer rel mapping plus trec_eval command in
# prepare_trec_eval_files.py disagree on S and C. Expose both gain mappings.
GAINS = {
    "linear": {"E": 1.0, "S": 0.1, "C": 0.01, "I": 0.0},
    "script": {"E": 1.0, "S": 0.01, "C": 0.1, "I": 0.0},
}


def ratio(a, b):
    return a / b if b else None


def wilson(hits, n):
    """Two-sided 95% Wilson score interval for single-run query successes."""
    z = 1.959963984540054
    d = n + z**2
    mid = (hits + z**2 / 2) / d
    half = z * math.sqrt(hits * (1 - hits / n) + z**2 / 4) / d
    return [0 if hits == 0 else mid - half, 1 if hits == n else mid + half]


def ndcg(order, truth, gains):
    """Full-length linear-gain nDCG. A group with zero ideal DCG gets zero."""

    def dcg(values):
        return math.fsum(v / math.log2(i + 2) for i, v in enumerate(values))

    scores = [gains[truth[k]] for k in order]
    best = dcg(sorted(scores, reverse=True))
    return dcg(scores) / best if best else 0.0


def rankings(case, row, truth):
    """The lexical ablation retains rank37's term and identifier bonuses."""
    sparse = rank37.rank(case["query"], case["items"], dense=False)
    lexical = [case["items"][item["index"]]["id"] for item in sparse]
    full = row["ranked"]
    pick = row["pick"]
    # Invalid responses do not silently count as E@1; their list falls back
    # to the unmodified hybrid order for this secondary ranking diagnostic.
    model = [pick, *(k for k in full if k != pick)] if pick else full
    return {
        name: dict(
            bm25=ndcg(lexical, truth, gains),
            hybrid=ndcg(full, truth, gains),
            model=ndcg(model, truth, gains),
        )
        for name, gains in GAINS.items()
    }


def project(case, truth, row):
    source = [item["id"] for item in case["items"]]
    seen, ranked, pick = row["visible"], row["ranked"], row["pick"]
    arm = row["arm"]
    if not seen or source[: len(seen)] != seen or (seen != source and len(seen) % p.SIZE):
        raise ValueError("non-prefix or partial page")
    if sorted(seen) != sorted(ranked):
        raise ValueError("ranking is not a permutation of visible products")
    if pick != "" and pick not in ranked[: p.TOP]:
        raise ValueError("unobserved choice")
    pages = math.ceil(len(seen) / p.SIZE)
    full = math.ceil(len(source) / p.SIZE)
    forecasts = row["forecasts"]
    if arm in ("first", "single37"):
        if pages != 1 or forecasts or (arm == "first" and ranked != seen):
            raise ValueError("unexpected continuation")
    elif arm in (p.NEW, "sparse37", "all37"):
        expected = pages - 1 + (pages < full)
        if len(forecasts) != expected or (arm == "all37" and pages != full):
            raise ValueError("missing forecasts or incomplete full ranking")
        for page, f in enumerate(forecasts, 1):
            if type(f["allow"]) is not bool or type(f["value"]) not in (int, float):
                raise ValueError("invalid forecast")
            if not 0 <= f["value"] <= 1:
                raise ValueError("invalid probability")
            if arm != "all37" and f["allow"] != (page < pages):
                raise ValueError("gate did not determine the visible prefix")
    else:
        raise ValueError("unknown arm")
    exact = {k for k, v in truth.items() if v == "E"}
    extra = [
        len(exact.intersection(seen[start : start + p.SIZE]))
        for start in range(p.SIZE, len(seen), p.SIZE)
    ]
    label = truth.get(pick, "")
    total = len(source)
    result: dict = dict(
        row,
        total=total,
        seen=len(seen),
        pages=pages,
        required=len(exact),
        listed=len(exact.intersection(seen)),
        top5=len(exact.intersection(ranked[: p.TOP])),
        valid=int(bool(pick)),
        hit=int(label == "E"),
        label=label,
        first_e=next((i for i, k in enumerate(ranked, 1) if k in exact), None),
        extra=pages - 1,
        useful=sum(n > 0 for n in extra),
        extra_e=sum(extra),
        blocked=sum(not f["allow"] for f in forecasts),
    )
    if arm == "all37":
        result.update(ndcg=rankings(case, row, truth), next_e=extra)
    return result


def summarize(rows):
    totals = {
        k: sum(row[k] for row in rows)
        for k in (
            "valid",
            "hit",
            "total",
            "seen",
            "required",
            "listed",
            "top5",
            "pages",
            "extra",
            "useful",
            "extra_e",
            "blocked",
        )
    }
    n = len(rows)
    hits = totals["hit"]
    with_e = sum(row["required"] > 0 for row in rows)
    return dict(
        **totals,
        n=n,
        e1=hits / n,
        ci95=wilson(hits, n),
        coverage=ratio(totals["listed"], totals["required"]),
        recall5=ratio(totals["top5"], totals["required"]),
        with_e=with_e,
        no_e=n - with_e,
        e1_eligible=ratio(hits, with_e),
        seen_hit=sum(row["listed"] > 0 for row in rows),
        top5_hit=sum(row["top5"] > 0 for row in rows),
        rank_hit=sum(row["first_e"] == 1 for row in rows),
        forecasts=sum(len(row["forecasts"]) for row in rows),
        avg_pages=totals["pages"] / n,
        labels={k: sum(row["label"] == k for row in rows) for k in GAINS["linear"]},
    )


def paired(new, other):
    """Two-sided exact McNemar test on discordant binary outcomes."""
    if not new or new.keys() != other.keys():
        raise ValueError("unmatched queries")
    n = len(new)
    win = sum(new[k]["hit"] > other[k]["hit"] for k in new)
    loss = sum(new[k]["hit"] < other[k]["hit"] for k in new)
    both = sum(new[k]["hit"] and other[k]["hit"] for k in new)
    diff = win + loss
    tail = sum(math.comb(diff, i) for i in range(min(win, loss) + 1))
    return dict(
        n=n,
        win=win,
        loss=loss,
        both=both,
        neither=n - both - diff,
        delta=(win - loss) / n,
        p=min(1.0, 2 * tail / 2**diff),
    )


def gate(arms):
    """Compare one-step errors and cumulative losses after an actual stopping point."""
    brier = []
    baseline = []
    positive = rejected = false_reject = affected = 0
    skipped = skipped_useful = skipped_e = 0
    first_denials = first_false = 0
    for uid, full in arms["all37"].items():
        decisions = [(f["allow"], f["value"]) for f in full["forecasts"]]
        cutoff = next((i for i, (keep, _) in enumerate(decisions) if not keep), len(decisions))
        for arm in (p.NEW, "sparse37"):
            prefix = arms[arm][uid]
            actual = [(f["allow"], f["value"]) for f in prefix["forecasts"]]
            if prefix["extra"] != cutoff or actual != decisions[: cutoff + 1]:
                raise ValueError("unmatched gate prefixes")
        missed = full["next_e"][cutoff:]
        skipped += len(missed)
        skipped_e += sum(missed)
        skipped_useful += sum(v > 0 for v in missed)
        first_denials += bool(missed)
        first_false += bool(missed and missed[0])
        affected += any(missed)
        for (allow, score), count in zip(decisions, full["next_e"], strict=True):
            gain = int(count > 0)
            brier.append((score - gain) ** 2)
            baseline.append((PRIOR - gain) ** 2)
            positive += gain
            rejected += not allow
            false_reject += not allow and gain
    return dict(
        n=len(brier),
        positive=positive,
        prior=PRIOR,
        brier=fmean(brier) if brier else None,
        prior_brier=fmean(baseline) if baseline else None,
        rejected=rejected,
        false_reject=false_reject,
        first_denials=first_denials,
        first_false=first_false,
        skipped=skipped,
        skipped_useful=skipped_useful,
        skipped_e=skipped_e,
        affected=affected,
    )


def evaluate(rows: list[dict], labels: dict, cases: list[dict]) -> dict:
    """Score complete paired arms. R1 is evaluated only on the registered prefix."""
    queries = {case["id"]: case for case in cases}
    if not cases or len(queries) != len(cases) or queries.keys() != labels.keys():
        raise ValueError("unpaired queries")
    for uid, case in queries.items():
        ids = [item["id"] for item in case["items"]]
        if (
            not 0 < len(ids) <= p.PAGES * p.SIZE
            or any(not k for k in ids)
            or len(ids) != len(set(ids))
            or set(ids) != labels[uid].keys()
            or not set(labels[uid].values()) <= GAINS["linear"].keys()
        ):
            raise ValueError("invalid candidate group")
    by_engine: dict = {}
    if not rows:
        raise ValueError("missing rows")
    for row in rows:
        engine, arm, uid = row["engine"], row["arm"], row["id"]
        if engine not in ("qwen", "r1") or arm not in p.EXTERNAL or uid not in queries:
            raise ValueError("unregistered row")
        trials = by_engine.setdefault(engine, {k: {} for k in p.EXTERNAL})[arm]
        if uid in trials:
            raise ValueError("duplicate trial")
        trials[uid] = project(queries[uid], labels[uid], row)

    summary, pairs, scores, gates, bridge = {}, {}, {}, {}, {}
    scored = []
    for engine, arms in sorted(by_engine.items()):
        ids = list(queries) if engine == "qwen" else list(queries)[: p.LARGE_CASES]
        if any(trials.keys() != set(ids) for trials in arms.values()):
            raise ValueError("incomplete paired arms")
        scored.extend(arms[arm][uid] for uid in ids for arm in p.EXTERNAL)
        summary[engine] = {arm: summarize(list(trials.values())) for arm, trials in arms.items()}
        pairs[engine] = {
            arm: paired(arms[p.NEW], trials) for arm, trials in arms.items() if arm != p.NEW
        }
        scores[engine] = {
            scale: {
                method: fmean(r["ndcg"][scale][method] for r in arms["all37"].values())
                for method in ("bm25", "hybrid", "model")
            }
            for scale in GAINS
        }
        gates[engine] = gate(arms)
    if len(by_engine) == 2:
        for arm, large in by_engine["r1"].items():
            small = {k: by_engine["qwen"][arm][k] for k in large}
            bridge[arm] = paired(large, small)
    return dict(rows=scored, summary=summary, pairs=pairs, bridge=bridge, ndcg=scores, gate=gates)
