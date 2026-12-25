"""Audit task quality separately, without editing frozen trials or pooling later tasks."""

import html
import json
import re
import unicodedata

from evals.miniwob import audit39, native35, panel39, supplement39
from evals.miniwob import panels38 as p

LOCKS = (
    (
        "ec3b7d6950512a72b081bf71b4e9a537083c73b51ddcd906cc7c1e131a02de80",
        "a441aa9dbae40999360a74269dff01cf1dc0db1e234dceecabd2b6869e86962e",
    ),
    (
        "e5f219f53b4975aab2b76a0ef91226c2a0d4157dffd5378648be46ff0dddac81",
        "97a3289543b5d9384d4af5f5c97c11fccfb1ad198e1d4af22102c802a784998c",
    ),
)


def norm(text):
    text = text.translate(
        str.maketrans({"–": "-", "—": "-", "“": '"', "”": '"', "″": '"', "×": "x"})
    )
    return " ".join(unicodedata.normalize("NFKC", html.unescape(text)).casefold().split())


def board_title(title: str) -> bool:
    """Pre-screen these board tasks only. Form factor and socket alone do not identify a board."""
    title = norm(title)
    if re.search(r"\b(case|chassis|enclosure|cooler|heatsink)\b", title):
        return False
    return bool(
        re.search(r"\b(motherboard|mainboard)\b", title)
        or (
            re.search(r"\b[abxhzw]\d{3}[a-z]?\b", title)
            and re.search(r"\bddr[345]\b", title)
            and re.search(r"\b(atx|matx|itx)\b", title)
        )
    )


def review(root):
    seen = set()
    issues = []
    for i, (directory, lock) in enumerate(
        ((root, panel39.LOCK), (root / "supplement", supplement39.LOCK))
    ):
        path = directory / "panel"
        if (
            p.manifest(path) != lock
            or tuple(p.sha(path / file) for file in ("inventory.json", "live.json")) != LOCKS[i]
        ):
            raise ValueError("unbound panel evidence")
        live = json.loads((path / "live.json").read_bytes())
        tasks = json.loads((path / "tasks.json").read_bytes())
        gold = json.loads((path / "gold.json").read_bytes())
        inventory = json.loads((path / "inventory.json").read_bytes())
        local = [t for t in tasks if t["family"] != "wdc"]
        if set(live) != {x["url"] for group in inventory for x in group}:
            raise ValueError("missing preflight")
        for task, group in zip(local, inventory, strict=True):
            uid = task["id"]
            refs = native35.references(task["goal"])
            urls = {row["url"] for row in group}
            if seen & urls or not set(refs + gold[uid]) <= urls or len(group) != len(urls):
                raise ValueError("incorrect or overlapping inventory")
            seen.update(urls)
            for row in group:
                item = live[row["url"]]
                if (
                    item["status"] != 200
                    or item["price"] != row["price"]
                    or norm(row["name"]) != norm(item["title"])
                ):
                    raise ValueError("catalogue drift")
            if task["family"] == "compatible" and (
                len(refs) != 1 or not board_title(live[refs[0]]["title"])
            ):
                issues.append(uid)
    return issues


def report(root, rows):
    issues = review(root)
    return dict(
        flagged=issues, excluding_flagged=audit39.group([r for r in rows if r["id"] not in issues])
    )
