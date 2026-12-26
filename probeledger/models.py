"""Strict schema-versioned ProbeLedger domain records."""

from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, ClassVar, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from probeledger.fingerprints import (
    MAX_OUTPUT_BYTES,
    input_fingerprint,
    validate_json_value,
    validate_record_id,
)


class StrictModel(BaseModel):
    """Immutable Pydantic model that rejects undeclared fields and coercion."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Record(StrictModel):
    """Common immutable metadata carried by every durable record."""

    record_kind: ClassVar[str] = "record"

    schema_version: Literal[1]
    id: str
    created_at: str
    project_uuid: str
    actor: str = Field(min_length=1)
    provenance: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Validate the record identity for this model kind.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind=cls.record_kind)

    @field_validator("created_at")
    @classmethod
    def validate_created_at(cls, value: str) -> str:
        """Accept only ISO-8601 timestamps in UTC and preserve the input.

        raises: ValueError
        post: __return__ == value and datetime.fromisoformat(__return__.replace('Z', '+00:00')).utcoffset().total_seconds() == 0
        """
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("created_at must be an ISO-8601 UTC timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() != timezone.utc.utcoffset(
            timestamp
        ):
            raise ValueError("created_at must use UTC")
        return value

    @field_validator("project_uuid")
    @classmethod
    def validate_project_uuid(cls, value: str) -> str:
        """Accept canonical lowercase UUIDs and preserve their text.

        raises: ValueError
        post: __return__ == value and str(UUID(__return__)) == __return__
        """
        try:
            canonical = str(UUID(value))
        except ValueError as exc:
            raise ValueError("project_uuid must be a UUID") from exc
        if value != canonical:
            raise ValueError("project_uuid must use canonical lowercase UUID form")
        return value

    @field_validator("actor")
    @classmethod
    def validate_actor(cls, value: str) -> str:
        """Reject blank actors without changing accepted values.

        post: __return__ == value and bool(__return__.strip())
        """
        if not value.strip():
            raise ValueError("actor cannot be blank")
        return value

    @field_validator("provenance")
    @classmethod
    def validate_provenance(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Validate JSON compatibility and preserve the provenance mapping.

        raises: ValueError
        post: __return__ is value and isinstance(__return__, dict)
        """
        validate_json_value(value, path="$.provenance")
        return value


class ReturnOutcome(StrictModel):
    kind: Literal["return"]
    value: Any

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: Any) -> Any:
        """Validate JSON compatibility and preserve the outcome value.

        raises: ValueError
        post: __return__ is value
        """
        validate_json_value(value, path="$.outcome.value")
        return value


class ExceptionOutcome(StrictModel):
    kind: Literal["exception"]
    exception_type: str = Field(min_length=1)
    message: str | None = None

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str | None) -> str | None:
        """Validate a supplied message as JSON-compatible without changing it.

        raises: ValueError
        post: __return__ is value
        """
        if value is not None:
            validate_json_value(value, path="$.outcome.message")
        return value


Outcome = ReturnOutcome | ExceptionOutcome


class Comparator(StrictModel):
    """Declarative comparator settings, never executable expressions."""

    kind: Literal["exact", "numeric_tolerance", "exception"]
    absolute_tolerance: float | None = None
    relative_tolerance: float | None = None
    whitespace_policy: Literal["exact", "trim", "collapse"] = "exact"

    @field_validator("absolute_tolerance", "relative_tolerance")
    @classmethod
    def validate_tolerance(cls, value: float | None) -> float | None:
        """Accept absent or finite non-negative tolerances unchanged.

        raises: ValueError
        post: __return__ is value and (__return__ is None or (not isinstance(__return__, bool) and __return__ >= 0))
        """
        if value is not None:
            if isinstance(value, bool) or value < 0:
                raise ValueError("tolerances must be finite non-negative numbers")
            validate_json_value(value, path="$.comparator.tolerance")
        return value

    @model_validator(mode="after")
    def validate_comparator(self) -> Self:
        """Require tolerances exactly for numeric-tolerance comparators.

        post: __return__ is self
        post: (self.kind == 'numeric_tolerance') == (self.absolute_tolerance is not None or self.relative_tolerance is not None)
        """
        has_tolerance = (
            self.absolute_tolerance is not None or self.relative_tolerance is not None
        )
        if self.kind == "numeric_tolerance" and not has_tolerance:
            raise ValueError("numeric_tolerance requires an explicit tolerance")
        if self.kind != "numeric_tolerance" and has_tolerance:
            raise ValueError("tolerances are only valid for numeric_tolerance")
        return self


