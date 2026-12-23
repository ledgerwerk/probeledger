from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

import probeledger


def test_package_version_uses_installed_distribution_metadata() -> None:
    try:
        installed_version = version("probeledger")
    except PackageNotFoundError:
        pytest.skip("ProbeLedger is not installed in this environment")

    assert probeledger.__version__ == installed_version


def test_package_typing_marker_is_present() -> None:
    package_root = Path(probeledger.__file__).parent

    assert (package_root / "py.typed").is_file()


def test_packaged_skill_resource_is_available() -> None:
    skill = (
        Path(probeledger.__file__).parent
        / "resources"
        / "skills"
        / "probeledger"
        / "SKILL.md"
    )

    assert skill.is_file()
    assert "name: probeledger" in skill.read_text(encoding="utf-8")
