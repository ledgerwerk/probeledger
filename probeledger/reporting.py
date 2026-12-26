"""Deterministic regression, coverage, and approved-fixture reports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from probeledger.comparison import compare_expectation
from probeledger.models import Observation
from probeledger.repository import (
    CaseStore,
    CategoryStore,
    ExpectationStore,
    ReviewStore,
    RunStore,
    TargetStore,
)


@dataclass(frozen=True)
class EvidenceTransition:
    case_id: str
    expectation_id: str
    prior_observation: Observation
    current_observation: Observation


@dataclass(frozen=True)
class RegressionReport:
    target_id: str
    target_revision_id: str
    regressions: tuple[EvidenceTransition, ...]
    possible_fixes: tuple[EvidenceTransition, ...]
    hypothesis_mismatches: tuple[Observation, ...]


@dataclass(frozen=True)
class CoverageReport:
    target_id: str
    target_revision_id: str
    case_count: int
    compared_cases: int
    reviewed_expectations: int
    unresolved_expectations: int
    latest_matches: int
    latest_mismatches: int
    approved_mismatches: int
    hypothesis_mismatches: int
    infrastructure_failures: int
    stale_evidence_cases: int
    unexplored_categories: int
    category_case_counts: dict[str, int]


def _latest_by_pair(
    observations: list[Observation],
) -> dict[tuple[str, str], Observation]:
    """Select a latest observation for every case and expectation pair.

    post: set(__return__) == {(o.case_id, o.expectation_id) for o in observations}
    post: all(o in observations and (o.case_id, o.expectation_id) == pair for pair, o in __return__.items())
    post: all((o.created_at, o.id) <= (__return__[(o.case_id, o.expectation_id)].created_at, __return__[(o.case_id, o.expectation_id)].id) for o in observations)
    """
    latest: dict[tuple[str, str], Observation] = {}
    for observation in sorted(
        observations, key=lambda item: (item.created_at, item.id)
    ):
        latest[(observation.case_id, observation.expectation_id)] = observation
    return latest


def _target_evidence(
    data_root: Path,
    project_uuid: str,
    target_id: str,
) -> tuple[str, dict[str, Any], list[Observation], list[Observation]]:
    targets = TargetStore(data_root, project_uuid)
    targets.get(target_id)
    revision = targets.active_revision(target_id)
    runs = RunStore(data_root, project_uuid)
    target_runs = [run for run in runs.list() if run.target_id == target_id]
    run_by_id = {run.id: run for run in target_runs}
    all_observations = [
        observation
        for observation in runs.observations.list()
        if observation.run_id in run_by_id
    ]
    current_observations = [
        observation
        for observation in all_observations
        if run_by_id[observation.run_id].target_revision_id == revision.id
    ]
    return revision.id, run_by_id, all_observations, current_observations


def detect_regressions(
    data_root: Path,
    project_uuid: str,
    target_id: str,
) -> RegressionReport:
    """Compare current behavior with prior actuals under approved current oracles.

    post: __return__.target_id == target_id
    """
    revision_id, run_by_id, all_observations, current_observations = _target_evidence(
        data_root, project_uuid, target_id
    )
    prior: dict[str, Observation] = {}
    current: dict[str, Observation] = {}
    for observation in sorted(
        all_observations, key=lambda item: (item.created_at, item.id)
    ):
        if (
            observation.actual is not None
            and run_by_id[observation.run_id].target_revision_id != revision_id
        ):
            prior[observation.case_id] = observation
    for observation in sorted(
        current_observations, key=lambda item: (item.created_at, item.id)
    ):
        current[observation.case_id] = observation

    expectations = ExpectationStore(data_root, project_uuid)
    reviews = ReviewStore(data_root, project_uuid)
    target_cases = [
        case
        for case in CaseStore(data_root, project_uuid).list()
        if case.target_id == target_id
    ]
    current_expectations = {
        case.id: active[0]
        for case in target_cases
        if (active := expectations.current_for_case(case.id, revision_id))
        and not expectations.conflicts_for(case.id, revision_id)
    }
    regressions: list[EvidenceTransition] = []
    possible_fixes: list[EvidenceTransition] = []
    hypothesis_mismatches: list[Observation] = []

    for case_id, current_observation in sorted(current.items()):
        expectation = current_expectations.get(case_id)
        if expectation is None or current_observation.actual is None:
            continue
        current_outcome = compare_expectation(expectation, current_observation.actual)
        if current_outcome == "unresolved":
            continue
        latest_review = reviews.latest_for_expectation(expectation.id)
        approved = latest_review is not None and latest_review.decision == "approve"
        if current_outcome == "mismatch" and not approved:
            hypothesis_mismatches.append(current_observation)
        prior_observation = prior.get(case_id)
        if (
            not approved
            or prior_observation is None
            or prior_observation.actual is None
        ):
            continue
        prior_outcome = compare_expectation(expectation, prior_observation.actual)
        transition = EvidenceTransition(
            case_id=case_id,
            expectation_id=expectation.id,
            prior_observation=prior_observation,
            current_observation=current_observation,
        )
        if prior_outcome == "match" and current_outcome == "mismatch":
            regressions.append(transition)
        elif prior_outcome == "mismatch" and current_outcome == "match":
            possible_fixes.append(transition)

    return RegressionReport(
        target_id=target_id,
        target_revision_id=revision_id,
        regressions=tuple(regressions),
        possible_fixes=tuple(possible_fixes),
        hypothesis_mismatches=tuple(hypothesis_mismatches),
    )


def coverage_report(
    data_root: Path,
    project_uuid: str,
    target_id: str,
) -> CoverageReport:
    """Summarize current-revision evidence without treating hypotheses as approved.

    post: __return__.target_id == target_id
    post: __return__.approved_mismatches + __return__.hypothesis_mismatches == __return__.latest_mismatches
    post: all(count >= 0 for count in __return__.category_case_counts.values())
    """
    revision_id, run_by_id, all_observations, current_observations = _target_evidence(
        data_root, project_uuid, target_id
    )
    cases = CaseStore(data_root, project_uuid)
    categories = CategoryStore(data_root, project_uuid)
    expectations = ExpectationStore(data_root, project_uuid)
    reviews = ReviewStore(data_root, project_uuid)
    target_cases = [case for case in cases.list() if case.target_id == target_id]
    active_expectations = [
        expectation
        for case in target_cases
        for expectation in expectations.current_for_case(case.id)
    ]
    current_expectation_ids = {item.id for item in active_expectations}
    comparable_observations = [
        observation
        for observation in current_observations
        if observation.expectation_id in current_expectation_ids
    ]
    latest = _latest_by_pair(comparable_observations)
    latest_matches = [
        observation
        for observation in latest.values()
        if observation.comparison_outcome == "match"
    ]
    latest_mismatches = [
        observation
        for observation in latest.values()
        if observation.comparison_outcome == "mismatch"
    ]
    approved_mismatches = sum(
        (review := reviews.latest_for_expectation(observation.expectation_id))
        is not None
        and review.decision == "approve"
        for observation in latest_mismatches
    )
    stale_case_ids = {
        observation.case_id
        for observation in all_observations
        if run_by_id[observation.run_id].target_revision_id != revision_id
    } - {observation.case_id for observation in comparable_observations}
    category_counts = {
        category.id: sum(category.id in case.category_ids for case in target_cases)
        for category in categories.for_target(target_id)
    }
    unresolved = sum(expectation.outcome is None for expectation in active_expectations)
    reviewed = sum(
        reviews.latest_for_expectation(expectation.id) is not None
        for expectation in active_expectations
    )
    compared_case_ids = {
        observation.case_id for observation in latest_matches + latest_mismatches
    }
    infrastructure_failures = sum(
        observation.comparison_outcome in {"timeout", "execution_error", "interrupted"}
        for observation in comparable_observations
    )

    return CoverageReport(
        target_id=target_id,
        target_revision_id=revision_id,
        case_count=len(target_cases),
        compared_cases=len(compared_case_ids),
        reviewed_expectations=reviewed,
        unresolved_expectations=unresolved,
        latest_matches=len(latest_matches),
        latest_mismatches=len(latest_mismatches),
        approved_mismatches=approved_mismatches,
        hypothesis_mismatches=len(latest_mismatches) - approved_mismatches,
        infrastructure_failures=infrastructure_failures,
        stale_evidence_cases=len(stale_case_ids),
        unexplored_categories=sum(
            categories.current_status(category.id) == "unexplored"
            for category in categories.for_target(target_id)
        ),
        category_case_counts=category_counts,
    )


def export_approved_fixtures(
    data_root: Path,
    project_uuid: str,
    target_id: str,
) -> dict[str, Any]:
    """Export only approved, resolved expectations for the active revision.

    raises: RecordNotFoundError
    post: __return__['schema_version'] == 1
    post: __return__['target_id'] == target_id
    post: __return__['target_revision_id'] == revision.id
    post: all(item['target_revision_id'] == revision.id for item in __return__['fixtures'])
    """
    targets = TargetStore(data_root, project_uuid)
    target = targets.get(target_id)
    revision = targets.active_revision(target_id)
    cases = CaseStore(data_root, project_uuid)
    expectations = ExpectationStore(data_root, project_uuid)
    reviews = ReviewStore(data_root, project_uuid)
    fixtures: list[dict[str, Any]] = []
    for case in sorted(
        (item for item in cases.list() if item.target_id == target.id),
        key=lambda item: item.id,
    ):
        current = expectations.current_for_case(case.id, revision.id)
        if expectations.conflicts_for(case.id, revision.id):
            continue
        for expectation in current:
            review = reviews.latest_for_expectation(expectation.id)
            if (
                expectation.outcome is None
                or review is None
                or review.decision != "approve"
            ):
                continue
            fixtures.append(
                {
                    "case_id": case.id,
                    "expectation_id": expectation.id,
                    "target_revision_id": revision.id,
                    "invocation": case.invocation.model_dump(mode="json"),
                    "expected": expectation.outcome.model_dump(mode="json"),
                    "comparator": expectation.comparator.model_dump(mode="json"),
                }
            )
    return {
        "schema_version": 1,
        "target_id": target.id,
        "target_revision_id": revision.id,
        "fixtures": fixtures,
    }
