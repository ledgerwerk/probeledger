import sys
from pathlib import Path

import pytest

from probeledger.errors import ExpectationPolicyError
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import (
    Case,
    Expectation,
    Finding,
    Observation,
    ReturnOutcome,
    Review,
    Run,
    RunEvent,
    Target,
    TargetActivation,
    TargetRevision,
)
from probeledger.reporting import (
    coverage_report,
    detect_regressions,
    export_approved_fixtures,
)
from probeledger.repository import (
    CaseStore,
    ExpectationStore,
    FindingStore,
    ReviewStore,
    RunStore,
    TargetStore,
)
from probeledger.storage import init_project


def make_world(
    tmp_path: Path,
) -> tuple[Path, str, Target, TargetRevision, list[Case], list[Expectation]]:
    project = tmp_path / "sample"
    init_project(project)
    layout = load_layout(project)
    data_root = layout.mounts["data"].path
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
            "timeout_seconds": 5.0,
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
            "description": "A report fixture target.",
            "adapter_kind": "python_callable",
            "active_revision_id": revision.id,
        }
    )
    TargetStore(data_root, layout.project_uuid).create(target, revision)
    cases = []
    expectations = []
    for value in (1, 2, 3, 4):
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
                "rationale": "A report fixture input.",
                "source": "human",
            }
        )
        CaseStore(data_root, layout.project_uuid).create_or_get(case)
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
                "rationale": "Documented expected value.",
                "oracle_kind": "documented",
                "author": "test-author",
            }
        )
        ExpectationStore(data_root, layout.project_uuid).save(expectation)
        cases.append(case)
        expectations.append(expectation)
    return data_root, layout.project_uuid, target, revision, cases, expectations


def make_run(
    project_uuid: str,
    target: Target,
    revision: TargetRevision,
    links: list[tuple[Case, Expectation]],
) -> Run:
    return Run.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("run"),
            "created_at": "2026-01-02T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "target_revision_id": revision.id,
            "case_expectations": [
                {"case_id": case.id, "expectation_id": expectation.id}
                for case, expectation in links
            ],
            "python_version": sys.version.split()[0],
            "git_dirty": False,
        }
    )


def make_observation(
    project_uuid: str,
    run: Run,
    case: Case,
    expectation: Expectation,
    actual: int,
    comparison_outcome: str,
    created_at: str,
) -> Observation:
    return Observation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("observation"),
            "created_at": created_at,
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "run_id": run.id,
            "case_id": case.id,
            "expectation_id": expectation.id,
            "actual": ReturnOutcome.model_validate(
                {"kind": "return", "value": actual}
            ).model_dump(mode="json"),
            "comparison_outcome": comparison_outcome,
            "duration_seconds": 0.01,
        }
    )


def finish_run(project_uuid: str, store: RunStore, run: Run) -> None:
    store.finish(
        RunEvent.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("run-event"),
                "created_at": "2026-01-02T00:01:00Z",
                "project_uuid": project_uuid,
                "actor": "test-agent",
                "run_id": run.id,
                "status": "completed",
            }
        )
    )


def review_expectation(
    project_uuid: str,
    expectation: Expectation,
    decision: str,
) -> Review:
    return Review.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("review"),
            "created_at": "2026-01-03T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-reviewer",
            "subject_kind": "expectation",
            "subject_id": expectation.id,
            "decision": decision,
            "reason": "Expectation was reviewed against the documented policy.",
        }
    )


def review_finding(
    project_uuid: str,
    finding: Finding,
    decision: str,
) -> Review:
    return Review.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("review"),
            "created_at": "2026-01-04T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-reviewer",
            "subject_kind": "finding",
            "subject_id": finding.id,
            "decision": decision,
            "reason": "Independent review supports this transition.",
        }
    )


