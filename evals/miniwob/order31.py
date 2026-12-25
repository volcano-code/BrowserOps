"""Recover original message order after canonical journal key sorting."""

import hashlib
from pathlib import Path

from evals.miniwob import research31


def request(entry, goal):
    data = entry["data"]
    fields = entry["fields"]
    keys = ["current", "other_sites", "query", "results", "remaining", "collected"]
    flags = [
        "query",
        "inspect",
        "next_site",
        "mode",
        *sorted(k for k in fields if k.startswith("@")),
    ]
    if not data.keys() <= set(keys) or not fields.keys() <= set(flags):
        raise ValueError("unknown request fields")
    return research31.request(
        entry["stage"],
        goal,
        {k: data[k] for k in keys if k in data},
        {k: fields[k] for k in flags if k in fields},
    )


def same(files, current):
    if files == current:
        return True
    # Only the verifier changed after the first six episodes. Reconstruct
    # the prior runner byte for byte and still require all other digests.
    old = "c24a12677c9f8e86c50a5abdbb88ee2528a2059e9f3a22d650ce15d83447d03d"
    if files != {**current, "follow31.py": old}:
        return False
    buf = Path(__file__).with_name("follow31.py").read_bytes()
    edits = [
        (b"    order31,\n", b""),
        (
            b"order31.request(entry, goal)",
            b'research31.request(entry["stage"], goal, entry["data"], entry["fields"])',
        ),
        (b'order31.same(h["files"], sources())', b'h["files"] == sources()'),
    ]
    for new, original in edits:
        if buf.count(new) != 1:
            return False
        buf = buf.replace(new, original)
    return hashlib.sha256(buf).hexdigest() == old
