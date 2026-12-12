"""Assemble a bounded candidate package from one clean Git commit and its wheel.

Input directory: exactly one browserops wheel and runtime-requirements.txt.
Output: those inputs, committed deployment/docs/lock files and a SHA-256 manifest.
This does not publish, sign, install or deploy the candidate.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import csv
import hashlib
import io
import json
import os
import platform
import stat
import subprocess
import sys
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_WHEEL_MEMBERS = 2048
ROOT_FILES = frozenset({"README.md", "uv.lock", "pyproject.toml"})
PACKAGES = (
    "browserops_core", "browserops_demo", "browserops_browser", "browserops_agent",
)
REQUIRED_WHEEL_FILES = frozenset({
    *(f"{name}/__init__.py" for name in PACKAGES),
    "browserops_demo/static/index.html", "browserops_demo/static/app.js",
    "browserops_demo/static/styles.css", "browserops_agent/acceptance.py",
    "browserops_browser/_sandbox_launcher.py", "browserops_browser/preflight.py",
})
SUITE_SOURCE = "evals/opsbench/tasks.readonly.v2.json"
SUITE_DESTINATION = "browserops_agent/data/tasks.readonly.v2.json"


class ReleaseManifestError(ValueError):
    """Stable failure code; command output never includes input contents."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ReleaseManifestError(code)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _name(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(value) and not path.is_absolute() and "\\" not in value
        and not any(part in {"", ".", ".."} for part in value.split("/"))
        and all(ord(character) >= 32 and ord(character) != 127 for character in value)
    )


def _git(root: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, timeout=20, check=False,
    )
    require(result.returncode == 0, "git_snapshot_unavailable")
    return result.stdout


def _directory(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    for part in (*reversed(absolute.parents), absolute):
        require(stat.S_ISDIR(part.lstat().st_mode), "package_directory_not_regular")
    return absolute


def _read_file(path: Path) -> bytes:
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "input_not_regular")
    require(before.st_size <= MAX_FILE_BYTES, "input_too_large")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        content = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
    path_after = path.lstat()
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode", "st_nlink")
    require(
        all(getattr(before, field) == getattr(after, field) for field in fields)
        and all(getattr(before, field) == getattr(path_after, field) for field in fields)
        and len(content) == before.st_size,
        "input_changed_during_read",
    )
    return content


