"""Deterministic typed outcome comparison without executable policies."""

from __future__ import annotations

import math
from typing import Literal

from probeledger.models import (
    Comparator,
    ExceptionOutcome,
    Expectation,
    Outcome,
    ReturnOutcome,
)

ComparisonStatus = Literal["match", "mismatch", "unresolved"]


def _typed_equal(left: object, right: object) -> bool:
    """Compare values without equating different Python types.

    post: type(left) is type(right) or __return__ is False
    post: not isinstance(left, list) or not isinstance(right, list) or type(left) is not type(right) or len(left) == len(right) or __return__ is False
    """
    if type(left) is not type(right):
        return False
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _typed_equal(left_item, right_item)
            for left_item, right_item in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _typed_equal(left[key], right[key]) for key in left
        )
    return left == right


def _normalize_whitespace(value: str, comparator: Comparator) -> str:
    """Apply the comparator's whitespace policy to a string.

    post: comparator.whitespace_policy != 'trim' or __return__ == value.strip()
    post: comparator.whitespace_policy != 'collapse' or __return__ == ' '.join(value.split())
    post: comparator.whitespace_policy in ('trim', 'collapse') or __return__ == value
    """
    if comparator.whitespace_policy == "trim":
        return value.strip()
    if comparator.whitespace_policy == "collapse":
        return " ".join(value.split())
    return value


def _return_matches(
    expected: ReturnOutcome,
    actual: ReturnOutcome,
    comparator: Comparator,
) -> bool:
    """Compare return outcomes using the configured comparator.

    post: comparator.kind != 'numeric_tolerance' or (type(expected.value) in (int, float) and type(actual.value) in (int, float)) or __return__ is False
    """
    if comparator.kind == "numeric_tolerance":
        expected_value = expected.value
        actual_value = actual.value
        if type(expected_value) not in (int, float) or type(actual_value) not in (
            int,
            float,
        ):
            return False
        if (type(expected_value) is float and not math.isfinite(expected_value)) or (
            type(actual_value) is float and not math.isfinite(actual_value)
        ):
            return False
        try:
            return math.isclose(
                expected_value,
                actual_value,
                rel_tol=comparator.relative_tolerance or 0.0,
                abs_tol=comparator.absolute_tolerance or 0.0,
            )
        except OverflowError:
            return False

    if (
        type(expected.value) is str
        and type(actual.value) is str
        and comparator.whitespace_policy != "exact"
    ):
        return _normalize_whitespace(
            expected.value, comparator
        ) == _normalize_whitespace(actual.value, comparator)
    return _typed_equal(expected.value, actual.value)


def _exception_matches(
    expected: ExceptionOutcome,
    actual: ExceptionOutcome,
    comparator: Comparator,
) -> bool:
    """Compare exception types and any expected message.

    post: expected.exception_type == actual.exception_type or __return__ is False
    post: expected.exception_type != actual.exception_type or expected.message is not None or __return__ is True
    post: expected.message is None or actual.message is not None or __return__ is False
    """
    if expected.exception_type != actual.exception_type:
        return False
    if expected.message is None:
        return True
    if actual.message is None:
        return False
    return _normalize_whitespace(expected.message, comparator) == _normalize_whitespace(
        actual.message, comparator
    )


def compare_expectation(
    expectation: Expectation,
    actual: Outcome,
) -> ComparisonStatus:
    """Compare a completed target outcome with an independently stored oracle.

    post: __return__ in ('match', 'mismatch', 'unresolved')
    post: (__return__ == 'unresolved') == (expectation.outcome is None)
    post: expectation.outcome is None or isinstance(expectation.outcome, ReturnOutcome) == isinstance(actual, ReturnOutcome) or __return__ == 'mismatch'
    """
    expected = expectation.outcome
    if expected is None:
        return "unresolved"
    comparator = expectation.comparator
    if isinstance(expected, ReturnOutcome) and isinstance(actual, ReturnOutcome):
        return "match" if _return_matches(expected, actual, comparator) else "mismatch"
    if isinstance(expected, ExceptionOutcome) and isinstance(actual, ExceptionOutcome):
        return (
            "match" if _exception_matches(expected, actual, comparator) else "mismatch"
        )
    return "mismatch"
