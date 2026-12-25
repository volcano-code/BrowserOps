"""Types for the immutable R33 registry used by replay and later task splits."""

from typing import TypedDict

from evals.miniwob import panels32 as panels32

class Case(TypedDict):
    task: str
    group: str
    seed: int

OLD: str
NEW: str
ARMS: tuple[str, ...]
UI: tuple[str, str]
ACTION_LIMIT: int
CALL_LIMIT: int
PAGES: int
LOCAL: str
CLOUD: str
SPECIFIC: str
CHEAPEST: str
CASES: dict[str, list[Case]]

def shop(family: str, index: int) -> Case: ...
def validate() -> None: ...
def cases(panel: str) -> list[dict]: ...
def arms(panel: str) -> tuple[str, ...]: ...