class Target(Record):
    """Stable target identity; execution settings live in revisions."""

    record_kind: ClassVar[str] = "target"

    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str
    adapter_kind: Literal["python_callable"]
    active_revision_id: str

    @field_validator("active_revision_id")
    @classmethod
    def validate_active_revision_id(cls, value: str) -> str:
        """Validate and preserve the active target-revision ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target-revision")


class TargetRevision(Record):
    """Immutable execution-policy revision for one target."""

    record_kind: ClassVar[str] = "target-revision"

    target_id: str
    revision: int = Field(gt=0)
    callable: str = Field(min_length=3)
    python_executable: str = Field(min_length=1)
    working_directory: str = "."
    timeout_seconds: float = Field(gt=0)
    policy_refs: list[str] = Field(default_factory=list)
    comparison_default: Comparator

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        """Validate and preserve the target ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target")

    @field_validator("callable")
    @classmethod
    def validate_callable(cls, value: str) -> str:
        """Accept module and qualified-name components made of identifiers.

        post: __return__ == value
        post: len(__return__.split(':')) == 2 and all(part.isidentifier() for component in __return__.split(':') for part in component.split('.'))
        """
        module, separator, qualified_name = value.partition(":")
        if not separator or not module or not qualified_name:
            raise ValueError("callable must use module:qualified_name syntax")
        if any(not part.isidentifier() for part in module.split(".")):
            raise ValueError("callable module must contain Python identifiers")
        if any(not part.isidentifier() for part in qualified_name.split(".")):
            raise ValueError("callable name must contain Python identifiers")
        return value

    @field_validator("working_directory")
    @classmethod
    def validate_working_directory(cls, value: str) -> str:
        """Accept project-relative paths without parent traversal.

        post: __return__ == value
        post: not PurePosixPath(__return__).is_absolute() and '..' not in PurePosixPath(__return__).parts and '\\\\' not in __return__
        """
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or "\\" in value:
            raise ValueError("working_directory must stay relative to the project")
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def validate_timeout(cls, value: float) -> float:
        """Require a finite, positive timeout without changing its value.

        post: __return__ == value and not isinstance(__return__, bool) and __return__ > 0
        """
        validate_json_value(value, path="$.timeout_seconds")
        if isinstance(value, bool) or value <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        return value


class Category(Record):
    """Manually declared exploratory category and its current status."""

    record_kind: ClassVar[str] = "category"

    target_id: str
    parent_category_id: str | None = None
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    title: str = Field(min_length=1)
    description: str
    representative_boundaries: list[Any] = Field(default_factory=list)
    priority: int = Field(ge=0)
    rationale: str
    status: Literal["unexplored", "explored", "deferred", "not-applicable"]
    review_reason: str | None = None

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        """Validate and preserve the target ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target")

    @field_validator("parent_category_id")
    @classmethod
    def validate_parent_category_id(cls, value: str | None) -> str | None:
        """Preserve an absent parent ID or validate the supplied category ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="category")

    @field_validator("representative_boundaries")
    @classmethod
    def validate_boundaries(cls, value: list[Any]) -> list[Any]:
        """Validate JSON compatibility and preserve the boundary list.

        raises: ValueError
        post: __return__ is value
        """
        validate_json_value(value, path="$.representative_boundaries")
        return value

    @model_validator(mode="after")
    def validate_status_reason(self) -> Self:
        """Require a reason for deferred or not-applicable categories.

        post: __return__ is self
        post: self.status not in ('deferred', 'not-applicable') or bool(self.review_reason)
        """
        if self.status in {"deferred", "not-applicable"} and not self.review_reason:
            raise ValueError("deferred and not-applicable categories require a reason")
        return self


