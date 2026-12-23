import sys
from pathlib import Path

import pytest

from probeledger.errors import RunLifecycleError
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import (
    Case,
    Expectation,
    Observation,
    ReturnOutcome,
    Run,
    RunEvent,
    Target,
    TargetRevision,
)
from probeledger.repository import CaseStore, ExpectationStore, RunStore, TargetStore
from probeledger.storage import init_project


def make_world(
    tmp_path: Path,
) -> tuple[RunStore, str, Target, TargetRevision, list[Case], list[Expectation]]:
    project = tmp_path / "sample"
    init_project(project)
    layout = load_layout(project)
    root = layout.mounts["data"].path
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
            "python_executable": sys.executable,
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
    TargetStore(root, layout.project_uuid).create(target, revision)
    cases = []
    expectations = []
    for value in (1, 2):
        args = [value]
        case = Case.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("case"),
                "created_at": "2026-01-01T00:00:00Z",
                "project_uuid": layout.project_uuid,
                "actor": "test-agent",
                "target_id": target.id,
                "invocation": {"args": args, "kwargs": {}},
                "input_fingerprint": input_fingerprint(target.id, args, {}),
                "category_ids": [],
                "rationale": "A durable run input.",
                "source": "human",
            }
        )
        CaseStore(root, layout.project_uuid).create_or_get(case)
        expectation = Expectation.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("expectation"),
                "created_at": "2026-01-01T00:00:00Z",
                "project_uuid": layout.project_uuid,
                "actor": "test-agent",
                "case_id": case.id,
                "target_revision_id": revision.id,
                "outcome": {"kind": "return", "value": value},
                "comparator": {"kind": "exact"},
                "rationale": "Expected value is documented.",
                "oracle_kind": "documented",
                "author": "test-author",
            }
        )
        ExpectationStore(root, layout.project_uuid).save(expectation)
        cases.append(case)
        expectations.append(expectation)
    return (
        RunStore(root, layout.project_uuid),
        layout.project_uuid,
        target,
        revision,
        cases,
        expectations,
    )


def make_run(
    project_uuid: str,
    target: Target,
    revision: TargetRevision,
    links: list[tuple[Case, Expectation]],
    *,
    linked_run_id: str | None = None,
) -> Run:
    return Run.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("run"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "target_revision_id": revision.id,
            "case_expectations": [
                {"case_id": case.id, "expectation_id": expectation.id}
                for case, expectation in links
            ],
            "python_version": sys.version.split()[0],
            "package_versions": {"probeledger": "test"},
            "runner_settings": {"timeout_seconds": 10.0},
            "linked_run_id": linked_run_id,
        }
    )


def make_observation(
    project_uuid: str,
    run: Run,
    case: Case,
    expectation: Expectation,
) -> Observation:
    return Observation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("observation"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "run_id": run.id,
            "case_id": case.id,
            "expectation_id": expectation.id,
            "actual": ReturnOutcome.model_validate(
                {"kind": "return", "value": case.invocation.args[0]}
            ).model_dump(mode="json"),
            "comparison_outcome": "match",
            "duration_seconds": 0.01,
        }
    )


def make_event(project_uuid: str, run: Run, status: str) -> RunEvent:
    return RunEvent.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("run-event"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "run_id": run.id,
            "status": status,
            "reason": "Test lifecycle transition.",
        }
    )


