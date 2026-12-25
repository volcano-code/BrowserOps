"""Four project-authored transfer scenarios on the pinned offline TodoMVC site.

These are new compositions, not part of Microsoft's upstream test suite.
The checker runs in the host. It compares ordered checkpoints against rendered
and persisted state. No checkpoint, next action or technical selector is fed
back to the agent. Only strict completion terminates an episode.
"""

from __future__ import annotations

from dataclasses import dataclass

from evals.miniwob import todo29


@dataclass(frozen=True)
class Check:
    items: tuple[str, ...]
    checked: tuple[int, ...] = ()
    view: str = "All"
    editing: int = -1
    draft: str = ""
    operation: str = "click"
    argument: str = ""
    control: str = ""

    def reached(self, state: dict, op: str, arg: str, selector: str) -> bool:
        return (
            op == self.operation
            and arg == self.argument
            and (not self.control or self.control == selector)
            and (self.editing == -1 or state.get("value") == self.draft)
            and todo29.matches(state, self.items, self.checked, self.view, self.editing)
        )


@dataclass(frozen=True)
class Scenario:
    items: tuple[str, ...]
    instruction: str
    checkpoints: tuple[Check, ...]

    @property
    def goal(self) -> str:
        names = ", ".join(f'"{title}"' for title in self.items)
        return f"Add these todos in order: {names}. Press Enter after each. {self.instruction}"

    @property
    def stages(self) -> tuple[Check, ...]:
        additions = tuple(
            Check(self.items[:i], operation="press", argument="Enter", control=".new-todo")
            for i in range(1, len(self.items) + 1)
        )
        return additions + self.checkpoints


A = ("post the letters", "refill the kettle")
B = ("plan the menu", "polish the table", "sort the plates", "wash the cups")
C = ("print the outline", "pack the projector")
REVISION = "print the agenda"
UPDATED = (REVISION, C[1])
D = ("label the boxes", "charge the camera", "test the lamp", "close the window")

SCENARIOS = {
    "transfer-a": Scenario(
        A,
        f'Mark "{A[0]}" as completed. Visit Completed, then Active, then return to All.',
        (
            Check(A, (0,)),
            Check(A, (0,), "Completed"),
            Check(A, (0,), "Active"),
            Check(A, (0,), "All"),
        ),
    ),
    "transfer-b": Scenario(
        B,
        f'Mark "{B[3]}" as completed. Then mark "{B[1]}" as completed. '
        'Click "Clear completed". Show the Active view.',
        (
            Check(B, (3,)),
            Check(B, (1, 3)),
            Check((B[0], B[2]), control=".clear-completed"),
            Check((B[0], B[2]), view="Active"),
        ),
    ),
    "transfer-c": Scenario(
        C,
        f'Double-click "{C[0]}" to edit it. Replace its text with "{REVISION}". '
        f'Press Tab to save. Mark "{REVISION}" as completed. Show the Completed view.',
        (
            Check(C, editing=0, draft=C[0], operation="dblclick"),
            Check(C, editing=0, draft=REVISION, operation="fill", argument=REVISION),
            Check(
                UPDATED,
                operation="press",
                argument="Tab",
                control=".todo-list li:nth-child(1) .edit",
            ),
            Check(UPDATED, (0,)),
            Check(UPDATED, (0,), "Completed"),
        ),
    ),
    "transfer-d": Scenario(
        D,
        f'Mark "{D[2]}" as completed. Visit Active, then return to All. Uncheck "{D[2]}".',
        (
            Check(D, (2,)),
            Check(D, (2,), "Active"),
            Check(D, (2,), "All"),
            Check(D),
        ),
    ),
}
CASES = [{"task": name, "seed": 2951 + i, "group": "transfer"} for i, name in enumerate(SCENARIOS)]


class Transfer(todo29.Todo):
    def __init__(self, task: str):
        if task not in SCENARIOS:
            raise ValueError("unknown transfer scenario")
        self.scenario = SCENARIOS[task]
        self.stages = self.scenario.stages
        # Reuse the unchanged site's lifecycle and observation adapter only.
        # Its base constructor requires a valid upstream scenario name.
        super().__init__(todo29.TASKS[0])

    def _observe(self, error: str = "") -> dict:
        obs = super()._observe(error)
        obs["goal"] = self.scenario.goal
        return obs

    def step(self, command: str) -> tuple[dict, float, bool, bool, dict]:
        if self.done:
            raise ValueError("no active episode")
        op, key, value = todo29.decode(command, self.live)
        selector = self.live[key]
        locator = self.page.locator(selector)
        error = ""
        try:
            if op in {"click", "focus", "dblclick", "hover"}:
                getattr(locator, op)()
            elif op in {"fill", "press"}:
                getattr(locator, op)(value)
            else:
                raise ValueError("no select element")
            self.page.wait_for_function("""() => {
                const a = document.querySelector('.filters .selected');
                return !a || a.hash === location.hash;
            }""")
        except (self.action_error, ValueError):
            error = "control_action_failed"
        if not error:
            state = self.page.evaluate(todo29.GRADE)
            if self.stages[self.phase].reached(state, op, value, selector):
                self.phase += 1
                self.done = self.phase == len(self.stages)
        return (
            self._observe(error),
            float(self.done),
            self.done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": int(self.done)}},
        )


def make(task: str):
    return Transfer(task), todo29.flatten
