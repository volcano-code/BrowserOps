# Cloud-first development

## Principle

GitHub is the source of truth. Implement and validate ordinary application behavior in cloud development environments and GitHub-hosted CI. Use the local RTX 5090 workstation only for final deployment, GPU-backed local model experiments, and browser/hardware checks that cannot be reproduced on hosted runners.

## Current cloud workflow

1. Create a feature branch from the latest development branch.
2. Implement a small, reviewable vertical slice.
3. Push commits to GitHub.
4. Let GitHub Actions run Python tests, Ruff, Pyright, and OpsBench validation.
5. Review CodeQL and Dependabot findings.
6. Open a draft PR with user value, tests, and safety implications.
7. Merge only after CI and review gates pass.

## Codespaces

The repository includes `.devcontainer/devcontainer.json`.

1. Open the repository on GitHub.
2. Choose **Code → Codespaces → Create codespace on** the feature branch.
3. Wait for the devcontainer to run `uv sync --locked --dev`.
4. Follow [Round 6 secure provisioning](ROUND6.md#start-a-secure-development-workspace)
   to create an administrator and workspace. Set `BROWSEROPS_PUBLIC_ORIGIN` to the
   exact HTTPS origin of the forwarded private port 3100 and leave insecure HTTP off.
5. Start `uv run python -m browserops_demo`, open that private HTTPS origin, and sign in.
6. Check the [Round 8 host requirements](ROUND8.md#host-setup-and-preflight) and run
   `uv run python scripts/check_browser_isolation.py`. A nested container may deny
   the required namespaces even when bubblewrap is installed. Use a supported Linux
   runner for secure worker acceptance if preflight fails; there is no insecure fallback.
7. On a supported host, start a worker with the same data directory and `--workspace WORKSPACE_ID`.

Codespaces availability, machine types, and included usage depend on the user's GitHub plan and organization policy. If Codespaces is unavailable, GitHub Actions remains the cloud CI path.

## GitHub Actions

The Cloud CI workflow runs on pushes, pull requests, and manual dispatch. It pins
Ubuntu 24.04, installs the distribution's bubblewrap/AppArmor profile without
disabling global host restrictions, and performs:

- locked Python dependency installation;
- real rootless kernel preflight and mandatory Chromium isolation tests with
  `BROWSEROPS_REQUIRE_ISOLATION=1` (unavailable support fails instead of skipping);
- pytest unit, identity, permission, isolation, worker, and real Chromium integration tests;
- Ruff lint;
- Pyright type checking;
- OpsBench fixture validation, provider-free read-only evaluation, and journal replay;
- fixture-only secure worker benchmarks at 1/2/4 workers, independent answer and
  artifact verification, real cancellation and natural lease recovery after SIGKILL;
- JavaScript syntax and captured workbench/security screenshots;
- Python bytecode compilation.

CodeQL runs on pushes, pull requests, and a weekly schedule. Dependabot checks Python and GitHub Actions dependencies weekly.

## What cloud CI can and cannot prove

Cloud CI verifies deterministic API behavior, data persistence, static analysis,
fixture integrity, and the implemented Chromium namespace boundary on that runner.
Round 8 includes raw browser network/file probes after route-hook bypass, positive
unisolated browser controls, descriptor isolation, and parent-death tests.
Round 9 adds per-commit runtime observations and real fault recovery measurements.
The gate checks correctness and bounded completion; it does not enforce a speed
threshold on hosted runners. Default P95/P99 values are maxima of only 12 measured
samples per concurrency level, not production tail-latency guarantees. See
[the measurement protocol](ROUND9.md) for exact boundaries and failure accounting.

It does not prove:
- GPU inference performance on RTX 5090 D;
- behavior against every external enterprise website;
- production OAuth/SSO, MFA, or infrastructure isolation beyond the tested application and Chromium boundary;
- safety of arbitrary websites or untrusted browser tasks;
- model quality or paid-provider behavior;
- aggregate cgroup memory/PID quotas or the configuration of a different production host.

Those require dedicated staging or local acceptance tests.

The `browserops-round9-evidence` artifact retains JUnit, screenshots,
`artifacts/isolation` kernel/browser facts, provider-free evaluation results, and
the runtime benchmark's reports, raw samples and whitelisted attempt evidence for
seven days. Private benchmark databases/control state are not exported. Inspect
artifacts and CodeQL for the same latest commit; preflight
records the workflow commit/run ID and does not itself claim a launched browser.

## Release and artifact strategy

When the deployable runtime is ready:
- build an OCI image in GitHub Actions;
- publish versioned images to GHCR;
- attach test and benchmark reports to GitHub Releases;
- deploy through a protected GitHub Environment;
- prefer OIDC over long-lived cloud credentials when the deployment target supports it.

GHCR publishing and deployment are intentionally not enabled because production packaging, operational controls, and deployment acceptance remain future milestones.
