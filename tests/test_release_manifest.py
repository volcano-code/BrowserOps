"""Candidate provenance, executable entry points, inventory and tampering gates."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import stat
import subprocess
import zipfile

import pytest

from scripts import build_release_manifest as release


def git(root, *arguments):
    return subprocess.check_output(["git", "-C", str(root), *arguments], stderr=subprocess.DEVNULL)


def commit(root):
    git(root, "add", ".")
    git(root, "-c", "user.name=Release Test", "-c", "user.email=release@example.invalid",
        "commit", "-m", "test snapshot")


def write_wheel(path, members, *, link=None, bad_record=False):
    prefix = "browserops-0.1.0.dist-info/"
    data = dict(members)
    data[prefix + "METADATA"] = b"Metadata-Version: 2.4\nName: browserops\nVersion: 0.1.0\n\n"
    data[prefix + "WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    data.setdefault(prefix + "entry_points.txt", (
        b"[console_scripts]\nbrowserops-api = browserops_demo.__main__:main\n"
    ))
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for name, content in sorted(data.items()):
        checksum = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        writer.writerow([name, "sha256=" + ("wrong" if bad_record else checksum), len(content)])
    writer.writerow([prefix + "RECORD", "", ""])
    data[prefix + "RECORD"] = record.getvalue().encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in data.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = ((stat.S_IFLNK if name == link else stat.S_IFREG) | 0o644) << 16
            archive.writestr(entry, content)


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-q")
    files = {
        "README.md": b"# Candidate\n", "uv.lock": b"version = 1\n",
        "pyproject.toml": (
            b'[project]\nname = "browserops"\nversion = "0.1.0"\n'
            b'[project.scripts]\nbrowserops-api = "browserops_demo.__main__:main"\n'
        ),
        "deploy/README.md": b"Reviewed deployment instructions.\n",
        "deploy/browserops.env.example": b"BROWSEROPS_AUTH_MODE=secure\n",
        "deploy/systemd/browserops-api.service": b"[Service]\nUser=browserops\n",
        "docs/ROUND13.md": b"Candidate acceptance scope.\n",
        "LICENSE": b"MIT\n", release.SUITE_SOURCE: b'{"suite_id":"fixture"}\n',
    }
    for name in release.REQUIRED_WHEEL_FILES:
        files["packages/" + name] = b"# committed runtime fixture\n"
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    commit(root)
    package = tmp_path / "package"
    package.mkdir()
    wheel = package / "browserops-0.1.0-py3-none-any.whl"
    wheel_members = {
        name.removeprefix("packages/"): content for name, content in files.items()
        if name.startswith("packages/")
    }
    wheel_members[release.SUITE_DESTINATION] = files[release.SUITE_SOURCE]
    wheel_members["browserops-0.1.0.dist-info/licenses/LICENSE"] = files["LICENSE"]
    write_wheel(wheel, wheel_members)
    (package / "runtime-requirements.txt").write_text("example==1.0 --hash=sha256:fixture\n")
    return root, package, wheel, wheel_members


def test_release_manifest_binds_clean_commit_every_member_and_wheel_record(candidate):
    root, package, wheel, _ = candidate
    report = release.build_release_manifest(root, package)
    saved = json.loads((package / "release-manifest.json").read_text())
    assert report == saved
    assert saved["source"]["commit"] == git(root, "rev-parse", "HEAD").decode().strip()
    assert saved["source"]["tree"] == git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    assert saved["wheel"]["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert saved["wheel"]["record_verified"] is True
    assert saved["wheel"]["source_bytes_match_commit"] is True
    assert saved["scope"]["production_published"] is False
    assert saved["scope"]["signed"] is False
    assert {row["path"] for row in saved["members"]} == {
        "browserops-0.1.0-py3-none-any.whl", "runtime-requirements.txt", "README.md",
        "uv.lock", "pyproject.toml", "deploy/README.md", "deploy/browserops.env.example",
        "deploy/systemd/browserops-api.service", "docs/ROUND13.md",
    }
    for row in saved["members"]:
        content = (package / row["path"]).read_bytes()
        assert len(content) == row["bytes"]
        assert hashlib.sha256(content).hexdigest() == row["sha256"]


@pytest.mark.parametrize("kind", ["tracked", "untracked"])
def test_release_refuses_dirty_source_before_copy(candidate, kind):
    root, package, _, _ = candidate
    (root / ("README.md" if kind == "tracked" else "unreviewed.py")).write_text("changed\n")
    with pytest.raises(release.ReleaseManifestError, match="source_worktree_not_clean"):
        release.build_release_manifest(root, package)
    assert len(list(package.iterdir())) == 2


def test_release_rejects_workflow_commit_mismatch(candidate, monkeypatch):
    root, package, _, _ = candidate
    monkeypatch.setenv("GITHUB_SHA", "0" * 40)
    with pytest.raises(release.ReleaseManifestError, match="workflow_commit_mismatch"):
        release.build_release_manifest(root, package)


@pytest.mark.parametrize("extra", ["identity.sqlite3", ".gitignore", "second.whl"])
def test_release_refuses_extra_input(candidate, extra):
    root, package, _, _ = candidate
    (package / extra).write_bytes(b"*")
    with pytest.raises(release.ReleaseManifestError, match="unexpected_package_input"):
        release.build_release_manifest(root, package)


def test_release_refuses_symlink_input(candidate, tmp_path):
    root, package, _, _ = candidate
    target = tmp_path / "private-requirements"
    target.write_bytes(b"do not copy")
    requirements = package / "runtime-requirements.txt"
    requirements.unlink()
    requirements.symlink_to(target)
    with pytest.raises(release.ReleaseManifestError, match="input_not_regular"):
        release.build_release_manifest(root, package)


def test_release_refuses_committed_symlink(candidate):
    root, package, _, _ = candidate
    (root / "deploy/linked.md").symlink_to("../README.md")
    commit(root)
    with pytest.raises(release.ReleaseManifestError, match="source_member_not_regular"):
        release.build_release_manifest(root, package)


@pytest.mark.parametrize("change", ["source", "extra", "link", "record", "entrypoint"])
def test_release_rejects_wheel_tampering_even_with_consistent_zip_crc(candidate, change):
    root, package, wheel, members = candidate
    options = {}
    if change == "source":
        members["browserops_demo/static/app.js"] = b"unreviewed code"
        code = "wheel_source_content_mismatch"
    elif change == "extra":
        members["unexpected.py"] = b"unreviewed code"
        code = "wheel_source_inventory_mismatch"
    elif change == "link":
        options["link"] = "browserops_demo/static/app.js"
        code = "unsafe_wheel_member"
    elif change == "record":
        options["bad_record"] = True
        code = "wheel_record_digest_mismatch"
    else:
        members["browserops-0.1.0.dist-info/entry_points.txt"] = (
            b"[console_scripts]\nbrowserops-api = unexpected.module:main\n"
        )
        code = "wheel_entry_points_mismatch"
    write_wheel(wheel, members, **options)
    with pytest.raises(release.ReleaseManifestError, match=code):
        release.build_release_manifest(root, package)
    assert not (package / "release-manifest.json").exists()