class CategoryEvent(Record):
    """Append-only status transition for a manually declared category."""

    record_kind: ClassVar[str] = "category-event"

    category_id: str
    status: Literal["unexplored", "explored", "deferred", "not-applicable"]
    reason: str | None = Field(default=None, min_length=1)

    @field_validator("category_id")
    @classmethod
    def validate_category_id(cls, value: str) -> str:
        """Validate and preserve the category ID.

        raises: ValueError
        post: __return__ == value
        """
        return validate_record_id(value, kind="category")

    @model_validator(mode="after")
    def validate_status_reason(self) -> Self:
        """Require a reason for deferred or not-applicable status events.

        raises: ValueError
        post: __return__ is self and (self.status not in ('deferred', 'not-applicable') or self.reason is not None)
        """
        if self.status in {"deferred", "not-applicable"} and self.reason is None:
            raise ValueError("deferred and not-applicable statuses require a reason")
        return self


class Invocation(StrictModel):
    """Typed JSON-compatible positional and keyword callable arguments."""

    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("args", "kwargs")
    @classmethod
    def validate_invocation_values(cls, value: Any) -> Any:
        """Validate JSON-compatible arguments and preserve the supplied value.

        raises: ValueError
        post: __return__ is value
        """
        validate_json_value(value, path="$.invocation")
        return value


class Case(Record):
    """Immutable input identity with explanatory tags and parent links."""

    record_kind: ClassVar[str] = "case"

    target_id: str
    invocation: Invocation
    input_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    category_ids: list[str] = Field(default_factory=list)
    rationale: str
    source: Literal["human", "harness", "import"]
    parent_case_id: str | None = None
    transformation: str | None = None
    session_id: str | None = None

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        """Validate and preserve the target ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target")

    @field_validator("category_ids")
    @classmethod
    def validate_categories(cls, value: list[str]) -> list[str]:
        """Require unique valid category IDs while preserving their order.

        raises: ValueError
        post: __return__ is value and len(set(__return__)) == len(__return__)
        """

        for category_id in value:
            validate_record_id(category_id, kind="category")
        if len(set(value)) != len(value):
            raise ValueError("case category IDs must be unique")
        return value

    @field_validator("parent_case_id")
    @classmethod
    def validate_parent_case_id(cls, value: str | None) -> str | None:
        """Preserve an absent parent ID or validate the supplied case ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="case")

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: str | None) -> str | None:
        """Preserve an absent session ID or validate the supplied ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="session")

    @model_validator(mode="after")
    def validate_fingerprint(self) -> Self:
        """Require the fingerprint to match the typed target invocation.

        raises: ValueError
        post: __return__ is self and self.input_fingerprint == input_fingerprint(self.target_id, self.invocation.args, self.invocation.kwargs)
        """
        expected = input_fingerprint(
            self.target_id,
            self.invocation.args,
            self.invocation.kwargs,
        )
        if self.input_fingerprint != expected:
            raise ValueError("input_fingerprint does not match the typed invocation")
        return self


class Expectation(Record):
    """Immutable proposed oracle tied to one input and target revision."""

    record_kind: ClassVar[str] = "expectation"

    case_id: str
    target_revision_id: str
    outcome: Outcome | None
    comparator: Comparator
    policy_refs: list[str] = Field(default_factory=list)
    rationale: str
    oracle_kind: Literal["llm_hypothesis", "documented", "reference", "human"]
    author: str = Field(min_length=1)
    supersedes: str | None = None
    unresolved_reason: str | None = None

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        """Validate and preserve the case ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="case")

    @field_validator("target_revision_id")
    @classmethod
    def validate_target_revision_id(cls, value: str) -> str:
        """Validate and preserve the target-revision ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target-revision")

    @field_validator("supersedes")
    @classmethod
    def validate_supersedes(cls, value: str | None) -> str | None:
        """Preserve an absent superseded ID or validate the supplied ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="expectation")

    @model_validator(mode="after")
    def validate_resolved_state(self) -> Self:
        """Validate resolution state and compatibility with the comparator.

        post: __return__ is self
        post: (self.outcome is None and bool(self.unresolved_reason)) or (self.outcome is not None and self.unresolved_reason is None)
        post: not isinstance(self.outcome, ExceptionOutcome) or self.comparator.kind == 'exception'
        post: not isinstance(self.outcome, ReturnOutcome) or self.comparator.kind != 'exception'
        """
        if self.outcome is None and not self.unresolved_reason:
            raise ValueError("unresolved expectations require unresolved_reason")
        if self.outcome is not None and self.unresolved_reason is not None:
            raise ValueError("resolved expectations cannot have unresolved_reason")
        if (
            isinstance(self.outcome, ExceptionOutcome)
            and self.comparator.kind != "exception"
        ):
            raise ValueError("exception expectations require the exception comparator")
        if (
            isinstance(self.outcome, ReturnOutcome)
            and self.comparator.kind == "exception"
        ):
            raise ValueError("return expectations cannot use the exception comparator")
        return self


