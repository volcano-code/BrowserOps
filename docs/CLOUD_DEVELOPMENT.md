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
4. Start the demo:

```bash
uv run python -m browserops_demo
```

5. Open the forwarded private port 3100.

Codespaces availability, machine types, and included usage depend on the user's GitHub plan and organization policy. If Codespaces is unavailable, GitHub Actions remains the cloud CI path.

## GitHub Actions

The Cloud CI workflow runs on pushes, pull requests, and manual dispatch. It performs:

- locked Python dependency installation;
- pytest unit and API integration tests;
- Ruff lint;
- Pyright type checking;
- OpsBench fixture validation;
- Python bytecode compilation.

CodeQL runs on pushes, pull requests, and a weekly schedule. Dependabot checks Python and GitHub Actions dependencies weekly.

## What cloud CI can and cannot prove

Cloud CI can verify deterministic API behavior, data persistence tests, static analysis, fixture integrity, and build-time checks.

It does not prove:
- GPU inference performance on RTX 5090 D;
- behavior against every external enterprise website;
- production OAuth, SSO, or tenant isolation;
- safety of arbitrary websites or untrusted browser tasks;
- model quality or paid-provider behavior;
- production browser isolation unless the sandbox is exercised in CI.

Those require dedicated staging or local acceptance tests.

## Release and artifact strategy

When the deployable runtime is ready:
- build an OCI image in GitHub Actions;
- publish versioned images to GHCR;
- attach test and benchmark reports to GitHub Releases;
- deploy through a protected GitHub Environment;
- prefer OIDC over long-lived cloud credentials when the deployment target supports it.

GHCR publishing and deployment are intentionally not enabled in this first round because the current demo is not yet a production-ready service.
