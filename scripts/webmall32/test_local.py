"""No Docker changes, network requests, or real deployment inputs."""

import io
import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.webmall32 import local


def fixture_archive(root: Path) -> Path:
    target = root / "backup/mariadb_data_shop1.tar.gz"
    target.parent.mkdir()
    with tarfile.open(target, "w:gz") as stream:
        info = tarfile.TarInfo("data/mariadb_upgrade_info")
        data = b"11.4.5-MariaDB"
        info.size = len(data)
        stream.addfile(info, io.BytesIO(data))
    return target


def test_interrupted_staging_directory_is_preserved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = fixture_archive(tmp_path)
    monkeypatch.setattr(local, "free_space", lambda: None)
    monkeypatch.setitem(local.ARCHIVE_SHA, target.name, local.sha(target))
    stale = tmp_path / "data/db1.staging"
    stale.mkdir(parents=True)
    (stale / "unrelated").write_text("keep")
    folder = local.restore("db", 1, False)
    assert (folder / "data/mariadb_upgrade_info").read_text() == "11.4.5-MariaDB"
    assert (stale / "unrelated").read_text() == "keep"


def test_incorrect_archive_never_extracted(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fixture_archive(tmp_path)
    with pytest.raises(ValueError, match="archive"):
        local.restore("db", 1, False)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("kind", ("db1", "wp4", "proxy", "form", "es"))
def test_workspace_mismatch_prevents_writes_and_starts(tmp_path, monkeypatch, kind):
    def inspect(args, **kwargs):
        if args[3] != local.name(kind):
            return subprocess.CompletedProcess(args, 1, stderr="No such container")
        mounts = []
        for source, dest in local.bindings(kind).items():
            host = tmp_path / source
            host.parent.mkdir(parents=True, exist_ok=True)
            host.touch()
            mounts.append({"Type": "bind", "Source": str(host), "Destination": dest})
        info = {
            "Config": {"Labels": {"browserops.study": "r32"}},
            "HostConfig": {"PortBindings": {}},
            "State": {"Status": "exited"},
            "Mounts": mounts,
        }
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(info))

    monkeypatch.setattr(subprocess, "run", inspect)
    start = Mock(side_effect=AssertionError("preflight must not start a container"))
    monkeypatch.setattr(local, "docker", start)
    local.preflight(tmp_path)
    other = tmp_path / "other"
    with pytest.raises(ValueError, match="another work directory"):
        local.preflight(other)
    assert not other.exists()
    start.assert_not_called()


def test_private_configuration_and_ephemeral_bootstrap(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "deployed_wp_config_local" / "shop_1.php"
    source.parent.mkdir()
    source.write_text("define( 'DB_PASSWORD', 'demo-fixture-value' );\nrequire_once ABSPATH;")
    monkeypatch.setattr(local, "CONFIG_SHA", {1: local.sha(source)})
    data = tmp_path / "wp"
    data.mkdir()
    launch = Mock()
    monkeypatch.setattr(local, "launch", launch)
    monkeypatch.setattr(local, "exists", lambda name: False)
    monkeypatch.setattr(local, "restore", lambda *args: data)
    local.wordpress(tmp_path, 1, False)
    args = launch.call_args.args
    assert "--tmpfs" in args and "/run/secrets:rw" in args[args.index("--tmpfs") + 1]
    assert "demo-fixture-value" not in str(args)
    assert not (tmp_path / "private").exists()
    assert (data / "wp-config.php").stat().st_mode & 0o777 == 0o600
    assert args[-1] == local.WP_START


def test_legacy_store_accepts_only_complete_original_bindings(tmp_path):
    mounts = []
    for src, dest in [
        ("data/wp1", "/bitnami/wordpress"),
        ("private/db1", "/run/secrets/localdb"),
        ("private/bootstrap1", "/run/secrets/bootstrap"),
    ]:
        host = tmp_path / src
        host.parent.mkdir(parents=True, exist_ok=True)
        host.touch()
        mounts.append(dict(Source=str(host), Destination=dest, Type="bind"))
    local.check_workspace("wp1", {"Mounts": mounts}, tmp_path)
    with pytest.raises(ValueError, match="inconsistent"):
        local.check_workspace("wp1", {"Mounts": mounts[:2]}, tmp_path)
