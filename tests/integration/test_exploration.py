import sys
from pathlib import Path

import pytest

from probeledger.errors import ExpectationPolicyError, RecordNotFoundError
from probeledger.exploration import build_exploration_context
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import (
    Case,
    Category,
    CategoryEvent,
    Expectation,
    Observation,
    ReturnOutcome,
    Run,
    RunEvent,
    Session,
    SessionEvent,
    Target,
    TargetRevision,
)
from probeledger.repository import (
    CaseStore,
    CategoryStore,
    ExpectationStore,
    RunStore,
    SessionStore,
    TargetStore,
)
from probeledger.storage import init_project


def make_world(tmp_path: Path) -> tuple[Path, str, Target, TargetRevision]:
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
            "policy_refs": ["docs/policy.md"],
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
            "description": "A fixture for deterministic exploration.",
            "adapter_kind": "python_callable",
            "active_revision_id": revision.id,
        }
    )
    TargetStore(data_root, layout.project_uuid).create(target, revision)
    return data_root, layout.project_uuid, target, revision


def make_category(
    project_uuid: str,
    target: Target,
    slug: str,
    *,
    priority: int,
    status: str = "unexplored",
    reason: str | None = None,
    parent_category_id: str | None = None,
) -> Category:
    return Category.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("category"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "parent_category_id": parent_category_id,
            "slug": slug,
            "title": slug.replace("-", " ").title(),
            "description": f"Inputs for {slug}.",
            "representative_boundaries": [0, 1, -1],
            "priority": priority,
            "rationale": "Declared as a relevant behavior boundary.",
            "status": status,
            "review_reason": reason,
        }
    )


def make_session(
    project_uuid: str,
    target: Target,
    revision: TargetRevision,
    *,
    budget: int = 3,
) -> Session:
    return Session.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("session"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_ids": [target.id],
            "purpose": "Explore declared behavior boundaries.",
            "limits": {"new_cases": budget},
            "starting_revision_id": revision.id,
        }
    )


def make_case(
    project_uuid: str,
    target: Target,
    args: list[object],
    *,
    category_ids: list[str] | None = None,
    session_id: str | None = None,
    parent_case_id: str | None = None,
) -> Case:
    kwargs: dict[str, object] = {}
    return Case.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("case"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "invocation": {"args": args, "kwargs": kwargs},
            "input_fingerprint": input_fingerprint(target.id, args, kwargs),
            "category_ids": category_ids or [],
            "rationale": "A distinct typed input.",
            "source": "harness",
            "parent_case_id": parent_case_id,
            "session_id": session_id,
        }
    )


def make_expectation(
    project_uuid: str,
    case: Case,
    revision: TargetRevision,
    *,
    unresolved: bool = False,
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
            "outcome": None
            if unresolved
            else {"kind": "return", "value": case.invocation.args[0]},
            "comparator": {"kind": "exact"},
            "rationale": "Test oracle was recorded before execution.",
            "oracle_kind": "human",
            "author": "test-author",
            "unresolved_reason": "Policy needs review." if unresolved else None,
        }
    )


def make_session_event(
    project_uuid: str,
    session: Session,
    kind: str,
) -> SessionEvent:
    return SessionEvent.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("session-event"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "session_id": session.id,
            "kind": kind,
            "details": {"action": "test"},
            "stop_reason": "Budget reached." if kind == "finished" else None,
        }
    )


def test_categories_sessions_batch_preflight_lookup_and_pagination(
    tmp_path: Path,
) -> None:
    data_root, project_uuid, target, revision = make_world(tmp_path)
    categories = CategoryStore(data_root, project_uuid)
    high = make_category(project_uuid, target, "high-priority", priority=10)
    low = make_category(project_uuid, target, "low-priority", priority=1)
    deferred = make_category(
        project_uuid,
        target,
        "deferred-category",
        priority=20,
        status="deferred",
        reason="Policy decision is pending.",
    )
    categories.create(high)
    categories.create(low)
    categories.create(deferred)
    categories.append_event(
        CategoryEvent.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("category-event"),
                "created_at": "2026-01-02T00:00:00Z",
                "project_uuid": project_uuid,
                "actor": "test-agent",
                "category_id": high.id,
                "status": "explored",
            }
        )
    )
    assert categories.current_status(high.id) == "explored"

    sessions = SessionStore(data_root, project_uuid)
    session = make_session(project_uuid, target, revision, budget=3)
    sessions.start(session)
    sessions.append_decision(make_session_event(project_uuid, session, "decision"))

    cases = CaseStore(data_root, project_uuid)
    first = make_case(
        project_uuid,
        target,
        [1],
        category_ids=[high.id],
        session_id=session.id,
    )
    second = make_case(project_uuid, target, [2], category_ids=[low.id])
    created = cases.create_many([first, second])
    assert [was_created for _, was_created in created] == [True, True]

    duplicate = make_case(project_uuid, target, [1], category_ids=[high.id])
    third = make_case(project_uuid, target, [3], category_ids=[low.id])
    duplicate_results = cases.create_many([duplicate, third])
    assert duplicate_results[0] == (first, False)
    assert duplicate_results[1] == (third, True)
    assert cases.lookup(target.id, [1], {}) == first
    assert cases.lookup(target.id, [True], {}) is None

    before_invalid_batch = len(cases.list())
    valid_but_not_yet_saved = make_case(project_uuid, target, [4])
    invalid = make_case(
        project_uuid,
        target,
        [5],
        category_ids=[new_record_id("category")],
    )
    with pytest.raises(RecordNotFoundError):
        cases.create_many([valid_but_not_yet_saved, invalid])
    assert len(cases.list()) == before_invalid_batch

    page_one, total = cases.page_for_target(target.id, limit=1, offset=0)
    page_two, second_total = cases.page_for_target(target.id, limit=1, offset=1)
    assert total == second_total == 3
    assert page_one[0].id != page_two[0].id
    category_page, category_total = cases.page_for_target(
        target.id, limit=10, category_id=high.id
    )
    assert category_total == 1
    assert category_page == [first]

    sessions.finish(make_session_event(project_uuid, session, "finished"))
    assert sessions.status(session.id) == "finished"
    with pytest.raises(ExpectationPolicyError, match="open"):
        cases.create_or_get(make_case(project_uuid, target, [6], session_id=session.id))
    with pytest.raises(ExpectationPolicyError, match="finished"):
        sessions.append_decision(make_session_event(project_uuid, session, "decision"))


