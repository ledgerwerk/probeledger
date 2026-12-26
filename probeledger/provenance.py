"""Best-effort local execution provenance without network access."""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


@dataclass(frozen=True)
class Provenance:
    python_version: str
    package_versions: dict[str, str]
    git_commit: str | None
    git_dirty: bool | None
    dirty_fingerprint: str | None


def _git_output(root: Path, *arguments: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout


def _dirty_state(root: Path) -> tuple[bool | None, str | None]:
    status = _git_output(root, "status", "--porcelain=v1", "--untracked-files=all")
    if status is None:
        return None, None
    if not status:
        return False, None

    digest = hashlib.sha256()
    digest.update(status)
    diff = _git_output(
        root, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--"
    )
    if diff is None:
        diff = _git_output(
            root, "diff", "--no-ext-diff", "--no-textconv", "--binary", "--"
        )
    if diff is None:
        return True, None
    digest.update(diff)

    untracked = _git_output(root, "ls-files", "--others", "--exclude-standard", "-z")
    if untracked is None:
        return True, None
    for raw_path in untracked.split(b"\0"):
        if not raw_path:
            continue
        relative_path = os.fsdecode(raw_path)
        path = root / relative_path
        digest.update(raw_path)
        try:
            if path.is_symlink():
                digest.update(os.fsencode(os.readlink(path)))
            elif path.is_file():
                with path.open("rb") as stream:
                    while chunk := stream.read(65_536):
                        digest.update(chunk)
            else:
                return True, None
        except OSError:
            return True, None
    return True, digest.hexdigest()


def capture_provenance(
    project_root: Path,
    package_names: Sequence[str] = ("probeledger", "ledgercore"),
) -> Provenance:
    """Capture interpreter, package, and local Git provenance.

    post: __return__.python_version == platform.python_version()
    post: set(package_names) <= set(__return__.package_versions)
    post: __return__.git_dirty is not False or __return__.dirty_fingerprint is None
    """
    root = project_root.expanduser().resolve(strict=False)
    package_versions: dict[str, str] = {}
    for package_name in package_names:
        try:
            package_versions[package_name] = version(package_name)
        except PackageNotFoundError:
            package_versions[package_name] = "unknown"

    commit_output = _git_output(root, "rev-parse", "HEAD")
    git_commit = (
        commit_output.decode("ascii", errors="replace").strip()
        if commit_output
        else None
    )
    git_dirty, dirty_fingerprint = _dirty_state(root)
    return Provenance(
        python_version=platform.python_version(),
        package_versions=package_versions,
        git_commit=git_commit,
        git_dirty=git_dirty,
        dirty_fingerprint=dirty_fingerprint,
    )
