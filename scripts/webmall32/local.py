"""Deploy the pinned WebMall WordPress backups on localhost using Docker.

Read-only shopping tasks only. No benchmark task, expected answer or model is
needed to provision these stores. Run as the unprivileged workspace owner.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

REVISION = "2697d35cdfcfedcf1ade89b7ad86722db8daa8a7"
PREFIX = "browserops-wm32"
LABEL = "browserops.study=r32"
NGINX = "nginx@sha256:f0727776f9401cbf050049551a438f4a5343b007220b14c9432af54a0bb9a849"
WP = "bitnami/wordpress@sha256:d9c20f162561c469ac1509400eb3a44bee7f2d4732dfdce36957ae3e80c9288e"
# MariaDB version recorded in data/mariadb_upgrade_info. Bitnami latest is a
# different major version and cannot safely use these binary database dumps.
DB = "mariadb@sha256:49117dcc565cf51aa57ac5fca59ab31213402ff0eae6ffc13c46a37b938f7e4b"
ES = (
    "docker.elastic.co/elasticsearch/elasticsearch@sha256:"
    "d118fc05cfa714a4577731384ec8b08fe7e70c203a6949b0581e0f6ebe54b0af"
)
BACKUP = "https://data.dws.informatik.uni-mannheim.de/webmall/backup/"
FORM_SHA = "93eb6e8e8313f12f6b5f9949612c59a9ed6cc81de1c3e4bf6508cdfd36e474b6"
SHOPS = (1, 2, 3, 4)
DB_SHA = (
    "63827a168d1f7a114ad423efdfc828252a787fb2d7a84469e6c2f1351fbcfe33",
    "5c6151292e1608d78c1f3234db625c2b5f3074caa3fbee6dd9e6638bffecc90f",
    "4cb17e52053bdcb235b1173d0d24e27202cfe2cfb1722ca8ca9ad6ea199ac93a",
    "9eeb890e27da4edf1d7c18ee63d94e2e137b7a0d0bbc60c98352e259833b8e9a",
)
WP_SHA = (
    "4f4f26b28a00ebbe35aadc876f925b53d3938d19b08d9e3a27c72a887fb12ee0",
    "4861059ca35f446acb2004d6e3bdeb25506990bd2facce9c5d862710965fdd6c",
    "ae38bc877ef7c4230d0d029f5f8ad9eb609cc1b2ef7bc531fa02f85561d67811",
    "31ab5065aea6ce9eb334023a7973a70431e2215c5e3087d0f379855ba0effc11",
)
ARCHIVE_SHA = {
    **{f"mariadb_data_shop{i}.tar.gz": d for i, d in enumerate(DB_SHA, 1)},
    **{f"wordpress_data_shop{i}.tar.gz": d for i, d in enumerate(WP_SHA, 1)},
}
CONFIG_SHA = {
    1: "caa13b0247ad2731c2e4011f68968f24c20be420825b883764ebf7ab8aa04a84",
    2: "5680fc39dfdeb6bfa8027f193950c1ff1ba46a7ec8e95e814e9aff545b18f805",
    3: "e8e659c21b7c1fa06fd4568e5d786487ba2d26282dd429ff06c7e3df3b91f0cd",
    4: "be6763cbe3cb165f2e8a4b6075cd986fe648b427713fb4a2b40ed9a265cf46af",
}


def docker(*args, quiet=False):
    result = subprocess.run(
        ["docker", *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if quiet else None,
        check=True,
    )
    return result.stdout.strip()


def name(kind):
    return f"{PREFIX}-{kind}"


def bindings(kind):
    static = {
        "form": {"front/index.html": "/usr/share/nginx/html/index.html"},
        "proxy": {"front/shops.conf": "/etc/nginx/conf.d/default.conf"},
        "es": {"data/es": "/usr/share/elasticsearch/data"},
    }
    if kind in static:
        return static[kind]
    for i in SHOPS:
        if kind == f"db{i}":
            return {f"data/db{i}/data": "/var/lib/mysql"}
        if kind == f"wp{i}":
            return {f"data/wp{i}": "/bitnami/wordpress"}
    raise ValueError("unknown service")


def check_workspace(kind, info, work):
    # Compare host and container mount paths, including the pre-existing
    # deployment which predates the workspace check. Reject unexpected binds.
    root = work.resolve()
    expected = {
        (str(root / relative), destination) for relative, destination in bindings(kind).items()
    }
    actual = {(m["Source"], m["Destination"]) for m in info["Mounts"] if m["Type"] == "bind"}
    if kind in {f"wp{i}" for i in SHOPS} and actual != expected:
        # Only an exact pair of legacy mounts, under the same work root, is valid.
        i = int(kind[2:])
        expected.update(
            {
                (str(root / f"private/db{i}"), "/run/secrets/localdb"),
                (str(root / f"private/bootstrap{i}"), "/run/secrets/bootstrap"),
            }
        )
    if actual != expected or any(
        not Path(src).exists() or Path(src).resolve() != Path(src) for src, _ in expected
    ):
        raise ValueError(
            f"container {name(kind)} belongs to another work directory "
            "or has inconsistent bind mounts"
        )


def preflight(work):
    # Check every reserved name before starting a stopped container, creating
    # a directory or writing a marker, even for --shops with a partial set.
    services = ["form", "proxy", "es", *(f"db{i}" for i in SHOPS), *(f"wp{i}" for i in SHOPS)]
    for kind in services:
        exists(kind, inspect_only=work)


def exists(kind, resource="container", *, inspect_only=None):
    identifier = PREFIX if resource == "network" else name(kind)
    result = subprocess.run(
        ["docker", resource, "inspect", identifier, "--format", "{{json .}}"],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        if "No such" not in result.stderr:
            raise RuntimeError(f"Docker could not inspect {identifier}")
        return False
    info = json.loads(result.stdout)
    config = info.get("Config", info)
    if (config.get("Labels") or {}).get("browserops.study") != "r32":
        raise ValueError(f"unrelated {resource} already exists: {identifier}")
    if resource == "network":
        if not info["Internal"]:
            raise ValueError("network must be internal")
    else:
        check_workspace(kind, info, inspect_only if inspect_only is not None else Path.cwd())
        if not all(
            row["HostIp"] == "127.0.0.1"
            for collection in (info["HostConfig"]["PortBindings"] or {}).values()
            for row in collection
        ):
            raise ValueError("non-local port")
        if inspect_only is None and info["State"]["Status"] != "running":
            docker("start", identifier)
    return True


def launch(kind, memory, cpus, *args, network=PREFIX):
    print(f"Starting {kind}", flush=True)
    return docker(
        "run",
        "--detach",
        "--network",
        network,
        "--name",
        name(kind),
        "--label",
        LABEL,
        "--memory",
        f"{memory}m",
        "--cpus",
        str(cpus),
        "--pids-limit=320",
        "--log-opt=max-size=4m",
        "--log-opt=max-file=2",
        *args,
    )


def free_space():
    if shutil.disk_usage(".").free < 3 * 1024**3:
        raise RuntimeError("less than 3 GiB available on working volume")


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def fetch(filename):
    free_space()
    folder = Path("backup")
    folder.mkdir(exist_ok=True)
    archive = folder / filename
    if archive.is_file():
        return archive
    part = folder / (filename + ".part")
    print(f"Fetching {filename}", flush=True)
    subprocess.run(
        [
            "curl",
            "--silent",
            "--show-error",
            "--fail",
            "--location",
            "--retry",
            "4",
            "--retry-delay",
            "10",
            "--continue-at",
            "-",
            "--speed-limit",
            "1024",
            "--speed-time",
            "180",
            "--output",
            str(part),
            BACKUP + filename,
        ],
        check=True,
    )
    subprocess.run(["gzip", "-t", str(part)], check=True)
    part.rename(archive)
    return archive


def restore(kind, i, download):
    family = {"db": "mariadb", "wp": "wordpress"}[kind]
    filename = f"{family}_data_shop{i}.tar.gz"
    folder = Path("data") / f"{kind}{i}"
    if folder.exists():
        return folder.resolve()
    archive = fetch(filename) if download else Path("backup") / filename
    if not archive.is_file():
        raise FileNotFoundError(archive)
    if archive.is_symlink() or sha(archive) != ARCHIVE_SHA[filename]:
        raise ValueError(f"unexpected WebMall archive: {filename}")
    free_space()
    folder.parent.mkdir(exist_ok=True, parents=True)
    staging = Path(tempfile.mkdtemp(prefix=f"{folder.name}.staging.", dir=folder.parent))
    # Accept data only. Never extract devices, absolute paths or links.
    size = 0
    with tarfile.open(archive, mode="r|gz") as source:
        for member in source:
            size += member.size
            if not (member.isreg() or member.isdir()) or size > 3 * 1024**3:
                raise ValueError(f"unexpected archive member: {member.name}")
            source.extract(member, staging, filter="data")
    if kind == "db":
        version = (staging / "data/mariadb_upgrade_info").read_text().strip()
        if not version.startswith("11.4.5-"):
            raise ValueError(f"incompatible MariaDB backup: {version}")
    elif not (staging / "wp-content/plugins/woocommerce/woocommerce.php").is_file():
        raise ValueError("no WooCommerce plugin in WordPress volume")
    Path("data", f"{kind}{i}.sha256").write_text(f"{ARCHIVE_SHA[filename]}  {archive}\n")
    staging.rename(folder)
    return folder.resolve()


def origin(i):
    return f"http://localhost:{18080 + i}"


def proxy():
    # Only nginx has a second interface for localhost port forwarding.
    # The database, WordPress and search containers cannot access the internet.
    blocks = []
    for i in SHOPS:
        blocks.append(f"""server {{
            listen {18080 + i};
            resolver 127.0.0.11 valid=5s ipv6=off;
            location / {{
                limit_except GET {{ deny all; }}
                set $wordpress {name(f"wp{i}")};
                proxy_pass http://$wordpress:8080;
                proxy_set_header Host localhost:{18080 + i};
                proxy_set_header X-Forwarded-Proto http;
                proxy_buffer_size 64k;
                proxy_buffers 8 64k;
                proxy_read_timeout 60s;
            }}
        }}""")
    path = Path("front/shops.conf").resolve()
    path.write_text("\n".join(blocks))
    path.chmod(0o644)
    options = [p for i in SHOPS for p in ("-p", f"127.0.0.1:{18080 + i}:{18080 + i}")]
    launch(
        "proxy",
        64,
        0.75,
        *options,
        "-v",
        f"{path}:/etc/nginx/conf.d/default.conf:ro",
        NGINX,
        network="bridge",
    )
    docker("network", "connect", PREFIX, name("proxy"))


def initialize(up, subnet):
    if not exists(None, "network"):
        docker(
            "network",
            "create",
            "--internal",
            "--driver",
            "bridge",
            "--subnet",
            subnet,
            "--label",
            LABEL,
            PREFIX,
        )
    if sha(up / "index.html") != FORM_SHA:
        raise ValueError("different WebMall submission form")
    Path("front").mkdir(exist_ok=True)
    if not exists("form"):
        page = Path("front/index.html").resolve()
        shutil.copyfile(up / "index.html", page)
        page.chmod(0o644)
        launch(
            "form",
            48,
            0.5,
            "-p",
            "127.0.0.1:18085:80",
            "-v",
            f"{page}:/usr/share/nginx/html/index.html:ro",
            NGINX,
            network="bridge",
        )
    if not exists("es"):
        es = Path("data/es").resolve()
        es.mkdir(exist_ok=True, parents=True)
        launch(
            "es",
            1280,
            1.5,
            "--network-alias",
            "WebMall_elasticsearch",
            "--network-alias",
            "elasticsearch",
            "--user",
            f"{os.getuid()}:0",
            "-e",
            "discovery.type=single-node",
            "-e",
            "xpack.security.enabled=false",
            "-e",
            "ingest.geoip.downloader.enabled=false",
            "-e",
            "ES_JAVA_OPTS=-Xms512m -Xmx512m -XX:ActiveProcessorCount=2",
            "-v",
            f"{es}:/usr/share/elasticsearch/data",
            ES,
        )
    if not exists("proxy"):
        proxy()


def database(i, download):
    if exists(f"db{i}"):
        return
    folder = restore("db", i, download)
    launch(
        f"db{i}",
        320,
        0.75,
        "--network-alias",
        f"mariadb_shop{i}",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{folder}/data:/var/lib/mysql",
        DB,
        "--socket=/tmp/mysql.sock",
        "--pid-file=/tmp/mysql.pid",
        "--innodb-buffer-pool-size=64M",
        "--skip-log-bin",
        "--max-connections=24",
        "--performance-schema=0",
    )


def local_config(up, i, folder):
    source = up / "deployed_wp_config_local" / f"shop_{i}.php"
    if sha(source) != CONFIG_SHA[i]:
        raise ValueError("unexpected upstream WordPress configuration")
    config = source.read_text().replace(f"SHOP{i}_PORT_PLACEHOLDER", str(18080 + i))
    defaults = f"""define( 'EP_HOST', 'http://WebMall_elasticsearch:9200' );
