"""Canonical Ledgercore project discovery and storage layout resolution."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import ledgercore
from ledgercore.errors import LedgerCoreError
from ledgercore.manifest import (
    LedgerProjectManifest,
    LedgerRegistration,
    MountDefinition,
)

from probeledger.errors import ProjectError

LEDGER_NAME = "probeledger"
DATA_MOUNT = "data"
INDEX_MOUNT = "indexes"


def _validate_registration(project: Any) -> None:
    registration = project.manifest.ledgers.get(LEDGER_NAME)
    if registration is None:
        raise ProjectError(
            f"Project manifest has no {LEDGER_NAME!r} ledger registration"
        )

    data_mount = registration.mounts.get(DATA_MOUNT)
    index_mount = registration.mounts.get(INDEX_MOUNT)
    if data_mount is None or data_mount.storage != "external":
        raise ProjectError("ProbeLedger data mount must use external storage")
    if data_mount.external_root is None:
        raise ProjectError("ProbeLedger external data mount has no root")
    if index_mount is None or index_mount.storage != "cache":
        raise ProjectError("ProbeLedger indexes mount must use cache storage")

    effective = project.effective_ledgers[LEDGER_NAME]
    effective_data = effective.mounts[DATA_MOUNT]
    if effective_data.storage != "external" or effective_data.external_root is None:
        raise ProjectError(
            "ProbeLedger local data override must resolve to external storage"
        )
    effective_indexes = effective.mounts[INDEX_MOUNT]
    if effective_indexes.storage != "cache":
        raise ProjectError(
            "ProbeLedger local indexes override must remain cache storage"
        )


def load_layout(start: Path) -> ledgercore.ResolvedLedgerLayout:
    """Resolve an existing valid ProbeLedger project layout.

    raises: ProjectError
    post: isinstance(__return__, ledgercore.ResolvedLedgerLayout)
    """
    try:
        locator = ledgercore.locate_ledger_project(start)
        if locator is not None and locator.manifest_path.is_symlink():
            raise ProjectError(
                f"Manifest must not be a symlink: {locator.manifest_path}"
            )
        if locator is not None and locator.local_config_path.is_symlink():
            raise ProjectError(
                f"Local storage config must not be a symlink: "
                f"{locator.local_config_path}"
            )
        project = ledgercore.load_ledger_project(start)
        _validate_registration(project)
        return ledgercore.resolve_ledger_layout(
            project.locator,
            project.manifest,
            LEDGER_NAME,
            local_overrides=project.local_overrides,
        )
    except ProjectError:
        raise
    except (LedgerCoreError, OSError) as exc:
        raise ProjectError(
            f"Unable to resolve ProbeLedger project from {start}: {exc}"
        ) from exc


def _registration_for_new_project() -> LedgerRegistration:
    return LedgerRegistration(
        name=LEDGER_NAME,
        mounts={
            DATA_MOUNT: MountDefinition(
                name=DATA_MOUNT,
                storage="external",
                external_root="../ledger",
            ),
            INDEX_MOUNT: MountDefinition(name=INDEX_MOUNT, storage="cache"),
        },
    )


def _with_registration(manifest: LedgerProjectManifest) -> LedgerProjectManifest:
    registrations = dict(manifest.ledgers)
    registrations[LEDGER_NAME] = _registration_for_new_project()
    return LedgerProjectManifest(
        schema_version=3,
        project_uuid=manifest.project_uuid,
        project_name=manifest.project_name,
        ledgers=registrations,
    )


def _check_existing_registration(manifest: LedgerProjectManifest) -> None:
    registration = manifest.ledgers.get(LEDGER_NAME)
    if registration is None:
        return
    data_mount = registration.mounts.get(DATA_MOUNT)
    index_mount = registration.mounts.get(INDEX_MOUNT)
    if (
        data_mount is None
        or data_mount.storage != "external"
        or data_mount.external_root is None
        or index_mount is None
        or index_mount.storage != "cache"
    ):
        raise ProjectError("Existing ProbeLedger registration is incompatible")


def create_or_load_manifest(root: Path) -> tuple[Path, LedgerProjectManifest]:
    """Ensure an explicit project has a schema-3 manifest and registration.

    post: __return__[1].schema_version == 3
    post: LEDGER_NAME in __return__[1].ledgers
    """
    requested_root = root.expanduser().resolve(strict=False)
    locator = ledgercore.locate_ledger_project(requested_root)
    if locator is not None and locator.is_legacy:
        raise ProjectError(
            f"Legacy Ledger config found at {locator.manifest_path}; "
            "migrate it before init"
        )
    project_root = locator.project_root if locator is not None else requested_root
    manifest_path = project_root / ".ledger" / "ledger.toml"
    if manifest_path.is_symlink():
        raise ProjectError(f"Manifest must not be a symlink: {manifest_path}")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    if manifest_path.exists():
        try:
            manifest = ledgercore.read_ledger_manifest(manifest_path)
        except (LedgerCoreError, OSError) as exc:
            raise ProjectError(
                f"Unable to read manifest {manifest_path}: {exc}"
            ) from exc
        if manifest.schema_version != 3:
            raise ProjectError(
                f"Manifest {manifest_path} must use schema 3; migrate it explicitly"
            )
    else:
        manifest = LedgerProjectManifest(
            schema_version=3,
            project_uuid=str(uuid4()),
            project_name=project_root.name,
            ledgers={},
        )

    registration = manifest.ledgers.get(LEDGER_NAME)
    if registration is not None:
        _check_existing_registration(manifest)
        return manifest_path, manifest

    updated = _with_registration(manifest)
    try:
        ledgercore.write_ledger_manifest(manifest_path, updated, preserve_comments=True)
    except (LedgerCoreError, OSError) as exc:
        raise ProjectError(
            f"Unable to register ProbeLedger in {manifest_path}: {exc}"
        ) from exc
    return manifest_path, updated
