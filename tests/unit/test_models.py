from uuid import uuid4

import pytest
from pydantic import ValidationError

from probeledger.fingerprints import (
    global_reference,
    input_fingerprint,
    new_record_id,
    validate_json_value,
)
from probeledger.models import (
    Case,
    Comparator,
    ExceptionOutcome,
    Expectation,
    Target,
    TargetRevision,
    json_schemas,
)


def test_ledgercore_ids_are_uuid7_and_refs_use_probeledger_namespace() -> None:
    record_id = new_record_id("target")

    assert record_id.startswith("target-")
    assert global_reference(record_id) == f"pl:{record_id}"


def test_fingerprint_preserves_json_types_order_and_unicode() -> None:
    target_id = new_record_id("target")
    kwargs_a = {"first": 1, "second": " value "}
    kwargs_b = {"second": " value ", "first": 1}
    base = input_fingerprint(target_id, [1], kwargs_a)

    assert input_fingerprint(target_id, [1], kwargs_b) == base
    assert input_fingerprint(target_id, ["1"], kwargs_a) != base
    assert input_fingerprint(target_id, [True], kwargs_a) != base
    assert input_fingerprint(target_id, [1.0], kwargs_a) != base
    assert input_fingerprint(target_id, [None], kwargs_a) != base
    assert input_fingerprint(target_id, ["é"], kwargs_a) != input_fingerprint(
        target_id, ["e\u0301"], kwargs_a
    )
    assert input_fingerprint(target_id, ["value"], kwargs_a) != input_fingerprint(
        target_id, [" value "], kwargs_a
    )


def test_json_value_validation_rejects_nonfinite_and_non_json_values() -> None:
    with pytest.raises(ValueError, match="Non-finite"):
        validate_json_value({"number": float("inf")})
    with pytest.raises(ValueError, match="Unsupported JSON value"):
        validate_json_value((1, 2))
    with pytest.raises(ValueError, match="nesting"):
        validate_json_value([[[0]]], depth=64)


def test_case_model_requires_exact_fingerprint_and_strict_schema() -> None:
    target_id = new_record_id("target")
    case_id = new_record_id("case")
    value = {
        "schema_version": 1,
        "id": case_id,
        "created_at": "2026-01-01T00:00:00Z",
        "project_uuid": str(uuid4()),
        "actor": "tester",
        "target_id": target_id,
        "invocation": {"args": ["1"], "kwargs": {}},
        "input_fingerprint": input_fingerprint(target_id, ["1"], {}),
        "category_ids": [],
        "rationale": "Keep the string type.",
        "source": "human",
    }

    record = Case.model_validate(value)
    assert record.invocation.args == ["1"]
    with pytest.raises(ValidationError):
        Case.model_validate({**value, "input_fingerprint": "0" * 64})
    with pytest.raises(ValidationError):
        Case.model_validate({**value, "unknown_field": True})
    with pytest.raises(ValidationError):
        Case.model_validate({**value, "schema_version": 2})
    with pytest.raises(ValidationError):
        Case.model_validate({**value, "created_at": "2026-01-01T00:00:00"})


def test_expectation_requires_reason_for_unresolved_policy() -> None:
    case_id = new_record_id("case")
    revision_id = new_record_id("target-revision")
    common = {
        "schema_version": 1,
        "id": new_record_id("expectation"),
        "created_at": "2026-01-01T00:00:00Z",
        "project_uuid": str(uuid4()),
        "actor": "tester",
        "case_id": case_id,
        "target_revision_id": revision_id,
        "outcome": None,
        "comparator": {"kind": "exact"},
        "rationale": "Policy is not specified.",
        "oracle_kind": "documented",
        "author": "tester",
    }

    with pytest.raises(ValidationError, match="unresolved_reason"):
        Expectation.model_validate(common)

    resolved = Expectation.model_validate(
        {
            **common,
            "outcome": {"kind": "exception", "exception_type": "builtins.ValueError"},
            "comparator": {"kind": "exception"},
        }
    )
    assert isinstance(resolved.outcome, ExceptionOutcome)


def test_comparator_requires_explicit_finite_tolerance() -> None:
    with pytest.raises(ValidationError):
        Comparator.model_validate({"kind": "numeric_tolerance"})
    with pytest.raises(ValidationError):
        Comparator.model_validate(
            {"kind": "numeric_tolerance", "absolute_tolerance": float("nan")}
        )
    assert (
        Comparator.model_validate(
            {"kind": "numeric_tolerance", "absolute_tolerance": 0.1}
        ).kind
        == "numeric_tolerance"
    )


def test_target_revision_validates_python_callable_and_relative_cwd() -> None:
    target_id = new_record_id("target")
    revision = TargetRevision.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-revision"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": str(uuid4()),
            "actor": "tester",
            "target_id": target_id,
            "revision": 1,
            "callable": "sample:convert",
            "python_executable": "python",
            "timeout_seconds": 10,
            "comparison_default": {"kind": "exact"},
        }
    )
    assert revision.callable == "sample:convert"
    with pytest.raises(ValidationError):
        TargetRevision.model_validate(
            {
                **revision.model_dump(),
                "id": new_record_id("target-revision"),
                "working_directory": "../outside",
            }
        )


def test_target_requires_revision_id_and_schemas_are_exportable() -> None:
    target = Target.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": str(uuid4()),
            "actor": "tester",
            "slug": "sample-target",
            "description": "A test target.",
            "adapter_kind": "python_callable",
            "active_revision_id": new_record_id("target-revision"),
        }
    )
    schemas = json_schemas()

    assert target.slug == "sample-target"
    assert "Case" in schemas
    assert "Expectation" in schemas
    assert (
        schemas["Case"]["properties"]["input_fingerprint"]["pattern"]
        == "^[0-9a-f]{64}$"
    )


def test_record_models_are_frozen() -> None:
    target_id = new_record_id("target")
    target = Target.model_validate(
        {
            "schema_version": 1,
            "id": target_id,
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": str(uuid4()),
            "actor": "tester",
            "slug": "sample-target",
            "description": "A test target.",
            "adapter_kind": "python_callable",
            "active_revision_id": new_record_id("target-revision"),
        }
    )
    with pytest.raises(ValidationError):
        target.slug = "changed"
