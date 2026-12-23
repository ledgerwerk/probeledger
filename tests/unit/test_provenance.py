import subprocess
from pathlib import Path

from probeledger.provenance import capture_provenance


def initialize_repository(path: Path) -> None:
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.name", "ProbeLedger Tests"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "probeledger@example.invalid"],
        check=True,
    )
    (path / "tracked.txt").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "tracked.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "commit", "--quiet", "-m", "initial"],
        check=True,
    )


def test_provenance_records_clean_revision_and_detects_dirty_content(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "project"
    repository.mkdir()
    initialize_repository(repository)

    clean = capture_provenance(
        repository, package_names=("probeledger", "absent-package")
    )
    assert clean.git_commit is not None
    assert clean.git_dirty is False
    assert clean.dirty_fingerprint is None
    assert clean.python_version
    assert clean.package_versions["absent-package"] == "unknown"

    (repository / "tracked.txt").write_text("modified\n", encoding="utf-8")
    dirty = capture_provenance(repository, package_names=())
    assert dirty.git_commit == clean.git_commit
    assert dirty.dirty_fingerprint is not None
    assert dirty.git_dirty is True
    assert (
        dirty.dirty_fingerprint
        == capture_provenance(repository, package_names=()).dirty_fingerprint
    )


def test_provenance_includes_untracked_file_content(tmp_path: Path) -> None:
    repository = tmp_path / "project"
    repository.mkdir()
    initialize_repository(repository)
    (repository / "untracked.txt").write_text("first", encoding="utf-8")

    first = capture_provenance(repository, package_names=())
    (repository / "untracked.txt").write_text("second", encoding="utf-8")
    second = capture_provenance(repository, package_names=())

    assert first.dirty_fingerprint is not None
    assert second.dirty_fingerprint is not None
    assert first.dirty_fingerprint != second.dirty_fingerprint


def test_provenance_marks_non_repository_git_state_as_unknown(tmp_path: Path) -> None:
    provenance = capture_provenance(tmp_path, package_names=())

    assert provenance.git_commit is None
    assert provenance.git_dirty is None
    assert provenance.dirty_fingerprint is None