def test_run_intent_observations_and_interrupted_rerun_are_immutable(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    original = make_run(
        project_uuid,
        target,
        revision,
        list(zip(cases, expectations, strict=True)),
    )
    store.create(original)

    with pytest.raises(RunLifecycleError, match="every case"):
        store.finish(make_event(project_uuid, original, "completed"))

    first_observation = make_observation(
        project_uuid, original, cases[0], expectations[0]
    )
    store.append_observation(first_observation)
    store.finish(make_event(project_uuid, original, "interrupted"))
    unfinished = store.unfinished_case_expectations(original.id)
    assert [(item.case_id, item.expectation_id) for item in unfinished] == [
        (cases[1].id, expectations[1].id)
    ]

    rerun = make_run(
        project_uuid,
        target,
        revision,
        [(cases[1], expectations[1])],
        linked_run_id=original.id,
    )
    store.create(rerun)
    second_observation = make_observation(
        project_uuid, rerun, cases[1], expectations[1]
    )
    store.append_observation(second_observation)
    store.finish(make_event(project_uuid, rerun, "completed"))

    assert store.status(original.id) == "interrupted"
    assert store.status(rerun.id) == "completed"
    assert store.observations_for_run(original.id) == [first_observation]
    assert store.observations_for_run(rerun.id) == [second_observation]
    assert store.get(original.id) == original


def test_run_rejects_observations_after_finalization_and_completed_duplicates(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    run = make_run(project_uuid, target, revision, [(cases[0], expectations[0])])
    store.create(run)
    observation = make_observation(project_uuid, run, cases[0], expectations[0])
    store.append_observation(observation)
    store.finish(make_event(project_uuid, run, "completed"))

    with pytest.raises(RunLifecycleError, match="finalized"):
        store.append_observation(
            make_observation(project_uuid, run, cases[0], expectations[0])
        )
    with pytest.raises(RunLifecycleError, match="final event"):
        store.finish(make_event(project_uuid, run, "completed"))


def test_linked_rerun_requires_interruption_and_unfinished_intent(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    original = make_run(project_uuid, target, revision, [(cases[0], expectations[0])])
    store.create(original)
    store.finish(make_event(project_uuid, original, "failed"))

    rerun = make_run(
        project_uuid,
        target,
        revision,
        [(cases[0], expectations[0])],
        linked_run_id=original.id,
    )
    with pytest.raises(RunLifecycleError, match="interrupted"):
        store.create(rerun)


def test_run_rejects_superseded_and_conflicting_expectations(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    original_expectation = expectations[0]
    revised_data = original_expectation.model_dump(mode="json")
    revised_data["id"] = new_record_id("expectation")
    revised_data["created_at"] = "2026-01-02T00:00:00Z"
    revised_data["supersedes"] = original_expectation.id
    revised = Expectation.model_validate(revised_data)
    store.expectations.save(revised)

    stale_run = make_run(
        project_uuid, target, revision, [(cases[0], original_expectation)]
    )
    with pytest.raises(RunLifecycleError, match="superseded"):
        store.create(stale_run)

    conflicting_data = revised.model_dump(mode="json")
    conflicting_data["id"] = new_record_id("expectation")
    conflicting_data["created_at"] = "2026-01-03T00:00:00Z"
    conflicting_data["outcome"] = {"kind": "return", "value": 999}
    conflicting_data["supersedes"] = None
    conflicting = Expectation.model_validate(conflicting_data)
    store.expectations.save(conflicting)

    conflicted_run = make_run(project_uuid, target, revision, [(cases[0], revised)])
    with pytest.raises(RunLifecycleError, match="conflicting"):
        store.create(conflicted_run)


def test_run_rejects_expectations_from_another_revision(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    revision_data = revision.model_dump(mode="json")
    revision_data["id"] = new_record_id("target-revision")
    revision_data["created_at"] = "2026-01-02T00:00:00Z"
    revision_data["revision"] = 2
    new_revision = TargetRevision.model_validate(revision_data)
    store.targets.add_revision(new_revision)

    run = make_run(project_uuid, target, new_revision, [(cases[0], expectations[0])])
    with pytest.raises(RunLifecycleError, match="run expectation must use"):
        store.create(run)


def test_run_preserves_unknown_git_state_without_a_fingerprint(
    tmp_path: Path,
) -> None:
    store, project_uuid, target, revision, cases, expectations = make_world(tmp_path)
    run = make_run(project_uuid, target, revision, [(cases[0], expectations[0])])
    store.create(run)

    assert store.get(run.id).git_dirty is None
    invalid_run = run.model_dump(mode="json")
    invalid_run["dirty_fingerprint"] = "not-a-real-fingerprint"
    with pytest.raises(ValueError, match="requires known dirty Git state"):
        Run.model_validate(invalid_run)