def test_reports_findings_review_transitions_and_approved_fixtures(
    tmp_path: Path,
) -> None:
    data_root, project_uuid, target, revision_one, cases, expectations = make_world(
        tmp_path
    )
    run_store = RunStore(data_root, project_uuid)
    first_run = make_run(
        project_uuid,
        target,
        revision_one,
        list(zip(cases, expectations, strict=True)),
    )
    run_store.create(first_run)
    first_values = ((1, "match"), (99, "mismatch"), (99, "mismatch"), (4, "match"))
    first_observations = [
        make_observation(
            project_uuid,
            first_run,
            case,
            expectation,
            actual,
            outcome,
            "2026-01-02T00:00:00Z",
        )
        for (case, expectation), (actual, outcome) in zip(
            zip(cases, expectations, strict=True), first_values, strict=True
        )
    ]
    for observation in first_observations:
        run_store.append_observation(observation)
    finish_run(project_uuid, run_store, first_run)

    reviews = ReviewStore(data_root, project_uuid)
    for expectation in (expectations[0], expectations[1], expectations[3]):
        reviews.save(review_expectation(project_uuid, expectation, "approve"))
    reviews.save(review_expectation(project_uuid, expectations[2], "reject"))

    target_store = TargetStore(data_root, project_uuid)
    revision_two = TargetRevision.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-revision"),
            "created_at": "2026-01-05T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "revision": 2,
            "callable": "sample:convert",
            "python_executable": sys.executable,
            "timeout_seconds": 5.0,
            "comparison_default": {"kind": "exact"},
        }
    )
    target_store.add_revision(revision_two)
    target_store.activate_revision(
        TargetActivation.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("target-activation"),
                "created_at": "2026-01-05T00:00:01Z",
                "project_uuid": project_uuid,
                "actor": "test-agent",
                "target_id": target.id,
                "target_revision_id": revision_two.id,
                "reason": "Test a new source revision.",
            }
        )
    )

    current_expectations: list[Expectation] = []
    expectation_store = ExpectationStore(data_root, project_uuid)
    for index, decision in ((0, "approve"), (1, "approve"), (2, "reject")):
        current_expectation = Expectation.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("expectation"),
                "created_at": "2026-01-05T00:00:02Z",
                "project_uuid": project_uuid,
                "actor": "test-agent",
                "case_id": cases[index].id,
                "target_revision_id": revision_two.id,
                "outcome": {"kind": "return", "value": index + 1},
                "comparator": {"kind": "exact"},
                "rationale": "The policy remains unchanged on the new revision.",
                "oracle_kind": "documented",
                "author": "test-author",
            }
        )
        expectation_store.save(current_expectation)
        reviews.save(review_expectation(project_uuid, current_expectation, decision))
        current_expectations.append(current_expectation)
    second_run = make_run(
        project_uuid,
        target,
        revision_two,
        list(zip(cases[:3], current_expectations, strict=True)),
    )
    run_store.create(second_run)
    second_values = ((99, "mismatch"), (2, "match"), (99, "mismatch"))
    second_observations = [
        make_observation(
            project_uuid,
            second_run,
            case,
            expectation,
            actual,
            outcome,
            "2026-01-06T00:00:00Z",
        )
        for (case, expectation), (actual, outcome) in zip(
            zip(cases[:3], current_expectations, strict=True),
            second_values,
            strict=True,
        )
    ]
    for observation in second_observations:
        run_store.append_observation(observation)
    finish_run(project_uuid, run_store, second_run)

    regression_report = detect_regressions(data_root, project_uuid, target.id)
    assert [item.expectation_id for item in regression_report.regressions] == [
        current_expectations[0].id
    ]
    assert [item.expectation_id for item in regression_report.possible_fixes] == [
        current_expectations[1].id
    ]
    assert regression_report.hypothesis_mismatches == (second_observations[2],)

    coverage = coverage_report(data_root, project_uuid, target.id)
    assert coverage.case_count == 4
    assert coverage.compared_cases == 3
    assert coverage.reviewed_expectations == 7
    assert coverage.latest_matches == 1
    assert coverage.latest_mismatches == 2
    assert coverage.approved_mismatches == 1
    assert coverage.hypothesis_mismatches == 1
    assert coverage.stale_evidence_cases == 1

    fixtures = export_approved_fixtures(data_root, project_uuid, target.id)
    assert {item["expectation_id"] for item in fixtures["fixtures"]} == {
        current_expectations[0].id,
        current_expectations[1].id,
    }
    assert fixtures["target_revision_id"] == revision_two.id

    finding = Finding.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("finding"),
            "created_at": "2026-01-06T00:01:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "observation_ids": [second_observations[0].id],
            "title": "Approved behavior regressed.",
            "suspected_root_cause": "The revision changed integer conversion.",
            "minimized_case_id": cases[0].id,
        }
    )
    FindingStore(data_root, project_uuid).save(record=finding)
    assert reviews.finding_status(finding.id) == "suspected"
    with pytest.raises(ExpectationPolicyError, match="cannot transition"):
        reviews.save(review_finding(project_uuid, finding, "resolve"))
    reviews.save(review_finding(project_uuid, finding, "confirm"))
    assert reviews.finding_status(finding.id) == "confirmed"
    reviews.save(review_finding(project_uuid, finding, "resolve"))
    assert reviews.finding_status(finding.id) == "resolved"
    reviews.save(review_finding(project_uuid, finding, "reopen"))
    assert reviews.finding_status(finding.id) == "reopened"