class Review(Record):
    """Immutable review event for an expectation or suspected finding."""

    record_kind: ClassVar[str] = "review"

    subject_kind: Literal["expectation", "finding"]
    subject_id: str
    decision: Literal["approve", "reject", "confirm", "duplicate", "resolve", "reopen"]
    reason: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)
    prior_revision_id: str | None = None

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        """Reject blank reasons and preserve valid reason text.

        raises: ValueError
        post: __return__ == value and bool(__return__.strip())
        """
        if not value.strip():
            raise ValueError("review reason cannot be blank")
        return value

    @model_validator(mode="after")
    def validate_review_subject(self) -> Self:
        """Validate the review decision for its subject kind.

        post: __return__ is self
        post: self.subject_kind != 'expectation' or self.decision in ('approve', 'reject')
        post: self.subject_kind != 'finding' or self.decision in ('confirm', 'reject', 'duplicate', 'resolve', 'reopen')
        """
        if self.subject_kind == "expectation":
            validate_record_id(self.subject_id, kind="expectation")
            if self.decision not in {"approve", "reject"}:
                raise ValueError("expectation reviews allow approve or reject")
        else:
            validate_record_id(self.subject_id, kind="finding")
            if self.decision not in {
                "confirm",
                "reject",
                "duplicate",
                "resolve",
                "reopen",
            }:
                raise ValueError("finding review decision is invalid")
        if self.prior_revision_id is not None:
            validate_record_id(self.prior_revision_id)
        return self


