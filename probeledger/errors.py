"""ProbeLedger exception types."""


class ProbeLedgerError(Exception):
    """Base error for expected ProbeLedger failures."""


class ProjectError(ProbeLedgerError):
    """Invalid, missing, or incompatible project configuration."""


class StorageError(ProbeLedgerError):
    """Invalid or inaccessible canonical storage."""


class RecordError(ProbeLedgerError):
    """Invalid durable record or repository operation."""


class RecordNotFoundError(RecordError):
    """Requested immutable record does not exist."""


class CorruptRecordError(RecordError):
    """Persisted record is malformed, duplicated, or inconsistent."""


class UnsupportedSchemaError(RecordError):
    """Persisted record uses an unsupported future schema."""


class DuplicateRecordError(RecordError):
    """A create-only record identity already exists."""


class ExpectationConflictError(RecordError):
    """Different active expectations exist for the same case and revision."""


class ExpectationPolicyError(RecordError):
    """An expectation or review operation violates lifecycle policy."""


class RunLifecycleError(RecordError):
    """A durable run or observation transition violates lifecycle policy."""
