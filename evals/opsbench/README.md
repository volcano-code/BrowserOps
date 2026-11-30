# OpsBench v0.2

OpsBench is a deterministic business-task fixture contract for BrowserOps. The current seed set covers the first CRM + support-ticket operations workflow. It is not yet a full browser-agent benchmark and no agent success-rate claim is made.

## Current task set

The fixture `tasks.v0.json` contains eight tasks:

- customer lookup;
- customer-linked open-ticket retrieval;
- high-priority and inactivity filtering;
- proposal creation without a business side effect;
- approved follow-up creation and verification;
- rejected proposal with no side effect;
- idempotent proposal submission;
- conflicting idempotency-key payload rejection.

## Task contract

Each task contains:
- stable `task_id`;
- category;
- natural-language instruction;
- risk class;
- expected postconditions;
- grader identifier.

## Validation

```bash
uv run python evals/opsbench/validate_tasks.py
uv run pytest tests/test_opsbench.py -q
```

The validator checks task structure, unique IDs, allowed categories and risk labels, non-empty instructions, expected postconditions, and grader identifiers.

## Limitations

- These are deterministic API/business workflow tasks, not yet browser-execution tasks.
- The current fixture has no train/dev/held-out split.
- The grader names are contracts; only the API integration tests currently verify the implemented demo behavior.
- The benchmark must be expanded and independently graded before publishing success-rate comparisons.
