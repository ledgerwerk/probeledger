"""Deterministic, bounded exploration context derived from durable records."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from probeledger.models import Expectation, Observation
from probeledger.repository import (
    CaseStore,
    CategoryStore,
    ExpectationStore,
    RunStore,
    SessionStore,
    TargetStore,
)


@dataclass(frozen=True)
class CategorySuggestion:
    category_id: str
    slug: str
    title: str
    status: str
    priority: int
    case_count: int
    latest_mismatches: int
    unresolved_expectations: int
    representative_boundaries: tuple[Any, ...]


@dataclass(frozen=True)
class ExplorationContext:
    target_id: str
    target_slug: str
    target_description: str
    target_revision_id: str
    policy_refs: tuple[str, ...]
    comparison_default: dict[str, Any]
    suggestions: tuple[CategorySuggestion, ...]
    total_suggestions: int
    offset: int
    limit: int
    next_offset: int | None
    recent_mismatches: tuple[Observation, ...]
    unresolved_expectations: tuple[Expectation, ...]
    prior_attempts: dict[str, int]
    session_id: str | None
    remaining_new_case_budget: int | None
    next_commands: tuple[str, ...]


def _latest_by_case(observations: list[Observation]) -> dict[str, Observation]:
    """Select a latest observation for every case.

    post: set(__return__) == {o.case_id for o in observations}
    post: all(o in observations and o.case_id == case_id for case_id, o in __return__.items())
    post: all((o.created_at, o.id) <= (__return__[o.case_id].created_at, __return__[o.case_id].id) for o in observations)
    """
    latest: dict[str, Observation] = {}
    for observation in sorted(
        observations, key=lambda item: (item.created_at, item.id)
    ):
        latest[observation.case_id] = observation
    return latest


def build_exploration_context(
    data_root: Path,
    project_uuid: str,
    target_id: str,
    *,
    limit: int = 10,
    offset: int = 0,
    session_id: str | None = None,
) -> ExplorationContext:
    """Return a stable page of category suggestions and compact prior evidence.

    post: __return__.limit == limit and __return__.offset == offset
    post: len(__return__.suggestions) <= limit
    post: __return__.next_offset == (offset + limit if offset + limit < __return__.total_suggestions else None)
    post: len(__return__.recent_mismatches) <= 5 and all(o.comparison_outcome == 'mismatch' for o in __return__.recent_mismatches)
    post: len(__return__.unresolved_expectations) <= 5 and all(e.outcome is None for e in __return__.unresolved_expectations)
    post: __return__.remaining_new_case_budget is None or __return__.remaining_new_case_budget >= 0
    """
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError(
            "exploration pagination requires 1 <= limit <= 100 and offset >= 0"
        )

    targets = TargetStore(data_root, project_uuid)
    target = targets.get(target_id)
    revision = targets.active_revision(target_id)
    categories = CategoryStore(data_root, project_uuid)
    cases = CaseStore(data_root, project_uuid)
    expectations = ExpectationStore(data_root, project_uuid)
    runs = RunStore(data_root, project_uuid)
    sessions = SessionStore(data_root, project_uuid)

    target_cases = [case for case in cases.list() if case.target_id == target_id]
    category_cases = {
        category.id: [case for case in target_cases if category.id in case.category_ids]
        for category in categories.for_target(target_id)
    }
    target_runs = [run for run in runs.list() if run.target_id == target_id]
    run_by_id = {run.id: run for run in target_runs}
    target_observations = [
        observation
        for observation in runs.observations.list()
        if observation.run_id in run_by_id
    ]
    current_observations = [
        observation
        for observation in target_observations
        if run_by_id[observation.run_id].target_revision_id == revision.id
    ]
    latest = _latest_by_case(current_observations)

    unresolved = [
        expectation
        for case in target_cases
        for expectation in expectations.unresolved_for_case(case.id, revision.id)
    ]
    unresolved.sort(key=lambda item: (item.created_at, item.id), reverse=True)

    suggestions: list[CategorySuggestion] = []
    for category in categories.for_target(target_id):
        status = categories.current_status(category.id)
        if status in {"deferred", "not-applicable"}:
            continue
        category_case_list = category_cases[category.id]
        category_case_ids = {case.id for case in category_case_list}
        unresolved_count = sum(
            len(expectations.unresolved_for_case(case.id, revision.id))
            for case in category_case_list
        )
        mismatch_count = sum(
            latest[case_id].comparison_outcome == "mismatch"
            for case_id in category_case_ids
            if case_id in latest
        )
        suggestions.append(
            CategorySuggestion(
                category_id=category.id,
                slug=category.slug,
                title=category.title,
                status=status,
                priority=category.priority,
                case_count=len(category_case_list),
                latest_mismatches=mismatch_count,
                unresolved_expectations=unresolved_count,
                representative_boundaries=tuple(category.representative_boundaries),
            )
        )
    status_rank = {"unexplored": 0, "explored": 1}
    suggestions.sort(
        key=lambda item: (
            status_rank.get(item.status, 2),
            bool(item.case_count),
            -item.priority,
            -item.latest_mismatches,
            item.case_count,
            item.category_id,
        )
    )
    selected = suggestions[offset : offset + limit]
    next_offset = offset + limit if offset + limit < len(suggestions) else None

    recent_mismatches = sorted(
        (
            observation
            for observation in current_observations
            if observation.comparison_outcome == "mismatch"
        ),
        key=lambda item: (item.created_at, item.id),
        reverse=True,
    )[:5]
    previous_revision_cases = {
        observation.case_id
        for observation in target_observations
        if run_by_id[observation.run_id].target_revision_id != revision.id
    }
    current_case_ids = set(latest)
    prior_attempts = {
        "cases": len(target_cases),
        "attempted_cases": len(current_case_ids),
        "observations": len(current_observations),
        "latest_matches": sum(
            observation.comparison_outcome == "match" for observation in latest.values()
        ),
        "latest_mismatches": sum(
            observation.comparison_outcome == "mismatch"
            for observation in latest.values()
        ),
        "infrastructure_failures": sum(
            observation.comparison_outcome
            in {"timeout", "execution_error", "interrupted"}
            for observation in current_observations
        ),
        "stale_cases": len(previous_revision_cases - current_case_ids),
    }

    remaining_budget: int | None = None
    if session_id is not None:
        session = sessions.get(session_id)
        if session_id and target_id not in session.target_ids:
            raise ValueError("exploration session does not include the target")
        if sessions.status(session_id) != "open":
            raise ValueError("exploration session is finished")
        case_budget = session.limits.get("new_cases")
        if case_budget is not None:
            used = sum(case.session_id == session_id for case in target_cases)
            remaining_budget = max(0, case_budget - used)

    return ExplorationContext(
        target_id=target.id,
        target_slug=target.slug,
        target_description=target.description,
        target_revision_id=revision.id,
        policy_refs=tuple(revision.policy_refs),
        comparison_default=revision.comparison_default.model_dump(mode="json"),
        suggestions=tuple(selected),
        total_suggestions=len(suggestions),
        offset=offset,
        limit=limit,
        next_offset=next_offset,
        recent_mismatches=tuple(recent_mismatches),
        unresolved_expectations=tuple(unresolved[:5]),
        prior_attempts=prior_attempts,
        session_id=session_id,
        remaining_new_case_budget=remaining_budget,
        next_commands=("case lookup", "case add", "session decision"),
    )
