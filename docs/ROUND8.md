# Round 8 — Chromium isolation and independent host egress

Round 8 adds a mandatory rootless Linux boundary around Chromium for authenticated
queue attempts. The browser can read reviewed application endpoints through a
host-owned broker while its own network namespace has no route to the host or the
outside network. The agent still has only read tools. Human-approved local writes
continue through the separate Round 7 application service.

## Trust boundary

| Component | Placement and authority |
|---|---|
| Supervisor and Python attempt | Trusted host; queue leases, current identity checks, deadlines, lifecycle and evidence |
| Model gateway and Playwright driver | Trusted host; model credentials and browser CDP control |
| HTTP broker | Trusted host; fixed application credentials, exact reviewed request policy, bounded responses |
| Independent grader | Trusted host; reads the workspace database independently of the browser |
| Chromium and descendants | Separate user, PID, network, mount, IPC and UTS namespaces; no host data mounts or credential environment |
| Application and databases | Trusted host; normal authenticated access controls and durable local operations |

```mermaid
flowchart TD
    Agent["Trusted agent runtime"] --> Gateway["Model gateway"]
    Agent --> Driver["Playwright driver"]
    Driver <--> Browser["Isolated Chromium"]
    Driver --> Broker["Read-only HTTP broker"]
    Broker --> API["Authenticated application"]
    API --> DB["Workspace database"]
    Agent --> Grader["Independent grader"]
    Grader --> DB
```

The driver and browser communicate through inherited anonymous CDP pipes. Network
responses are read on the host and fulfilled over that connection. The browser
cannot select a host filesystem mount, supply credentials to the broker, or turn
on an unrestricted network route. Python execution, the Node driver, the model
gateway and the grader are **not** inside this sandbox and remain trusted.

## Mandatory Linux profile

`browserops_browser.sandbox.BubblewrapBrowserLaunch` prepares a private, host-only
launcher and a fixed profile. Preparation runs a real namespace probe, rather than
inferring support from the presence of `bwrap`. The probe checks that all six
namespace identities differ from the host, the sandbox UID/GID are 65534, effective
capabilities are empty, and `no_new_privs` is set.

The launcher:

- uses non-setuid bubblewrap as an unprivileged host user;
- unshares user, PID, network, IPC and UTS namespaces; bubblewrap supplies the mount namespace;
- disables further user namespaces and drops all capabilities;
- exposes `/usr`, required legacy runtime paths, font configuration, loader cache,
  and the selected Chromium distribution as read-only mounts;
- creates private `/proc`, `/dev`, a 512 MiB `/tmp` and a 64 MiB `/dev/shm`;
- rewrites the browser profile/cache paths into private temporary storage;
- removes the inherited environment and retains only fixed runtime settings;
- preserves stdio and the two local CDP pipe descriptors, closing other inherited descriptors;
- starts a new session, binds lifetime to its parent, and tears down descendants
  with the PID namespace when its supervising process dies.

The working directory, evidence directory, workspace database and configured
control/workspace data roots are protected paths. The profile resolves symlinks and
rejects any intersection between those paths and its read-only mount roots. A
workspace placed under `/usr`, or a Chromium bundle placed inside the working
repository, is rejected before launch. Keep application code, data and evidence in
separate host directories outside the mounted runtime trees; use Playwright's
normal browser cache for Chromium. Other secrets must also stay outside those
explicit runtime mounts. The host administrator and installed runtime remain trusted.

Secure mode accepts an actual Chromium ELF executable in a recognized distribution
with `icudtl.dat`; a shell wrapper such as `/usr/bin/chromium` is not an accepted
secure executable. `BROWSEROPS_CHROMIUM_EXECUTABLE` may select a compatible browser
bundle but cannot replace the mandatory isolation profile.

The inherited resource limits are CPU 120 seconds **per process**, 512 open files
per process, 512 processes for the host UID, 64 MiB per output file, and zero core
dump bytes. They are partial resource controls. They do not provide an aggregate
memory limit, per-attempt cgroup PID quota, disk accounting for the host runtime,
or a complete denial-of-service boundary. A deployment needs separate service and
cgroup limits for those guarantees.

Normal shutdown removes the private host launcher/specification directory. A hard
kill that prevents Python cleanup can leave those host-only temporary files, along
with Playwright's host-side temporary metadata. They contain no credentials and
are outside Chromium's mounts; host temporary-file retention remains an operational
responsibility. Namespace teardown proves descendant/private-tmpfs cleanup, not
erasure of every trusted-host diagnostic file.