define( 'EP_INDEX_PREFIX', 'shop{i}_' );
define( 'WP_AUTO_UPDATE_CORE', false );
define( 'DISABLE_WP_CRON', true );
"""
    marker = "require_once ABSPATH"
    if config.count(marker) != 1:
        raise ValueError("unexpected wp-config")
    config = config.replace(marker, defaults + marker)
    path = folder / "wp-config.php"
    # Create the pinned fixture's configuration privately, including on retry.
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as handle:
        handle.write(config)
    os.replace(handle.name, path)


# Bitnami needs two bootstrap files. Materialize them only on the container's
# private tmpfs, using its existing fixture configuration on every restart.
# No credential values travel through docker arguments, logs or host-side copies.
WP_START = r"""set -eu
umask 077
php <<'PHP'
<?php
$cfg = file_get_contents('/bitnami/wordpress/wp-config.php');
if (!preg_match("/define\(\s*'DB_PASSWORD',\s*'([^']+)'/", $cfg, $match)) {
    exit(1);
}
if (file_put_contents('/run/secrets/localdb', $match[1]) !== strlen($match[1]) ||
    file_put_contents('/run/secrets/bootstrap', bin2hex(random_bytes(32))) !== 64) {
    exit(1);
}
PHP
exec /opt/bitnami/scripts/wordpress/entrypoint.sh /opt/bitnami/scripts/apache/run.sh
"""


def wordpress(up, i, download):
    if exists(f"wp{i}"):
        return
    folder = restore("wp", i, download)
    local_config(up, i, folder)
    launch(
        f"wp{i}",
        896,
        1.25,
        "--network-alias",
        f"wordpress_shop{i}",
        "--user",
        f"{os.getuid()}:0",
        "--group-add",
        str(os.getgid()),
        "-e",
        f"WORDPRESS_DATABASE_HOST=mariadb_shop{i}",
        "-e",
        "WORDPRESS_DATABASE_NAME=bitnami_wordpress",
        "-e",
        "WORDPRESS_DATABASE_USER=bn_wordpress",
        "-e",
        "WORDPRESS_DATABASE_PASSWORD_FILE=/run/secrets/localdb",
        "-e",
        "WORDPRESS_AUTO_UPDATE_LEVEL=none",
        "-e",
        "WORDPRESS_HOSTNAME=localhost",
        "-e",
        "WORDPRESS_PASSWORD_FILE=/run/secrets/bootstrap",
        "--tmpfs",
        f"/run/secrets:rw,noexec,nosuid,nodev,size=64k,uid={os.getuid()},mode=0700",
        "-v",
        f"{folder}:/bitnami/wordpress",
        "--entrypoint",
        "/bin/bash",
        WP,
        "-c",
        WP_START,
    )


def elastic(path, payload=None):
    args = ()
    if payload is not None:
        args = ("-H", "Content-Type: application/json", "-XPUT", "-d", json.dumps(payload))
    return json.loads(
        docker(
            "exec",
            name("es"),
            "curl",
            "-fsS",
            "--max-time",
            "20",
            f"http://localhost:9200/{path}",
            *args,
        )
    )


def await_service(test, description):
    for _ in range(60):
        try:
            if test():
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(2)
    raise TimeoutError(description)


def search_ready():
    await_service(lambda: elastic("")["version"]["number"] == "8.10.2", "Elasticsearch")
    # Absolute watermarks keep headroom on large shared host volumes.
    settings = {
        "cluster.routing.allocation.disk.watermark." + name: f"{size}gb"
        for name, size in (("low", 6), ("high", 5), ("flood_stage", 4))
    }
    if not elastic("_cluster/settings", {"persistent": settings})["acknowledged"]:
        raise RuntimeError("Elasticsearch watermarks")


def prepare(i):
    def cli(*args, plugins=False):
        knobs = [] if plugins else ["--skip-plugins", "--skip-themes"]
        return docker(
            "exec", name(f"wp{i}"), "wp", "--path=/opt/bitnami/wordpress", *knobs, *args, quiet=True
        )

    def ready():
        return cli("option", "get", "siteurl") == origin(i)

    marker = Path("data") / f"prepared{i}.json"
    await_service(ready, f"WordPress {i}")
    index = f"shop{i}_-localhost{18080 + i}-post-1"
    if marker.exists():
        try:
            if elastic(index + "/_count")["count"] > 0:
                return
        except subprocess.CalledProcessError:
            pass
    print(f"Mapping upstream URLs for shop {i}", flush=True)
    adjustments = {}
    # Some archived local URLs contain two ports, including shop 3's
    # background image. Collapse those after mapping the original origins.
    for old in (
        f"https://webmall-{i}.informatik.uni-mannheim.de",
        f"http://localhost:808{i}",
        f"{origin(i)}:808{i}",
        f"{origin(i)}:8004",
    ):
        count = cli(
            "search-replace",
            old,
            origin(i),
            "--all-tables",
            "--report-changed-only",
            "--format=count",
        )
        adjustments[old] = int(count)
    cli("cache", "flush")
    print(f"Indexing shop {i}", flush=True)
    # Never initialize an index belonging to a different site or server.
    if cli("config", "get", "EP_INDEX_PREFIX") != f"shop{i}_":
        raise ValueError("unexpected index prefix")
    if cli("config", "get", "EP_HOST") != "http://WebMall_elasticsearch:9200":
        raise ValueError("unexpected index server")
    result = cli(
        "elasticpress",
        "sync",
        "--setup",
        "--yes",
        "--per-page=100",
        "--stop-on-error",
        plugins=True,
    )
    if "Success: Sync complete" not in result:
        raise RuntimeError("sync incomplete")
    elastic(index + "/_settings", {"index": {"number_of_replicas": 0}})
    await_service(lambda: elastic(index + "/_count")["count"] > 0, "empty index")
    marker.write_text(json.dumps({"index": index, "replacements": adjustments}, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--webmall", type=Path, required=True)
    parser.add_argument("--shops", type=int, choices=SHOPS, nargs="*", default=SHOPS)
    parser.add_argument("--subnet", default="172.19.32.0/27")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--db-only", action="store_true")
    args = parser.parse_args()
    up = args.webmall.resolve() / "docker_all"
    actual = subprocess.check_output(["git", "-C", str(up), "rev-parse", "HEAD"], text=True)
    if actual.strip() != REVISION:
        raise ValueError("unexpected WebMall revision")
    if os.getuid() == 0:
        raise RuntimeError("use an unprivileged workspace owner")
    preflight(args.work)
    args.work.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.work.stat().st_mode & 0o077:
        raise RuntimeError("work directory must be private")
    os.chdir(args.work)
    initialize(up, args.subnet)
    search_ready()
    for i in args.shops:
        database(i, args.download)
        if not args.db_only:
            wordpress(up, i, args.download)
            prepare(i)


if __name__ == "__main__":
    main()
