# Single-host deployment

This profile installs the built BrowserOps wheel on **Ubuntu 24.04, Python 3.12,
systemd**, with a dedicated non-root account. The API and one worker instance per
workspace share a local SQLite data directory. Install and run it from a release
bundle or a checkout whose exact commit has passed the release acceptance job.
The GitHub Actions artifact is a candidate build, not an automatically published
release or production deployment.

The supported layout is:

| Path | Purpose and ownership |
|---|---|
| `/opt/browserops/venv` | Root-owned installed Python environment |
| `/opt/browserops/browsers` | Root-owned Playwright Chromium bundle |
| `/etc/browserops/browserops.env` | Operator configuration, root:browserops, 0640 |
| `/var/lib/browserops` | Service working directory, browserops:browserops, 0700 |
| `/var/lib/browserops/data` | Identity, workspaces, queues, evidence and captures |
| `/var/lib/browserops/preflight-WORKSPACE.json` | Last worker start's kernel preflight |

The services bind the API to loopback. Configure HTTPS termination in a separate
reverse proxy, then set both public and worker origins to that exact reachable
HTTPS origin. BrowserOps has no certificate provisioning or reverse-proxy
installer. The worker uses the existing origin and workspace-binding checks.

## 1. Prepare the host

Install Python 3.12 with venv support and complete the
[Round 8 bubblewrap/AppArmor setup](../docs/ROUND8.md#host-setup-and-preflight).
The distribution bubblewrap executable must be non-setuid. Nested containers
that prohibit unprivileged namespaces are not supported by this profile. Never
disable the secure worker's isolation requirement to make preflight pass.

Create the dedicated account once, adapting account provisioning to your host:

```bash
sudo useradd --system --user-group --home-dir /var/lib/browserops \
  --shell /usr/sbin/nologin browserops
sudo install -d -o root -g root -m 0755 /opt/browserops
sudo install -d -o root -g browserops -m 0750 /etc/browserops
sudo install -d -o browserops -g browserops -m 0700 /var/lib/browserops
sudo /usr/bin/python3.12 -m venv /opt/browserops/venv
```

Use the host interpreter in `/usr/bin`; `ProtectHome=yes` intentionally hides
interpreters placed in an administrator's home directory. The application,
browser bundle and private data must stay in separate directory trees.

## 2. Install the candidate wheel and locked dependencies

Verify the release manifest's hashes against a separately trusted copy of its
commit and manifest before installing. Use the dependency export and wheel from
the **same** candidate build; do not resolve new versions during deployment.

```bash
sudo /opt/browserops/venv/bin/python -m pip install \
  --require-hashes -r runtime-requirements.txt
sudo /opt/browserops/venv/bin/python -m pip install --no-deps \
  browserops-0.1.0-py3-none-any.whl
sudo env PLAYWRIGHT_BROWSERS_PATH=/opt/browserops/browsers \
  /opt/browserops/venv/bin/playwright install --with-deps chromium
```

The dependency export is derived from `uv.lock`. The wheel includes the four
runtime packages, workbench static assets and the public versioned evaluation
suite. The acceptance contracts are part of `browserops_agent.acceptance`.
The following commands work without a source checkout:

```bash
/opt/browserops/venv/bin/browserops-agent --help
/opt/browserops/venv/bin/browserops-admin --help
/opt/browserops/venv/bin/browserops-evidence --help
/opt/browserops/venv/bin/browserops-isolation --help
/opt/browserops/venv/bin/browserops-api --help
```

The release job verifies installation and real API/worker execution outside the
repository. `browserops-agent eval` uses the packaged public suite by default;
`--suite PATH` still selects an explicit external suite. Fixture runs do not call
a model. Enabling a real provider is a separate operator decision and may incur
charges.

## 3. Configure and provision

```bash
sudo install -o root -g browserops -m 0640 deploy/browserops.env.example \
  /etc/browserops/browserops.env
sudoedit /etc/browserops/browserops.env
```

Replace the example HTTPS origin. Keep secure mode, loopback listening, reload
disabled and model access disabled for the initial acceptance. The environment
file uses systemd `EnvironmentFile` syntax: plain assignments, no shell `export`,
command substitutions or variable expansion. Do not source an unreviewed file as
shell code. Keep service credentials out of unit command lines and repository
files. No default account or password is installed.

Provision through the installed host-only command. These commands use the same
trusted data directory as the service; the password is prompted privately:

```bash
sudo -u browserops /opt/browserops/venv/bin/browserops-admin \
  --data-dir /var/lib/browserops/data user-create admin \
  --display-name "Workspace Administrator"
sudo -u browserops /opt/browserops/venv/bin/browserops-admin \
  --data-dir /var/lib/browserops/data workspace-create operations \
  --name Operations --owner admin
```

Only provision a workspace that is not already present. Provisioning is not an
upgrade or a backup-restore mechanism.

## 4. Start the services

```bash
sudo install -m 0644 deploy/systemd/browserops-api.service \
  /etc/systemd/system/browserops-api.service
sudo install -m 0644 deploy/systemd/browserops-worker@.service \
  /etc/systemd/system/browserops-worker@.service
sudo systemctl daemon-reload
sudo systemctl enable --now browserops-api.service
sudo systemctl enable --now browserops-worker@operations.service
sudo systemctl status browserops-api.service browserops-worker@operations.service
```

The worker instance name is the provisioned workspace ID; do not put credentials,
paths or shell syntax in it. This template starts one sequential worker for each
workspace instance. Additional workers and aggregate memory/PID budgets require
an explicitly measured host profile.

The worker's `ExecStartPre` runs the installed `browserops-isolation` command as
the service user. It checks the real namespace profile and selected Chromium
bundle. It does **not** launch Chromium, so complete one fixture task through the
authenticated workbench and inspect its verified result and downloaded evidence
before accepting a new host. The release gate performs that actual browser run.

Services use a private temporary directory, read-only system paths, inaccessible
home directories, no ambient capabilities and `NoNewPrivileges=yes`. The worker
still needs to create six Linux namespaces and the Node/Chromium runtimes need
executable memory. `RestrictNamespaces=yes`, `PrivateNetwork=yes` and
`MemoryDenyWriteExecute=yes` are incompatible with this profile. Do not copy those
settings from a generic web-service template without new acceptance tests.

The API keeps `ProtectKernelTunables` and `ProtectKernelLogs`. The worker
needs an unmasked procfs for its private PID namespace. The systemd masks add
locked mounts under /proc, and Bubblewrap 0.9 also needs to set the user
namespace limit inside its new namespace to disable further nesting. The
worker uses read-only /sys and blocks the syslog syscall. It relies on
the dedicated non-root UID and empty capability sets for host procfs
permissions. This differs from masking host procfs files. Keep the host's
namespace settings unchanged. The installed gate checks effective, bounding
and ambient capabilities and compares the host limit before and after tasks.

`KillMode=mixed` first signals the main process, allowing the worker to stop its
attempt and seal available evidence. After the 30-second stop timeout, systemd
kills remaining unit processes. A forced shutdown may leave a lease to expire or
evidence needing reconciliation. Restart policy does not make business writes
safe to retry and does not provide multi-host scheduling.

## 5. Observe, upgrade and recover

```bash
sudo journalctl -u browserops-api.service -u browserops-worker@operations.service
```

Service logs can contain task result data. Control journal access and retention
alongside private database backups and original capture directories. The evidence
vault's retention policy does not delete journal entries, capture files, backups
or downloaded copies.

The root liveness endpoint only reports that the application can respond. Use the
workspace administrator's operations status/readiness/metrics endpoints for
queue, worker and evidence information; refer to
[Round 13](../docs/ROUND13.md) for their authentication and interpretation.
Do not expose administrator session credentials as public scrape parameters.

Before an upgrade, stop **every** worker instance and the API, take the documented
offline backup, install the candidate from its verified manifest, and rerun host
acceptance. SQLite volumes must remain on supported local storage; this profile
does not add replication, a network filesystem deployment, scheduled backups,
automatic schema rollback or an unattended production rollout. Restore into a
new destination and validate it before selecting it as the service data path.

The build and installed-service acceptance are tested on the declared CI host.
TLS, firewall, disk durability, log access, backup destinations and capacity need
acceptance on the actual deployment host.

### Reference behavior

- [systemd execution environment and sandbox settings](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html)
- [systemd process termination](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html)
- [Hatch build file selection](https://hatch.pypa.io/latest/config/build/)
