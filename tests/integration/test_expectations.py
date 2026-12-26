from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from probeledger.errors import (
    DuplicateRecordError,
    ExpectationConflictError,
    ExpectationPolicyError,
)
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import (
    Case,
    Expectation,
    Review,
    Target,
    TargetActivation,
    TargetRevision,
)
from probeledger.repository import (
    CaseStore,
    ExpectationStore,
    ReviewStore,
    TargetStore,
)
from probeledger.storage import init_project


def make_revision(
    project_uuid: str,
    target_id: str,
    revision_number: int,
    callable_name: str = "sample:convert",
) -> TargetRevision:
    return TargetRevision.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-revision"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target_id,
            "revision": revision_number,
            "callable": callable_name,
            "python_executable": "python",
            "timeout_seconds": 10.0,
            "comparison_default": {"kind": "exact"},
        }
    )


def make_world(
    tmp_path: Path,
) -> tuple[TargetStore, ExpectationStore, ReviewStore, Target, TargetRevision, Case]:
    project = tmp_path / "sample"
    init_project(project)
    layout = load_layout(project)
    root = layout.mounts["data"].path
    target_id = new_record_id("target")
    revision = make_revision(layout.project_uuid, target_id, 1)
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
    targets = TargetStore(root, layout.project_uuid)
    targets.create(target, revision)

    args = [1]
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
            "rationale": "A basic test input.",
            "source": "human",
        }
    )
    CaseStore(root, layout.project_uuid).create_or_get(case)
    return (
        targets,
        ExpectationStore(root, layout.project_uuid),
        ReviewStore(root, layout.project_uuid),
        target,
        revision,
        case,
    )


def make_expectation(
    project_uuid: str,
    case: Case,
    revision: TargetRevision,
    value: str | None,
    *,
    supersedes: str | None = None,
) -> Expectation:
    return Expectation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("expectation"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "case_id": case.id,
            "target_revision_id": revision.id,
            "outcome": None if value is None else {"kind": "return", "value": value},
            "comparator": {"kind": "exact"},
            "rationale": "Expectation captured before execution.",
            "oracle_kind": "documented",
            "author": "test-author",
            "supersedes": supersedes,
            "unresolved_reason": "The policy is not specified."
            if value is None
            else None,
        }
    )


def make_review(
    project_uuid: str,
    expectation_id: str,
    decision: str,
    *,
    prior_revision_id: str | None = None,
) -> Review:
    return Review.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("review"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "reviewer:human",
            "subject_kind": "expectation",
            "subject_id": expectation_id,
            "decision": decision,
            "reason": "Reviewed against the documented policy.",
            "evidence": ["docs/policy.md"],
            "prior_revision_id": prior_revision_id,
        }
    )


def test_target_revision_history_and_activation_are_append_only(tmp_path: Path) -> None:
    targets, _, _, target, initial, _ = make_world(tmp_path)
    replacement = make_revision(
        target.project_uuid,
        target.id,
        2,
        callable_name="sample:convert_v2",
    )

    targets.add_revision(replacement)
    assert targets.active_revision(target.id) == initial

    activation = TargetActivation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-activation"),
            "created_at": "2026-01-02T00:00:00Z",
            "project_uuid": target.project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "target_revision_id": replacement.id,
            "reason": "Select the updated callable configuration.",
        }
    )
    targets.activate_revision(activation)

    assert targets.active_revision(target.id) == replacement
    assert [item.revision for item in targets.revision_history(target.id)] == [1, 2]
    assert targets.get(target.id) == target
    assert targets.get(target.id).active_revision_id == initial.id

    with pytest.raises(ExpectationPolicyError, match="revision must be 3"):
        targets.add_revision(
            make_revision(target.project_uuid, target.id, 4, "sample:convert_v4")
        )


def test_expectation_conflicts_are_retained_and_reported(tmp_path: Path) -> None:
    _, expectations, _, target, revision, case = make_world(tmp_path)
    first = make_expectation(target.project_uuid, case, revision, "one")
    conflicting = make_expectation(target.project_uuid, case, revision, "uno")

    expectations.save(first)
    expectations.save(conflicting)

    assert expectations.for_case(case.id, revision.id) == [first, conflicting]
    assert expectations.current_for_case(case.id, revision.id) == [first, conflicting]
    assert expectations.conflicts_for(case.id, revision.id) == [first, conflicting]


def test_supersession_and_reviews_preserve_original_records(tmp_path: Path) -> None:
    _, expectations, reviews, target, revision, case = make_world(tmp_path)
    original = make_expectation(target.project_uuid, case, revision, "one")
    replacement = make_expectation(
        target.project_uuid,
        case,
        revision,
        "uno",
        supersedes=original.id,
    )
    expectations.save(record=original)
    expectations.save(replacement)

    review = make_review(target.project_uuid, replacement.id, "approve")
    reviews.save(record=review)

    assert expectations.get(original.id) == original
    assert expectations.get(replacement.id) == replacement
    assert expectations.current_for_case(case.id, revision.id) == [replacement]
    assert reviews.for_expectation(replacement.id) == [review]
    assert reviews.latest_for_expectation(replacement.id) == review
    with pytest.raises(DuplicateRecordError):
        reviews.save(review)


def test_unresolved_or_conflicting_expectations_cannot_be_approved(
    tmp_path: Path,
) -> None:
    _, expectations, reviews, target, revision, case = make_world(tmp_path)
    unresolved = make_expectation(target.project_uuid, case, revision, None)
    expectations.save(unresolved)

    assert expectations.unresolved_for_case(case.id, revision.id) == [unresolved]
    with pytest.raises(ExpectationPolicyError, match="unresolved"):
        reviews.save(make_review(target.project_uuid, unresolved.id, "approve"))
    reviews.save(make_review(target.project_uuid, unresolved.id, "reject"))

    resolved = make_expectation(target.project_uuid, case, revision, "one")
    other = make_expectation(target.project_uuid, case, revision, "uno")
    expectations.save(resolved)
    expectations.save(other)
    with pytest.raises(ExpectationConflictError, match="conflicting"):
        reviews.save(make_review(target.project_uuid, resolved.id, "approve"))


def test_expectation_supersession_must_be_same_case_and_single_successor(
    tmp_path: Path,
) -> None:
    _, expectations, _, target, revision, case = make_world(tmp_path)
    original = make_expectation(target.project_uuid, case, revision, "one")
    expectations.save(original)
    replacement = make_expectation(
        target.project_uuid,
        case,
        revision,
        "uno",
        supersedes=original.id,
    )
    expectations.save(replacement)
    second_replacement = make_expectation(
        target.project_uuid,
        case,
        revision,
        "un",
        supersedes=original.id,
    )

    with pytest.raises(ExpectationPolicyError, match="already been superseded"):
        expectations.save(second_replacement)


def test_expectation_reviews_require_an_explicit_actor_and_reason() -> None:
    value = {
        "schema_version": 1,
        "id": new_record_id("review"),
        "created_at": "2026-01-01T00:00:00Z",
        "project_uuid": str(uuid4()),
        "subject_kind": "expectation",
        "subject_id": new_record_id("expectation"),
        "decision": "approve",
        "reason": "",
    }

    with pytest.raises(ValidationError):
        Review.model_validate(value)
    with pytest.raises(ValidationError):
        Review.model_validate({**value, "actor": "reviewer"})
    with pytest.raises(ValidationError):
        Review.model_validate({**value, "actor": " ", "reason": "policy checked"})