Chromium's nested user-namespace/setuid sandbox is disabled inside this profile;
the enforced boundary is the outer bubblewrap profile. The CDP implementation,
trusted driver, browser binaries and Linux kernel remain part of the attack surface.
This is not a VM or a claim of safety against every native browser or kernel exploit.

## Chromium binary selection

Default isolated headless sessions resolve the `chromium-headless-shell` entry
from the currently installed Playwright driver's browser registry. This follows
Playwright's native headless browser selection. The public
`playwright.chromium.executable_path` identifies the regular Chromium bundle;
passing it explicitly to a headless launch previously selected regular Chromium.
Headed sessions retain the regular Chromium selection. An explicit
`executable_path` or `BROWSEROPS_CHROMIUM_EXECUTABLE` still takes precedence and
must satisfy the same ELF, bundle and protected-path checks.

The adapter consults the installed driver's registry through its bundled Node
runtime. It does not install a browser, search other cache revisions or fall back
to another binary when the selected entry or executable is missing. Such a failure
ends secure startup with `browser_isolation_unavailable`. The registry is an
internal Playwright interface, so the adapter and its tests must be reviewed when
the locked Playwright dependency is updated. Isolation preflight and the benchmark
binary hash use the same selector as the actual headless attempts.

The binary-selection correction leaves the bubblewrap profile, resource limits
and required namespace checks unchanged. Its effect on the four-worker benchmark
requires a new cloud measurement; see [Round 9](ROUND9.md#recorded-cloud-investigations).

## Independent egress policy

`browserops_browser.egress.ReadOnlyEgressBroker` accepts only a URL and method. It
checks exact origin, reviewed path, permitted query parameters and GET/HEAD itself,
even after the Playwright route callback has checked the request. It also checks
HTTPX's serialized URL to catch differences introduced by URL normalization.

The broker injects only host-configured Authorization and workspace headers for
that exact origin. Page headers, request bodies, browser cookies, ambient proxy
settings and environment authentication are not accepted. Redirects and retries
are disabled. No `route.fetch()` or `route.continue_()` fallback remains in the
controlled browser's request path.

Default request limits are eight concurrent requests and a ten-second total
deadline, including time waiting for a concurrency slot and closing a response.
The decoded body is capped at 2,000,000 bytes; compressed input is also capped.
The broker requests identity encoding and supports bounded gzip or zlib-deflate
responses. Other or stacked encodings, incomplete streams and concatenated
compressed streams fail closed. It filters response headers, discards cookies,
and removes redirect, refresh, authentication and proxy control headers.

Failures use stable `egress_*` codes. Raw upstream exception text and credentials
are not copied into the audit. A failed broker request is aborted; Chromium is
never asked to fetch the URL directly. WebSockets remain disallowed, and the
network namespace independently prevents direct host/external connections.

Allowed origins and their DNS configuration are trusted operator decisions. This
is a broker for reviewed application read endpoints, not a general-purpose URL
proxy. GET alone cannot prove that an arbitrary external endpoint has no side
effects. The independent database grader still checks the known local application's
business state.

## Secure worker integration and failures

The secure supervisor places workspace capabilities and protected paths on a
private stdin pipe to its trusted attempt. The existing authenticated database
binding check still runs before any browser or model invocation. The attempt then
requires `isolation="bubblewrap"`; model decisions and task JSON cannot change it.

A missing dependency, incompatible executable, protected-path overlap, denied
kernel capability or failed Chromium launch ends the task with
`browser_isolation_unavailable`. There is no retry through an unisolated browser
and no automatic switch to demo mode. The supervisor retires the attempt capability
and records the terminal result using the existing lease/fencing contract.

Every controlled session writes `isolation-report.json`. Its top-level `enforced`
becomes true only after Chromium successfully launches through the mandatory
profile and establishes CDP. The nested profile describes preparation and namespace
preflight; its `enforced=false` deliberately does not claim that preparation alone
launched a browser. Stable startup errors are recorded without raw launch logs.

The direct synthetic `demo`, `eval`, `run`, and explicitly anonymous demo workers
continue to use `isolation="none"`. They still use the independent HTTP broker but
do not claim a kernel boundary. Authenticated work must go through the secure
workspace queue.

## Host setup and preflight

A supported deployment needs Linux, an unprivileged account, Python 3.12, bubblewrap
0.9 or later, Playwright's Chromium bundle, and permission to create the required
rootless namespaces. An administrator may need to enable the distribution's
application-specific bubblewrap profile. Installing a package inside a container
cannot override restrictions imposed by its outer host.

For the Ubuntu 24.04 CI profile, the setup is:

```bash
sudo apt-get update
sudo apt-get install -y bubblewrap apparmor-profiles apparmor-utils
sudo install -m 0644 /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/bwrap-userns-restrict
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
uv sync --locked --dev
uv run playwright install --with-deps chromium
uv run python scripts/check_browser_isolation.py
```

The standard `playwright install --with-deps chromium` command installs both the
regular Chromium bundle and its headless shell. The latter is required for the
default isolated headless path; no additional CI installer option is needed.

This loads the packaged bubblewrap-specific profile. It does not disable AppArmor,
change global user-namespace restriction settings, make bubblewrap setuid, run the
worker as root, or give Chromium the host network. Existing administrator policy
must be reviewed when installing on a shared host; the CI runner is ephemeral.

The preflight command writes `artifacts/isolation/preflight.json` and returns a
nonzero exit status if the required profile cannot be prepared. A passing preflight
is not a browser test. Run the actual acceptance suite next:

```bash
BROWSEROPS_REQUIRE_ISOLATION=1 uv run pytest -q -m isolation
```

On an unsupported editing host, ordinary unit checks can run separately:

```bash
uv run pytest -q -m 'not browser and not isolation'
```

Without the strict environment variable, actual kernel/browser isolation tests may
skip on an unsupported local host. Cloud CI sets the variable, so missing kernel
support is a test failure, never a successful skip. Codespaces or other nested
containers may lack the required host policy; use a supported Linux runner for the
actual boundary tests.

## Evidence and acceptance

The cloud workflow pins Ubuntu 24.04, records distribution package/profile versions,
runs preflight, then runs the complete suite including actual Chromium and kernel
tests. `browserops-round8-evidence` retains the JUnit report, screenshots, kernel
facts and fixture evaluation for seven days. The preflight report records the
workflow commit and run ID. Inspect the latest revision's runs and artifacts.

The isolation acceptance includes:

| Probe | Required observation |
|---|---|
| Reviewed read | Real network-isolated Chromium receives host-brokered content and a screenshot |
| Credential boundary | Upstream receives the fixed capability; page, cookies and evidence do not |
| Route bypass | An additional browser context has no HTTP/WebSocket hooks; direct navigation, fetch and WebSocket to a live host canary fail |
| Positive controls | Both probe contexts receive local-network permission for the exact test origin; unisolated Chromium reaches the same canaries, ruling out a broken server or browser permission rejection |
| Files and environment | Host canary files, source repository, host PID root and secret environment are absent; runtime mounts remain read-only |
| Pipe and lifecycle | CDP descriptors remain usable; unrelated descriptors close; killing the actual bubblewrap parent reaps the namespace descendants |
| Secure queued run | Authenticated task completes through isolated Chromium, independently matches host DB records, leaves business state unchanged, and has a valid journal |
| Missing dependency | A real secure child reports the stable failure, performs no insecure fallback, and loses its retired capability |

Unit and loopback HTTP/TCP tests also cover request-policy bypass attempts,
credential scoping, redirect refusal, cookies, proxy/NETRC poisoning, compression
limits, slow responses, cancellation, concurrency and connection cleanup. These
provider-free tests do not measure language-model quality or production traffic.

## Remaining work

Production deployment needs aggregate resource/service limits, operational
monitoring, patch management, durable evidence retention and a deployment-specific
threat review. Broader task support, external-connector reconciliation, live-model
comparison and a narrow approved-write agent contract remain separate milestones.
Round 8 does not add autonomous writes or extend the Round 7 SQLite transaction to
remote systems.

## Primary implementation references

- [Bubblewrap profile and security model](https://github.com/containers/bubblewrap/blob/main/README.md)
- [Bubblewrap 0.9 options](https://github.com/containers/bubblewrap/blob/v0.9.0/bwrap.xml)
- [Ubuntu 24.04 AppArmor profile package files](https://packages.ubuntu.com/noble-updates/all/apparmor-profiles/filelist)
- [AppArmor upstream bubblewrap profile](https://gitlab.com/apparmor/apparmor/-/blob/master/profiles/apparmor/profiles/extras/bwrap-userns-restrict)
- [Playwright network routing](https://playwright.dev/docs/network)
