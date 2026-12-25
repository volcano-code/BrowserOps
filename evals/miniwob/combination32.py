"""New workflows on R30's simulated three-site server. No change to the oracle."""

import random

from evals.miniwob import cross30, variant30


def workflow(task: str, seed: int):
    rng = random.Random(f"{task} {seed}")
    digits = iter(rng.sample(range(110, 999), 30))
    if task == "new-concert":
        titles = ["Night Atlas", "Night Chorus", "Atlas Quartet", "Atlas Night"]
        fields = ("Hall name", "Artist code", "Event ID")
        final = ("Row block", "Hall name", "Ticket set", "Producer")
        retain = "Producer"
        receipt = ("Ticket set", "Row block")
        first, last, option = "Reserve seats", "Log tickets", ""
    elif task == "new-print":
        titles = ["Harbor Journal", "River Journal", "River Review", "Harbor Review"]
        fields = ("Issue ref", "Press crew")
        final = ("Batch", "Issue ref", "Editor", "Shelf")
        retain = "Editor"
        receipt = ("Shelf", "Batch")
        first, last, option = "Schedule print", "Record delivery", "Proof copy"
    else:
        raise ValueError("unknown workflow")
    rng.shuffle(titles)
    records = {
        title: {
            f"Old {fields[0]}": f"OLD-{next(digits)}",
            **{
                name: f"{rng.choice(['Blue', 'Green', 'Gold'])} {next(digits)}"
                for name in [*fields, retain]
            },
        }
        for title in titles
    }
    target = rng.choice(titles)
    slip = {
        f"Prior {receipt[0]}": f"OLD-{next(digits)}",
        **{k: f"Q{next(digits)}-R" for k in receipt},
    }
    goal = (
        f'Use the record for "{target}". Retain {retain} for the final step. '
        f'Choose "{first}" and enter the current {", ".join(fields)}. '
        + (f'Check "{option}". ' if option else "")
        + f'Submit, then use the new receipt and original record to "{last}". '
        f"Enter {', '.join(final)} and save."
    )
    return cross30.Spec(goal, target, records, fields, final, slip, first, last, option)


def make(task):
    from unittest.mock import patch

    # Reuse the exact host-side field and navigation checks from R30.
    class Host(variant30.Variant):
        def reset(self, *, seed):
            with patch.object(variant30, "workflow", workflow):
                return super().reset(seed=seed)

    host = Host(variant30.TASKS[0])
    host.task = task
    return host, cross30.todo29.flatten
