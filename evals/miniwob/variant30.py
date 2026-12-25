"""Independent follow-up cases on the same synthetic R30 three-site infrastructure.

Both workflows require a source value that is unused on the intermediate site.
The final POST combines two source fields and two fields from a receipt that
also displays a distractor. Routes, storage probes and verdicts come from
cross30. The case definition is never included in a controller request.
"""

from __future__ import annotations

import random

from evals.miniwob import cross30

TASKS = ("variant-exhibit", "variant-survey")
CASES: list[dict] = [
    dict(task=task, seed=seed, group="cross_transfer") for seed in (3051, 3052) for task in TASKS
]


def workflow(task: str, seed: int) -> cross30.Spec:
    if task not in TASKS:
        raise ValueError("unknown variant")
    rng = random.Random(f"{task}.{seed}")
    numbers = iter(rng.sample(range(100, 1000), 36))
    records = {}
    if task == TASKS[0]:
        titles = ["River Glass", "River Grass", "Winter Glass", "Winter Grass"]
        venues = ["North Gallery", "East Gallery", "West Hall", "South Hall"]
        owners = ["Robin Lee", "Ash Taylor", "Mira Fox", "Dale Young"]
        rng.shuffle(venues)
        rng.shuffle(owners)
        for title, venue, owner in zip(titles, venues, owners, strict=True):
            records[title] = {
                "Former ID": f"EX-{next(numbers)}-Q",
                "Curator": owner,
                "Gallery": venue,
                "Exhibit ID": f"EX-{next(numbers)}-Q",
            }
        service = ("Exhibit ID", "Gallery")
        archive = ("Policy code", "Curator", "Exhibit ID", "Cover zone")
        option = ""
        first, last = "Arrange cover", "Record insurance"
        proof = {
            "Cover zone": f"Blue {next(numbers)}",
            "Draft code": f"PC-{next(numbers)}",
            "Policy code": f"PC-{next(numbers)}",
        }
        rng.shuffle(titles)
        title = titles[1 if seed % 2 else 3]
        goal = (
            f'Arrange insurance for "{title}". Open its file and keep the original Exhibit ID, '
            'Gallery and Curator. Use "Arrange cover" to submit the Gallery and Exhibit ID. '
            'From the receipt, take the Policy code and Cover zone. Under "Record insurance", '
            "enter those two values and the original Curator and Exhibit ID, then click Save."
        )
    else:
        titles = ["South Inlet A", "North Inlet A", "South Inlet B", "North Inlet B"]
        teams = ["Red Coral", "Wild Moss", "Sea Fern", "Pale Sand"]
        rng.shuffle(teams)
        for title, team in zip(titles, teams, strict=True):
            records[title] = {
                "Zone ref": f"ZN-{next(numbers)}",
                "Crew name": team,
                "Backup pier": f"E-{next(numbers)}",
                "Pier": f"E-{next(numbers)}",
                "Survey ID": f"SQ{next(numbers)}-W",
            }
        service = ("Pier", "Survey ID", "Crew name")
        archive = ("Zone ref", "Permit ID", "Gate", "Survey ID")
        option = "Field kit"
        first, last = "Reserve launch", "Register survey"
        proof = {
            "Permit ID": f"PM{next(numbers)}-N",
            "Gate": f"Gate {next(numbers)}",
            "Alternate gate": f"Gate {next(numbers)}",
        }
        rng.shuffle(titles)
        title = titles[2 if seed % 2 else 0]
        goal = (
            f'Choose "{title}" in the file list. Remember its Zone ref, Survey ID, Crew name '
            'and Pier. At "Reserve launch" copy the Crew name, Pier and Survey ID. '
            'Check Field kit before clicking Submit. Use "Register survey" to save the '
            "Gate and Permit ID from this receipt together with the original Survey ID "
            "and Zone ref. Finish with Save."
        )
    if seed % 2 == 0:
        service = service[::-1]
        archive = archive[::-1]
    return cross30.Spec(
        goal, title, {k: records[k] for k in titles}, service, archive, proof, first, last, option
    )


class Variant(cross30.CrossSite):
    def __init__(self, task: str):
        if task not in TASKS:
            raise ValueError("unknown variant")
        # Reuse only the common Chromium lifecycle, route handler, readback and judge.
        super().__init__(cross30.TASKS[0])
        self.task = task

    def reset(self, *, seed: int) -> tuple[dict, dict]:
        if hasattr(self, "context"):
            self.context.close()
        self.spec = workflow(self.task, seed)
        self.site = cross30.documents(self.spec)
        self.context = self.browser.new_context(
            offline=True, service_workers="block", viewport={"width": 760, "height": 540}
        )
        self.page = self.context.new_page()
        self.page.set_default_timeout(3000)
        self.context.route("**/*", self._route)
        self.done = self.source_seen = self.receipt_seen = False
        self.isolated = self.unique = True
        self.urls = []
        self.origins = []
        self.requests = []
        self.posts = []
        self.page.goto(cross30.SOURCE + "/")
        return self._observe(), {}


def make(task: str):
    return Variant(task), cross30.todo29.flatten