class Session(Record):
    """Immutable bounded exploration session intent."""

    record_kind: ClassVar[str] = "session"

    target_ids: list[str] = Field(min_length=1)
    purpose: str = Field(min_length=1)
    limits: dict[str, int]
    starting_revision_id: str
    status: Literal["open"] = "open"

    @field_validator("target_ids")
    @classmethod
    def validate_target_ids(cls, value: list[str]) -> list[str]:
        """Require unique target IDs without changing their order.

        post: __return__ is value and len(set(__return__)) == len(__return__)
        """
        for target_id in value:
            validate_record_id(target_id, kind="target")
        if len(set(value)) != len(value):
            raise ValueError("session target IDs must be unique")
        return value

    @field_validator("limits")
    @classmethod
    def validate_limits(cls, value: dict[str, int]) -> dict[str, int]:
        """Require non-negative session limits.

        post: __return__ is value and all(limit >= 0 for limit in __return__.values())
        """
        if any(limit < 0 for limit in value.values()):
            raise ValueError("session limits must be non-negative")
        return value

    @field_validator("starting_revision_id")
    @classmethod
    def validate_starting_revision_id(cls, value: str) -> str:
        """Validate and preserve the starting target-revision ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target-revision")


class SessionEvent(Record):
    """Immutable decision or finish event attached to an exploration session."""

    record_kind: ClassVar[str] = "session-event"

    session_id: str
    kind: Literal["decision", "finished"]
    details: dict[str, Any] = Field(default_factory=dict)
    stop_reason: str | None = Field(default=None, min_length=1)

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: str) -> str:
        """Validate and preserve the session ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="session")

    @field_validator("details")
    @classmethod
    def validate_details(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Validate JSON compatibility and preserve the event details.

        raises: ValueError
        post: __return__ is value
        """
        validate_json_value(value, path="$.details")
        return value

    @model_validator(mode="after")
    def validate_event_kind(self) -> Self:
        """Require a stop reason exactly for finished session events.

        post: __return__ is self
        post: (self.kind != 'finished' or self.stop_reason is not None) and (self.kind != 'decision' or self.stop_reason is None)
        """
        if self.kind == "finished" and self.stop_reason is None:
            raise ValueError("finished session events require a stop reason")
        if self.kind == "decision" and self.stop_reason is not None:
            raise ValueError("decision session events cannot set a stop reason")
        return self


class CaseExpectation(StrictModel):
    case_id: str
    expectation_id: str

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        """Validate and preserve the case ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="case")

    @field_validator("expectation_id")
    @classmethod
    def validate_expectation_id(cls, value: str) -> str:
        """Validate and preserve the expectation ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="expectation")


class Run(Record):
    """Immutable execution intent created before the worker starts."""

    record_kind: ClassVar[str] = "run"

    target_id: str
    target_revision_id: str
    case_expectations: list[CaseExpectation] = Field(min_length=1)
    python_version: str
    package_versions: dict[str, str] = Field(default_factory=dict)
    git_commit: str | None = None
    git_dirty: bool | None = None
    dirty_fingerprint: str | None = None
    runner_settings: dict[str, Any] = Field(default_factory=dict)
    status: Literal["started"] = "started"
    linked_run_id: str | None = None

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        """Validate and preserve the target ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target")

    @field_validator("target_revision_id")
    @classmethod
    def validate_target_revision_id(cls, value: str) -> str:
        """Validate and preserve the target-revision ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target-revision")

    @field_validator("runner_settings")
    @classmethod
    def validate_runner_settings(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Validate JSON compatibility and preserve runner settings.

        raises: ValueError
        post: __return__ is value
        """
        validate_json_value(value, path="$.runner_settings")
        return value

    @field_validator("linked_run_id")
    @classmethod
    def validate_linked_run_id(cls, value: str | None) -> str | None:
        """Preserve an absent linked ID or validate the supplied run ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="run")

    @model_validator(mode="after")
    def validate_dirty_fingerprint(self) -> Self:
        """Require a dirty fingerprint only when Git state is known dirty.

        raises: ValueError
        post: __return__ is self and (self.git_dirty is True or self.dirty_fingerprint is None)
        """
        if self.git_dirty is not True and self.dirty_fingerprint is not None:
            raise ValueError("a dirty fingerprint requires known dirty Git state")
        return self


class RunEvent(Record):
    """Immutable completion or interruption event for a run intent."""

    record_kind: ClassVar[str] = "run-event"

    run_id: str
    status: Literal["completed", "interrupted", "failed"]
    reason: str | None = None

    @field_validator("run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        """Validate and preserve the run ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="run")


