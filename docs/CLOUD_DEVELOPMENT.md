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

The Cloud CI workflow runs on pushes, pull requests, and manual dispatch. It
schedules three independent jobs in parallel, each on a separate fresh Ubuntu 24.04
runner. All install locked Python dependencies, Chromium and the distribution's
bubblewrap/AppArmor profile without disabling global host restrictions. All
require the real rootless kernel preflight (the first two use `BROWSEROPS_REQUIRE_ISOLATION=1`,
and the release service fails its ExecStartPre if isolation is unavailable);
unavailable support fails the job.

The existing Playwright Chromium installation supplies both regular Chromium and
the headless shell. Default isolated headless attempts and preflight select the
headless shell from the currently installed driver's registry; an explicit
`BROWSEROPS_CHROMIUM_EXECUTABLE` remains supported. Missing selected binaries fail
closed, without another cache revision or an unisolated fallback. Review the
internal registry adapter when updating Playwright; see
[the binary-selection contract](ROUND8.md#chromium-binary-selection).

The test/evaluation job performs:

- pytest unit, identity, permission, isolation, worker, and real Chromium integration tests;
- Ruff lint;
- Pyright type checking;
- OpsBench fixture validation, 30 versioned public cases repeated three times with seed 11, and replay of all 90 journals;
- JavaScript syntax and captured workbench/security screenshots;
- real isolated execution followed by evidence export, fresh-database restore,
  permission/retention checks and separate portable ZIP verification (Round 12);
- Python bytecode compilation.

The independent runtime job runs fixture-only secure worker benchmarks at 1/2/4
workers, with 12 measured tasks at each level (36 total), the default 7-task warmup
allocation, one repetition of each fault probe and a 600-second total controller
deadline. It checks independent answers and artifacts, real cancellation and
natural lease recovery after SIGKILL. It does not depend on the test/evaluation
job and runs the full profile on its own runner. A failure in either job fails
Cloud CI; there is no numeric speed threshold or relaxed benchmark acceptance.
Round 10 additionally probes the real worker bearer through HTTP before the fault
and after committed cancellation or natural lease expiry/takeover. A remaining
TTL-live token row is reported separately from actual HTTP read authority. The
token is held only in private fixture memory and is never exported.

The installed-release job builds the wheel and hashed dependency export, creates
a clean non-editable environment under /opt, and starts the shipped systemd units
as a dedicated non-root account. It verifies installed imports/static files, live
task execution, aggregate monitoring, SIGKILL-to-stale readiness, maintenance-lock
refusal during API/idle-worker activity, and offline backup/restore after deleting
the original state. A fresh login, identical ZIP download and a new verified task
must work after restore. It also runs the packaged default public suite from a
directory outside the checkout. See [Round 13](ROUND13.md).

CodeQL runs on pushes, pull requests, and a weekly schedule. Dependabot checks Python and GitHub Actions dependencies weekly.

## What cloud CI can and cannot prove

Cloud CI verifies deterministic API behavior, data persistence, static analysis,
fixture integrity, and the implemented Chromium namespace boundary on that runner.
Round 8 includes raw browser network/file probes after route-hook bypass, positive
unisolated browser controls, descriptor isolation, and parent-death tests.
Round 9 adds per-commit runtime observations and real fault recovery measurements.
Round 10 adds lease-bound capability migration, cross-connection read/revocation
serialization, HTTP race tests and actual old-bearer denial. See [Round 10](ROUND10.md).
Round 11 adds customer/support joins, versioned business acceptance, authenticated
workbench-to-isolated-worker tests for both new goals, and a 30-case public
evaluation repeated three times. The repeated evaluation uses its own fresh
synthetic database and direct broker-controlled browser sessions; the separate
secure runtime job continues to exercise mandatory kernel isolation.
The gate checks correctness and bounded completion; it does not enforce a speed
threshold on hosted runners. Default P95/P99 values are maxima of only 12 measured
samples per concurrency level, not production tail-latency guarantees. See
[the measurement protocol](ROUND9.md) for exact boundaries and failure accounting.

Round 12 adds bounded, immutable evidence archives in the workspace database and
authenticated download/retention/audit acceptance. Its restore probe removes the
original workspace and capture tree before opening private SQLite backups in a
fresh application. Its expiry probe advances only the fixture's vault clock. This
does not establish cloud-object-storage replication, power-loss durability, full
data erasure, or a cryptographic signature over execution claims. See
[Round 12](ROUND12.md). Secure workers now perform host archive capture after
terminal commit and shutdown; that work can affect subsequent task scheduling.

The benchmark records resource snapshots around worker pools and batches, plus
cleanup counts and sanitized browser startup-stage diagnostics. Owned-process
observations run at a target interval of 100 milliseconds inside the measurement
window, so their overhead is included. Resource snapshots do not establish peak
UID process/thread counts, and missing cgroup statistics do not mean unlimited
resources. These diagnostics support investigation; they do not by themselves
confirm a resource-limit explanation for a failed run.

It does not prove:
- GPU inference performance on RTX 5090 D;
- behavior against every external enterprise website;
- production OAuth/SSO, MFA, or infrastructure isolation beyond the tested application and Chromium boundary;
- safety of arbitrary websites or untrusted browser tasks;
- model quality or paid-provider behavior;
- aggregate cgroup memory/PID quotas or the configuration of a different production host.

Those require dedicated staging or local acceptance tests.

The jobs retain four separate artifacts for seven days, preserving available
reports even when execution fails:

| Artifact | Contents |
|---|---|
| `browserops-round13-evidence` | JUnit, screenshots, kernel/browser facts, portable evidence ZIP/restore acceptance/audit export, and 90 provider-free evaluation records with journals |
| `browserops-round13-runtime` | Runtime benchmark reports, raw samples, fault authority probes and whitelisted attempt evidence |
| `browserops-round13-package` | Wheel, hashed dependency export, source/file manifest, deployment templates and documentation |
| `browserops-round13-release` | Installed-service/recovery report, aggregate status/metrics, synthetic before/after ZIPs and packaged-evaluation summaries |

Private benchmark databases, deployment backups and control state are not exported. Inspect all jobs,
their artifacts and CodeQL for the same latest commit; preflight records the
workflow commit/run ID and does not itself claim a launched browser. A fresh
runtime runner keeps preceding test/evaluation activity outside the benchmark
job. The fresh-runner investigation still reproduced a four-worker warmup failure
and produced strong thread/resource-pressure evidence under the existing 512
`RLIMIT_NPROC` budget, without directly logging the kernel's rejection cause.
The headless-shell selection correction kept that limit and the full benchmark
profile unchanged and passed both jobs at
[`f870fd6`](https://github.com/volcano-code/BrowserOps/actions/runs/47336467051).
See the
[recorded investigation](ROUND9.md#recorded-cloud-investigations) for the failed
run and the diagnostic limits.

## Release and artifact strategy

Round 13 produces a source-bound wheel candidate and verifies the native Linux
service profile. Build and dependency hashes are retained in the package manifest;
this is not signing or a public release. The runtime profile preserves existing
rootless Chromium isolation instead of assuming that a nested container permits
the required namespaces.

Future release work includes signed artifacts, a protected deployment environment,
external TLS/host acceptance, off-host backup policy and monitoring credentials.
An OCI profile or GHCR publishing requires its own isolation and lifecycle gate.
Neither image publishing nor production rollout is enabled by this CI change.