def test_exploration_ranking_is_stable_and_context_is_bounded(tmp_path: Path) -> None:
    data_root, project_uuid, target, revision = make_world(tmp_path)
    categories = CategoryStore(data_root, project_uuid)
    high = make_category(project_uuid, target, "high", priority=10)
    medium = make_category(project_uuid, target, "medium", priority=5)
    tested = make_category(project_uuid, target, "tested", priority=1)
    deferred = make_category(
        project_uuid,
        target,
        "deferred",
        priority=99,
        status="deferred",
        reason="Need a human policy decision.",
    )
    for category in (high, medium, tested, deferred):
        categories.create(category)

    session = make_session(project_uuid, target, revision, budget=3)
    SessionStore(data_root, project_uuid).start(session)
    unresolved_case = make_case(
        project_uuid,
        target,
        [1],
        category_ids=[tested.id],
        session_id=session.id,
    )
    mismatch_case = make_case(project_uuid, target, [2], category_ids=[tested.id])
    cases = CaseStore(data_root, project_uuid)
    cases.create_many([unresolved_case, mismatch_case])
    unresolved_expectation = make_expectation(
        project_uuid, unresolved_case, revision, unresolved=True
    )
    mismatch_expectation = make_expectation(project_uuid, mismatch_case, revision)
    expectations = ExpectationStore(data_root, project_uuid)
    expectations.save(unresolved_expectation)
    expectations.save(mismatch_expectation)

    run = Run.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("run"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "target_id": target.id,
            "target_revision_id": revision.id,
            "case_expectations": [
                {
                    "case_id": mismatch_case.id,
                    "expectation_id": mismatch_expectation.id,
                }
            ],
            "python_version": sys.version.split()[0],
            "git_dirty": False,
        }
    )
    run_store = RunStore(data_root, project_uuid)
    run_store.create(run)
    observation = Observation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("observation"),
            "created_at": "2026-01-02T00:00:00Z",
            "project_uuid": project_uuid,
            "actor": "test-agent",
            "run_id": run.id,
            "case_id": mismatch_case.id,
            "expectation_id": mismatch_expectation.id,
            "actual": ReturnOutcome.model_validate(
                {"kind": "return", "value": 10}
            ).model_dump(mode="json"),
            "comparison_outcome": "mismatch",
            "duration_seconds": 0.02,
        }
    )
    run_store.append_observation(observation)
    run_store.finish(
        RunEvent.model_validate(
            {
                "schema_version": 1,
                "id": new_record_id("run-event"),
                "created_at": "2026-01-02T00:00:01Z",
                "project_uuid": project_uuid,
                "actor": "test-agent",
                "run_id": run.id,
                "status": "completed",
            }
        )
    )

    first_page = build_exploration_context(
        data_root, project_uuid, target.id, limit=1, session_id=session.id
    )
    repeated_page = build_exploration_context(
        data_root, project_uuid, target.id, limit=1, session_id=session.id
    )
    second_page = build_exploration_context(
        data_root, project_uuid, target.id, limit=1, offset=1, session_id=session.id
    )
    tested_page = build_exploration_context(
        data_root, project_uuid, target.id, limit=1, offset=2, session_id=session.id
    )
    assert first_page.suggestions[0].category_id == high.id
    assert first_page == repeated_page
    assert first_page.next_offset == 1
    assert second_page.suggestions[0].category_id == medium.id
    assert first_page.total_suggestions == 3
    assert first_page.remaining_new_case_budget == 2
    assert first_page.unresolved_expectations == (unresolved_expectation,)
    assert first_page.recent_mismatches == (observation,)
    assert first_page.prior_attempts["latest_mismatches"] == 1
    tested_suggestion = tested_page.suggestions[0]
    assert tested_suggestion.category_id == tested.id
    assert tested_suggestion.latest_mismatches == 1
    assert tested_suggestion.unresolved_expectations == 1

    fresh_session = make_session(project_uuid, target, revision, budget=2)
    SessionStore(data_root, project_uuid).start(fresh_session)
    fresh_context = build_exploration_context(
        data_root, project_uuid, target.id, session_id=fresh_session.id
    )
    assert fresh_context.prior_attempts == first_page.prior_attempts
    assert fresh_context.remaining_new_case_budget == 2
