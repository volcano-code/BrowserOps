# Round 2 — Controlled Browser Agent

## Goal

Move from a manually operated CRM demo to the first real browser-execution vertical slice, while keeping all business writes disabled in the browser agent.

## Delivered in this round

- Playwright dependency and `browserops_browser` package.
- Strict Pydantic action schema with only `navigate`, `observe`, `read_text`, `select_option`, and `screenshot`.
- Per-run browser, context, and page lifecycle.
- Explicit HTTP(S) origin allowlist.
- Request routing that aborts requests to non-allowlisted origins.
- Action evidence with timestamps, summaries, and SHA-256 hashes.
- Bounded deterministic runner with a maximum action count.
- GitHub-hosted Chromium installation in Cloud CI.
- Browser E2E tests against the CRM demo.

## Important limitations

- This is a deterministic read-only harness, not yet an LLM-driven autonomous agent.
- The origin allowlist is an application-level control, not a hardened network sandbox. Browser process isolation and network egress enforcement remain required before untrusted pages or production credentials are allowed.
- `select_option` only changes the demo UI's local filter controls; no business write action exists in this executor.
- Evidence is currently held in memory and screenshot files in the run artifact directory; durable immutable evidence storage is a later milestone.
- Same-origin checks do not replace DNS/IP-level SSRF protection or container network policy.

## Acceptance

- Browser E2E opens the local CRM workspace.
- It filters high-priority customers with 14+ inactive days.
- It reads the rendered customer worklist and confirms the expected synthetic customer.
- It captures a screenshot and evidence record.
- It rejects an unapproved origin.
- It rejects actions not represented by the schema.
- The runner rejects plans above its configured step budget.