class Observation(Record):
    """Immutable actual outcome and comparison evidence for one run case."""

    record_kind: ClassVar[str] = "observation"

    run_id: str
    case_id: str
    expectation_id: str
    actual: Outcome | None
    comparison_outcome: Literal[
        "match",
        "mismatch",
        "unresolved",
        "timeout",
        "execution_error",
        "interrupted",
    ]
    duration_seconds: float = Field(ge=0)
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    error_classification: str | None = None

    @field_validator("run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        """Validate and preserve the run ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="run")

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        """Validate and preserve the case ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="case")

    @field_validator("expectation_id")
    @classmethod
    def validate_expectation_id(cls, value: str) -> str:
        """Validate and preserve the expectation ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="expectation")

    @field_validator("duration_seconds")
    @classmethod
    def validate_duration(cls, value: float) -> float:
        """Require a finite, non-negative duration without changing its value.

        post: __return__ == value and not isinstance(__return__, bool) and __return__ >= 0
        """
        validate_json_value(value, path="$.duration_seconds")
        if isinstance(value, bool) or value < 0:
            raise ValueError("duration_seconds must be finite and non-negative")
        return value

    @field_validator("stdout", "stderr")
    @classmethod
    def validate_output_size(cls, value: str) -> str:
        """Reject captured output that exceeds the UTF-8 byte limit.

        post: __return__ == value and len(__return__.encode('utf-8')) <= MAX_OUTPUT_BYTES
        """
        if len(value.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise ValueError(f"captured output exceeds {MAX_OUTPUT_BYTES} bytes")
        return value


class Finding(Record):
    """Suspected discrepancy linked to immutable observations."""

    record_kind: ClassVar[str] = "finding"

    observation_ids: list[str] = Field(min_length=1)
    title: str = Field(min_length=1)
    suspected_root_cause: str
    minimized_case_id: str | None = None
    severity: str | None = None
    task_refs: list[str] = Field(default_factory=list)
    contract_refs: list[str] = Field(default_factory=list)

    @field_validator("observation_ids")
    @classmethod
    def validate_observation_ids(cls, value: list[str]) -> list[str]:
        """Require unique valid observation IDs while preserving their order.

        raises: ValueError
        post: __return__ is value and len(set(__return__)) == len(__return__)
        """

        for observation_id in value:
            validate_record_id(observation_id, kind="observation")
        if len(set(value)) != len(value):
            raise ValueError("finding observation IDs must be unique")
        return value

    @field_validator("minimized_case_id")
    @classmethod
    def validate_minimized_case_id(cls, value: str | None) -> str | None:
        """Preserve an absent minimized-case ID or validate the supplied ID.

        raises: ValueError
        post: __return__ is value
        """
        if value is None:
            return None

        return validate_record_id(value, kind="case")


class TargetActivation(Record):
    """Immutable event selecting a target execution revision."""

    record_kind: ClassVar[str] = "target-activation"

    target_id: str
    target_revision_id: str
    reason: str = Field(min_length=1)

    @field_validator("target_id")
    @classmethod
    def validate_target_id(cls, value: str) -> str:
        """Validate and preserve the target ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target")

    @field_validator("target_revision_id")
    @classmethod
    def validate_target_revision_id(cls, value: str) -> str:
        """Validate and preserve the target-revision ID.

        raises: ValueError
        post: __return__ == value
        """

        return validate_record_id(value, kind="target-revision")


RECORD_MODELS = (
    Target,
    TargetRevision,
    Category,
    CategoryEvent,
    Case,
    Expectation,
    Review,
    Session,
    SessionEvent,
    Run,
    RunEvent,
    Observation,
    Finding,
    TargetActivation,
)


def json_schemas() -> dict[str, dict[str, Any]]:
    """Return schemas keyed by every durable record model name.

    post: set(__return__) == {model.__name__ for model in RECORD_MODELS}
    """
    return {
        model.__name__: model.model_json_schema(mode="validation")
        for model in RECORD_MODELS
    }
