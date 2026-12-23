from pathlib import Path
from uuid import uuid4

import ledgercore
import pytest

from probeledger.errors import ProjectError
from probeledger.layout import load_layout
from probeledger.storage import doctor, init_project, storage_set_data, storage_where


def test_init_resolves_external_data_from_project_root_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "sample"
    nested = project / "src" / "nested"
    nested.mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    first = init_project(project)
    layout = load_layout(nested)
    second = init_project(nested)

    assert first["project_uuid"] == second["project_uuid"] == layout.project_uuid
    assert layout.project_root == project
    assert layout.mounts["data"].path == (
        tmp_path / "ledger" / "probeledger" / layout.project_uuid / "data"
    )
    assert layout.mounts["indexes"].path.is_relative_to(tmp_path / "cache")
    assert (
        layout.tool_config_path == project / ".ledger" / "probeledger" / "config.toml"
    )
    assert doctor(project)["ok"] is True
    assert not (project / ".ledger" / "probeledger" / "data").exists()


def test_init_preserves_existing_manifest_registrations_and_comments(
    tmp_path: Path,
) -> None:
    project = tmp_path / "sample"
    ledger_dir = project / ".ledger"
    ledger_dir.mkdir(parents=True)
    manifest_path = ledger_dir / "ledger.toml"
    original_uuid = str(uuid4())
    manifest_path.write_text(
        "schema_version = 3\n\n"
        "[project]\n"
        f'uuid = "{original_uuid}"\n'
        'name = "sample"\n\n'
        "# preserve this note\n"
        "[ledgers.other.mounts.data]\n"
        'storage = "project"\n',
        encoding="utf-8",
    )

    init_project(project)
    content = manifest_path.read_text(encoding="utf-8")
    layout = load_layout(project)

    assert layout.project_uuid == original_uuid
    assert "# preserve this note" in content
    assert "[ledgers.other.mounts.data]" in content
    assert "[ledgers.probeledger.mounts.data]" in content


def test_two_projects_sharing_a_sibling_root_have_distinct_mounts(
    tmp_path: Path,
) -> None:
    first_project = tmp_path / "workspace" / "first"
    second_project = tmp_path / "workspace" / "second"
    first_project.mkdir(parents=True)
    second_project.mkdir(parents=True)

    first = load_layout_after_init(first_project)
    second = load_layout_after_init(second_project)

    assert first.mounts["data"].root == second.mounts["data"].root
    assert first.project_uuid != second.project_uuid
    assert first.mounts["data"].path != second.mounts["data"].path


def load_layout_after_init(
    project: Path,
) -> ledgercore.ResolvedLedgerLayout:
    init_project(project)
    return load_layout(project)


def test_read_only_storage_commands_do_not_initialize_missing_project(
    tmp_path: Path,
) -> None:
    project = tmp_path / "not-initialized"
    project.mkdir()

    result = doctor(project)
    with pytest.raises(ProjectError):
        storage_where(project)

    assert result["ok"] is False
    assert not (project / ".ledger").exists()


def test_malformed_manifest_fails_closed_without_rewriting_it(tmp_path: Path) -> None:
    project = tmp_path / "malformed"
    manifest_path = project / ".ledger" / "ledger.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("schema_version = [broken\n", encoding="utf-8")
    original = manifest_path.read_bytes()

    with pytest.raises(ProjectError):
        init_project(project)
    result = doctor(project)

    assert manifest_path.read_bytes() == original
    assert result["ok"] is False
    assert result["issues"]


def test_local_storage_override_does_not_move_or_merge_existing_data(
    tmp_path: Path,
) -> None:
    project = tmp_path / "sample"
    init_project(project)
    original_layout = load_layout(project)
    custom_root = tmp_path / "custom-ledger"

    storage_set_data(project, custom_root)
    overridden_layout = load_layout(project)
    assert overridden_layout.mounts["data"].path == (
        custom_root / "probeledger" / overridden_layout.project_uuid / "data"
    )
    assert (
        original_layout.mounts["data"].path.joinpath(".ledger-project.toml").is_file()
    )
    assert not overridden_layout.mounts["data"].path.exists()

    init_project(project)

    assert (
        overridden_layout.mounts["data"].path.joinpath(".ledger-project.toml").is_file()
    )
    assert (
        original_layout.mounts["data"].path.joinpath(".ledger-project.toml").is_file()
    )
    assert (project / ".ledger" / "ledger.toml").read_text(encoding="utf-8").find(
        'root = "../ledger"'
    ) >= 0


def test_doctor_reports_missing_binding_without_repairing(tmp_path: Path) -> None:
    project = tmp_path / "sample"
    init_project(project)
    layout = load_layout(project)
    marker = layout.mounts["data"].path / ".ledger-project.toml"
    marker.unlink()

    result = doctor(project)

    assert result["ok"] is False
    assert any(issue["code"] == "storage_uninitialized" for issue in result["issues"])
    assert not marker.exists()


def test_doctor_reports_corrupt_config_without_rewriting_it(tmp_path: Path) -> None:
    project = tmp_path / "sample"
    init_project(project)
    config_path = project / ".ledger" / "probeledger" / "config.toml"
    config_path.write_text("schema_version = 2\n", encoding="utf-8")
    original = config_path.read_bytes()

    result = doctor(project)

    assert result["ok"] is False
    assert any(issue["code"] == "config_invalid" for issue in result["issues"])
    assert config_path.read_bytes() == original
