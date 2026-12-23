from uuid import uuid4

from probeledger.comparison import compare_expectation
from probeledger.fingerprints import new_record_id
from probeledger.models import ExceptionOutcome, Expectation, ReturnOutcome


def make_expectation(
    outcome: dict[str, object] | None, comparator: dict[str, object]
) -> Expectation:
    return Expectation.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("expectation"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": str(uuid4()),
            "actor": "test-agent",
            "case_id": new_record_id("case"),
            "target_revision_id": new_record_id("target-revision"),
            "outcome": outcome,
            "comparator": comparator,
            "rationale": "Test comparison behavior.",
            "oracle_kind": "documented",
            "author": "test-author",
            "unresolved_reason": "Policy is not specified."
            if outcome is None
            else None,
        }
    )


def test_exact_comparison_preserves_json_types_and_recurses() -> None:
    expectation = make_expectation(
        {"kind": "return", "value": {"items": [1, True], "text": "é"}},
        {"kind": "exact"},
    )

    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate(
                {"kind": "return", "value": {"text": "é", "items": [1, True]}}
            ),
        )
        == "match"
    )
    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate(
                {"kind": "return", "value": {"items": [1.0, True], "text": "é"}}
            ),
        )
        == "mismatch"
    )
    assert (
        compare_expectation(
            make_expectation({"kind": "return", "value": 1}, {"kind": "exact"}),
            ReturnOutcome.model_validate({"kind": "return", "value": True}),
        )
        == "mismatch"
    )


def test_numeric_tolerance_is_explicit_and_finite() -> None:
    expectation = make_expectation(
        {"kind": "return", "value": 10.0},
        {"kind": "numeric_tolerance", "absolute_tolerance": 0.1},
    )

    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate({"kind": "return", "value": 10.05}),
        )
        == "match"
    )
    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate({"kind": "return", "value": 10.2}),
        )
        == "mismatch"
    )
    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate({"kind": "return", "value": True}),
        )
        == "mismatch"
    )


def test_whitespace_policy_is_explicit_for_return_strings() -> None:
    exact = make_expectation(
        {"kind": "return", "value": "one  point"}, {"kind": "exact"}
    )
    trim = make_expectation(
        {"kind": "return", "value": " one point "},
        {"kind": "exact", "whitespace_policy": "trim"},
    )
    collapse = make_expectation(
        {"kind": "return", "value": "one point"},
        {"kind": "exact", "whitespace_policy": "collapse"},
    )
    actual = ReturnOutcome.model_validate({"kind": "return", "value": "one point"})

    assert compare_expectation(exact, actual) == "mismatch"
    assert compare_expectation(trim, actual) == "match"
    assert compare_expectation(collapse, actual) == "match"


def test_exception_comparison_uses_type_and_optional_literal_message() -> None:
    expectation = make_expectation(
        {
            "kind": "exception",
            "exception_type": "builtins.ValueError",
            "message": "bad input",
        },
        {"kind": "exception"},
    )
    actual = ExceptionOutcome.model_validate(
        {
            "kind": "exception",
            "exception_type": "builtins.ValueError",
            "message": "bad input",
        }
    )
    other = ExceptionOutcome.model_validate(
        {
            "kind": "exception",
            "exception_type": "builtins.TypeError",
            "message": "bad input",
        }
    )

    assert compare_expectation(expectation, actual) == "match"
    assert compare_expectation(expectation, other) == "mismatch"


def test_unresolved_expectation_never_becomes_a_pass_or_failure() -> None:
    expectation = make_expectation(None, {"kind": "exact"})

    assert (
        compare_expectation(
            expectation,
            ReturnOutcome.model_validate({"kind": "return", "value": "anything"}),
        )
        == "unresolved"
    )