def _snapshot(root: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    require(not _git(root, "status", "--porcelain=v1", "--untracked-files=all").strip(),
            "source_worktree_not_clean")
    commit = _git(root, "rev-parse", "HEAD").decode().strip()
    tree = _git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    configured_commit = os.getenv("GITHUB_SHA")
    require(not configured_commit or configured_commit == commit, "workflow_commit_mismatch")
    selected: dict[str, bytes] = {}
    selected_bytes = 0
    for record in _git(root, "ls-tree", "-rz", "--full-tree", "HEAD").split(b"\0"):
        if not record:
            continue
        properties, raw_name = record.split(b"\t", 1)
        mode, kind, oid = properties.decode().split()
        name = raw_name.decode("utf-8")
        if not (
            name in ROOT_FILES or name == "LICENSE" or name == SUITE_SOURCE
            or name.startswith(("docs/", "deploy/"))
            or any(name.startswith(f"packages/{package}/") for package in PACKAGES)
        ):
            continue
        require(_name(name) and mode in {"100644", "100755"} and kind == "blob",
                "source_member_not_regular")
        require(not name.endswith((".sqlite", ".sqlite3", ".db", "-wal", "-shm", ".env")),
                "private_state_in_source_inventory")
        size = int(_git(root, "cat-file", "-s", oid))
        require(size <= MAX_FILE_BYTES, "source_member_too_large")
        selected_bytes += size
        require(selected_bytes <= MAX_PACKAGE_BYTES, "source_budget_exceeded")
        content = _git(root, "cat-file", "blob", oid)
        require(len(content) == size, "source_blob_size_mismatch")
        selected[name] = content
    require(ROOT_FILES.issubset(selected) and SUITE_SOURCE in selected,
            "source_release_inputs_missing")
    require(sum(map(len, selected.values())) <= MAX_PACKAGE_BYTES, "source_budget_exceeded")
    return {
        "commit": commit, "tree": tree, "tracked_worktree_dirty": False,
        "untracked_files_present": False,
    }, selected


def _verify_wheel(
    filename: str, content: bytes, sources: dict[str, bytes],
) -> dict[str, Any]:
    project = tomllib.loads(sources["pyproject.toml"].decode())["project"]
    version = project["version"]
    prefix = f"browserops-{version}.dist-info/"
    require(filename == f"browserops-{version}-py3-none-any.whl", "wheel_filename_mismatch")
    expected = {
        name.removeprefix("packages/"): data for name, data in sources.items()
        if name.startswith("packages/")
    }
    expected[SUITE_DESTINATION] = sources[SUITE_SOURCE]
    require(REQUIRED_WHEEL_FILES.issubset(expected), "required_runtime_source_missing")
    require(len(content) <= MAX_FILE_BYTES, "wheel_too_large")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        require(len(names) <= MAX_WHEEL_MEMBERS and len(names) == len(set(names)),
                "invalid_wheel_inventory")
        require(sum(entry.file_size for entry in entries) <= MAX_PACKAGE_BYTES,
                "wheel_expansion_budget_exceeded")
        for entry in entries:
            file_type = stat.S_IFMT(entry.external_attr >> 16)
            require(
                _name(entry.filename) and not entry.is_dir()
                and file_type in {0, stat.S_IFREG} and not entry.flag_bits & 1
                and entry.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                and entry.file_size <= MAX_FILE_BYTES,
                "unsafe_wheel_member",
            )
        metadata_paths = {
            prefix + name for name in ("METADATA", "WHEEL", "entry_points.txt", "RECORD")
        }
        license_path = prefix + "licenses/LICENSE"
        if license_path in names:
            require("LICENSE" in sources, "wheel_license_source_missing")
            expected[license_path] = sources["LICENSE"]
        require(set(names) == set(expected) | metadata_paths, "wheel_source_inventory_mismatch")
        decoded = {name: archive.read(name) for name in names}
    for name, source in expected.items():
        require(decoded[name] == source, "wheel_source_content_mismatch")
    metadata = BytesParser().parsebytes(decoded[prefix + "METADATA"])
    require(metadata["Name"] == "browserops" and metadata["Version"] == version,
            "wheel_metadata_mismatch")
    entrypoints = configparser.ConfigParser(interpolation=None)
    entrypoints.read_string(decoded[prefix + "entry_points.txt"].decode())
    require(
        entrypoints.sections() == ["console_scripts"]
        and dict(entrypoints["console_scripts"]) == project["scripts"],
        "wheel_entry_points_mismatch",
    )
    records = list(csv.reader(io.StringIO(decoded[prefix + "RECORD"].decode())))
    require(all(len(row) == 3 for row in records), "wheel_record_invalid")
    require(len(records) == len(names) and {row[0] for row in records} == set(names),
            "wheel_record_inventory_mismatch")
    for name, digest, size in records:
        if name == prefix + "RECORD":
            require(digest == size == "", "wheel_record_self_digest_invalid")
            continue
        expected_digest = base64.urlsafe_b64encode(hashlib.sha256(decoded[name]).digest())
        require(
            digest == "sha256=" + expected_digest.decode().rstrip("=")
            and size == str(len(decoded[name])),
            "wheel_record_digest_mismatch",
        )
    return {
        "path": filename, "version": version, "bytes": len(content),
        "sha256": _digest(content), "member_count": len(names),
        "source_bytes_match_commit": True, "record_verified": True,
        "bundled_public_suite": SUITE_DESTINATION,
    }


def build_release_manifest(root: Path, output: Path) -> dict[str, Any]:
    output = _directory(output)
    initial = tuple(output.iterdir())
    wheels = [path for path in initial if path.name.endswith(".whl")]
    require(len(wheels) == 1 and {path.name for path in initial} == {
        wheels[0].name if wheels else "", "runtime-requirements.txt",
    }, "unexpected_package_input")
    source, committed = _snapshot(root)
    wheel_bytes = _read_file(wheels[0])
    requirements = _read_file(output / "runtime-requirements.txt")
    require(bool(requirements.strip()), "requirements_empty")
    wheel = _verify_wheel(wheels[0].name, wheel_bytes, committed)
    members = {
        name: data for name, data in committed.items()
        if name in ROOT_FILES or name.startswith(("docs/", "deploy/"))
    }
    members.update({wheels[0].name: wheel_bytes, "runtime-requirements.txt": requirements})
    require(sum(map(len, members.values())) <= MAX_PACKAGE_BYTES, "package_budget_exceeded")
    manifest: dict[str, Any] = {
        "schema_version": 1, "kind": "browserops.release_candidate", "source": source,
        "wheel": wheel,
        "target": {"os": "Ubuntu 24.04", "python": "3.12", "runtime": "single_host_systemd"},
        "builder": {"python": platform.python_version(), "system": platform.system()},
        "scope": {
            "production_published": False, "production_deployed": False, "signed": False,
            "hashes": "content_consistency_requires_separate_trusted_reference",
            "installation_acceptance": "separate_installed_systemd_release_report",
        },
        "members": [
            {"path": name, "bytes": len(data), "sha256": _digest(data)}
            for name, data in sorted(members.items())
        ],
        "manifest_excluded_from_members": True,
    }
    # All validation finishes before creating any additional package member.
    for name, data in sorted(members.items()):
        target = output / name
        if target.name in {wheels[0].name, "runtime-requirements.txt"} and target.parent == output:
            require(_read_file(target) == data, "package_input_changed")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _directory(target.parent)
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644),
                       "wb") as stream:
            stream.write(data)
    require(not _git(root, "status", "--porcelain=v1", "--untracked-files=all").strip(),
            "source_worktree_changed")
    require(_git(root, "rev-parse", "HEAD").decode().strip() == source["commit"],
            "source_commit_changed")
    expected_directories = {
        parent.as_posix() for name in members
        for parent in PurePosixPath(name).parents if parent.as_posix() != "."
    }
    observed = set()
    for path in output.rglob("*"):
        name = path.relative_to(output).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            require(name in expected_directories, "unexpected_package_directory")
        else:
            require(stat.S_ISREG(mode), "package_output_not_regular")
            observed.add(name)
    require(observed == set(members), "unexpected_package_output")
    for name, data in members.items():
        require(_read_file(output / name) == data, "package_output_changed")
    encoded = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    descriptor = os.open(
        output / "release-manifest.json",
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644,
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(encoded)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = build_release_manifest(Path(__file__).resolve().parents[1], args.output)
        print(json.dumps({
            "status": "passed", "commit": manifest["source"]["commit"],
            "wheel_sha256": manifest["wheel"]["sha256"],
            "manifest_sha256": _digest((args.output / "release-manifest.json").read_bytes()),
            "members": len(manifest["members"]),
        }, sort_keys=True))
        return 0
    except (ReleaseManifestError, OSError, ValueError, KeyError, zipfile.BadZipFile,
            subprocess.TimeoutExpired, csv.Error, configparser.Error) as exc:
        print(json.dumps({"status": "failed", "error_code": (
            str(exc) if isinstance(exc, ReleaseManifestError) else type(exc).__name__
        )}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
