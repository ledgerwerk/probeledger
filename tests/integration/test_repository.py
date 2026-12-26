from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from probeledger.errors import (
    CorruptRecordError,
    DuplicateRecordError,
    UnsupportedSchemaError,
)
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import Case, Target, TargetRevision
from probeledger.repository import CaseStore, RecordStore, TargetStore
from probeledger.storage import init_project


def make_case(project_uuid: str, target_id: str, value: object) -> Case:
    args = [value]
    kwargs: dict[str, object] = {"mode": "strict"}
    return Case.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("case"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target_id,
            "invocation": {"args": args, "kwargs": kwargs},
            "input_fingerprint": input_fingerprint(target_id, args, kwargs),
            "category_ids": [],
            "rationale": "Keep the submitted typed input.",
            "source": "harness",
        }
    )


def make_store(tmp_path: Path) -> tuple[CaseStore, str, str]:
    project = tmp_path / "sample"
    init_project(project)
    layout = load_layout(project)
    target_id = new_record_id("target")
    revision = TargetRevision.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-revision"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": layout.project_uuid,
            "actor": "test-agent",
            "target_id": target_id,
            "revision": 1,
            "callable": "sample:convert",
            "python_executable": "python",
            "timeout_seconds": 10.0,
            "comparison_default": {"kind": "exact"},
        }
    )
    target = Target.model_validate(
        {
            "schema_version": 1,
            "id": target_id,
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": layout.project_uuid,
            "actor": "test-agent",
            "slug": "sample-target",
            "description": "A test target.",
            "adapter_kind": "python_callable",
            "active_revision_id": revision.id,
        }
    )
    TargetStore(layout.mounts["data"].path, layout.project_uuid).create(
        target, revision
    )
    return (
        CaseStore(layout.mounts["data"].path, layout.project_uuid),
        layout.project_uuid,
        target_id,
    )


def test_repository_refuses_lock_directory_symlink(tmp_path: Path) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    lock_directory = store.root / ".locks"
    (lock_directory / "records.lock").unlink()
    lock_directory.rmdir()
    lock_directory.symlink_to(outside, target_is_directory=True)

    with pytest.raises(CorruptRecordError, match="lock directory"):
        store.save(make_case(project_uuid, target_id, "blocked"))

    assert list(outside.iterdir()) == []


def test_immutable_records_round_trip_and_refuse_overwrite(tmp_path: Path) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    case = make_case(project_uuid, target_id, "1")

    saved = store.save(record=case)

    assert store.get(case.id) == saved
    assert store.list() == [case]
    with pytest.raises(DuplicateRecordError):
        store.save(case)


def test_case_store_exact_lookup_and_duplicate_reference(tmp_path: Path) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    first = make_case(project_uuid, target_id, 1)
    duplicate = make_case(project_uuid, target_id, 1)

    canonical, created = store.create_or_get(first)
    duplicate_result, duplicate_created = store.create_or_get(duplicate)

    assert created is True
    assert duplicate_created is False
    assert duplicate_result.id == canonical.id
    assert store.lookup(target_id, [1], {"mode": "strict"}) == canonical
    assert len(store.list()) == 1


def test_concurrent_duplicate_cases_converge_to_one_canonical_record(
    tmp_path: Path,
) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    candidates = [make_case(project_uuid, target_id, "same") for _ in range(12)]

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(store.create_or_get, candidates))

    canonical_ids = {case.id for case, _ in results}
    assert len(canonical_ids) == 1
    assert sum(created for _, created in results) == 1
    assert len(store.list()) == 1


def test_repository_rejects_cross_project_records(tmp_path: Path) -> None:
    store, _, target_id = make_store(tmp_path)
    case = make_case(str(uuid4()), target_id, "foreign")

    with pytest.raises(CorruptRecordError, match="project identity"):
        store.save(case)


def test_repository_rejects_duplicate_json_keys_and_unknown_schema(
    tmp_path: Path,
) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    case = make_case(project_uuid, target_id, "bad")
    collection = store.root / "cases"
    collection.mkdir()
    record_path = collection / f"{case.id}.json"
    record_path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")

    with pytest.raises(CorruptRecordError, match="duplicate JSON object key"):
        store.get(case.id)

    record_path.write_text('{"schema_version":2}', encoding="utf-8")
    with pytest.raises(UnsupportedSchemaError, match="schema 2"):
        store.get(case.id)


def test_repository_detects_corrupt_record_and_record_size_limit(
    tmp_path: Path,
) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    case = make_case(project_uuid, target_id, "bad")
    collection = store.root / "cases"
    collection.mkdir()
    record_path = collection / f"{case.id}.json"
    record_path.write_text("not-json", encoding="utf-8")
    with pytest.raises(CorruptRecordError, match="invalid JSON"):
        store.get(case.id)

    record_path.write_bytes(b" " * (1_048_577))
    with pytest.raises(CorruptRecordError, match="size limit"):
        store.get(case.id)


def test_generic_repository_checks_mount_binding(tmp_path: Path) -> None:
    store, project_uuid, target_id = make_store(tmp_path)
    with pytest.raises(CorruptRecordError, match="identity"):
        RecordStore(
            store.root,
            "cases",
            Case,
            str(uuid4()),
        )
    assert target_id.startswith("target-")
    assert project_uuid
