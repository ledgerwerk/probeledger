"""Canonical project initialization and side-effect-free storage diagnostics."""

from pathlib import Path
from typing import Any, NotRequired, TypedDict

import ledgercore
from filelock import FileLock
from ledgercore.errors import LedgerCoreError, StorageBindingError
from ledgercore.storage_binding import (
    initialize_config_binding,
    initialize_external_store,
    initialize_storage_binding,
    validate_external_store,
)

from probeledger.config import ProjectConfig, initialize_config, load_config
from probeledger.errors import ProbeLedgerError, ProjectError, StorageError
from probeledger.layout import (
    DATA_MOUNT,
    INDEX_MOUNT,
    LEDGER_NAME,
    create_or_load_manifest,
    load_layout,
)


class DoctorIssue(TypedDict):
    code: str
    message: str
    path: NotRequired[str]


class DoctorResult(TypedDict):
    schema_version: int
    ok: bool
    issues: list[DoctorIssue]


def _initialize_external_root(root: Path) -> None:
    marker = root / ".ledger-store.toml"
    legacy_marker = root / ".ledger-store"
    if marker.is_symlink() or legacy_marker.is_symlink():
        raise StorageError(f"External store marker must not be a symlink: {root}")

    if marker.exists() or legacy_marker.exists():
        try:
            validate_external_store(root)
        except StorageBindingError as exc:
            raise StorageError(str(exc)) from exc
        return

    try:
        initialize_external_store(root)
    except LedgerCoreError as exc:
        raise StorageError(
            f"Unable to initialize external store {root}: {exc}"
        ) from exc


def _initialize_mount(mount: Any) -> None:
    marker = mount.path / ".ledger-project.toml"
    if marker.is_symlink():
        raise StorageError(f"Storage binding marker must not be a symlink: {marker}")
    try:
        initialize_storage_binding(
            mount,
            require_empty=not marker.is_file(),
        )
    except LedgerCoreError as exc:
        raise StorageError(
            f"Unable to initialize storage mount {mount.path}: {exc}"
        ) from exc


def _initialize_layout(layout: Any) -> ProjectConfig:
    data_mount = layout.mounts[DATA_MOUNT]
    if data_mount.root is None:
        raise StorageError("Resolved external data mount has no root")
    _initialize_external_root(data_mount.root)

    config_path = layout.tool_config_path
    config_binding = layout.config_binding_path
    if config_path is None or config_binding is None:
        raise StorageError("Resolved ProbeLedger layout has no project config path")
    if config_binding.is_symlink():
        raise StorageError(
            f"Configuration binding marker must not be a symlink: {config_binding}"
        )
    if config_path.is_symlink():
        raise StorageError(f"ProbeLedger config must not be a symlink: {config_path}")

    try:
        initialize_config_binding(layout)
    except LedgerCoreError as exc:
        raise StorageError(f"Unable to initialize config binding: {exc}") from exc

    _initialize_mount(data_mount)
    _initialize_mount(layout.mounts[INDEX_MOUNT])
    try:
        return initialize_config(config_path)
    except ProbeLedgerError as exc:
        raise StorageError(str(exc)) from exc


def init_project(start: Path) -> dict[str, object]:
    """Explicitly create missing schema-3 project state and storage bindings.

    post: __return__['schema_version'] == 1
    post: __return__['data']['storage'] == 'external'
    post: __return__['indexes']['storage'] == 'cache'
    """
    requested_root = start.expanduser().resolve(strict=False)
    locator = ledgercore.locate_ledger_project(requested_root)
    project_root = locator.project_root if locator is not None else requested_root
    manifest_path = project_root / ".ledger" / "ledger.toml"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with FileLock(f"{manifest_path}.lock"):
            create_or_load_manifest(project_root)
            layout = load_layout(project_root)
            _initialize_layout(layout)
    except (OSError, LedgerCoreError) as exc:
        raise ProjectError(f"Unable to initialize project storage: {exc}") from exc

    return storage_where(project_root)


def storage_where(start: Path) -> dict[str, object]:
    """Return canonical storage paths without creating or changing files.

    post: __return__['schema_version'] == 1
    post: __return__['data']['storage'] == 'external'
    post: __return__['indexes']['storage'] == 'cache'
    """
    layout = load_layout(start)
    data_mount = layout.mounts[DATA_MOUNT]
    index_mount = layout.mounts[INDEX_MOUNT]
    return {
        "schema_version": 1,
        "project_root": str(layout.project_root),
        "project_uuid": layout.project_uuid,
        "manifest": str(layout.manifest_path),
        "config": str(layout.tool_config_path),
        "data": {
            "path": str(data_mount.path),
            "root": str(data_mount.root) if data_mount.root is not None else None,
            "storage": data_mount.storage,
            "source": data_mount.source,
        },
        "indexes": {
            "path": str(index_mount.path),
            "storage": index_mount.storage,
            "source": index_mount.source,
        },
    }


def storage_set_data(start: Path, external_root: Path) -> dict[str, object]:
    """Persist a local external data-root override without moving existing data.

    post: __return__['schema_version'] == 1
    post: __return__['data']['storage'] == 'external'
    post: __return__['indexes']['storage'] == 'cache'
    """
    layout = load_layout(start)
    override_path = layout.local_config_path
    root_text = str(external_root.expanduser().resolve(strict=False))
    try:
        with FileLock(f"{layout.manifest_path}.lock"):
            project = ledgercore.load_ledger_project(layout.project_root)
            overrides = ledgercore.set_local_mount_override(
                project,
                LEDGER_NAME,
                DATA_MOUNT,
                storage="external",
                root=root_text,
            )
            ledgercore.write_ledger_local_config(
                override_path,
                overrides,
                preserve_comments=True,
            )
    except (LedgerCoreError, OSError) as exc:
        raise ProjectError(
            f"Unable to set local data mount to {root_text}: {exc}"
        ) from exc
    return storage_where(layout.project_root)


def doctor(start: Path) -> DoctorResult:
    """Diagnose project config and storage ownership without repairing anything.

    post: __return__['schema_version'] == 1
    post: __return__['ok'] == (not __return__['issues'])
    post: all('code' in issue and 'message' in issue for issue in __return__['issues'])
    """
    try:
        layout = load_layout(start)
    except ProbeLedgerError as exc:
        return {
            "schema_version": 1,
            "ok": False,
            "issues": [{"code": "project_invalid", "message": str(exc)}],
        }

    issues: list[DoctorIssue] = []
    try:
        report = ledgercore.validate_ledger_layout_storage(layout)
    except LedgerCoreError as exc:
        issues.append({"code": "storage_invalid", "message": str(exc)})
    else:
        for result in report.results:
            if not result.valid:
                issues.append(
                    {
                        "code": "storage_invalid",
                        "path": str(result.path),
                        "message": result.reason or "invalid storage binding",
                    }
                )
            elif result.binding is None:
                issues.append(
                    {
                        "code": "storage_uninitialized",
                        "path": str(result.path),
                        "message": "storage binding is missing",
                    }
                )

    if layout.tool_config_path is None:
        issues.append(
            {"code": "config_missing", "message": "project config path is unavailable"}
        )
    else:
        try:
            load_config(layout.tool_config_path)
        except ProbeLedgerError as exc:
            issues.append(
                {
                    "code": "config_invalid",
                    "path": str(layout.tool_config_path),
                    "message": str(exc),
                }
            )

    return {"schema_version": 1, "ok": not issues, "issues": issues}
