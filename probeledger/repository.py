"""Immutable JSON record repositories on the canonical ProbeLedger data mount."""

import json
from pathlib import Path
from typing import Any, Generic, TypeVar

from filelock import FileLock
from ledgercore.atomic import atomic_create_text
from ledgercore.errors import AtomicWriteError, StorageBindingError
from ledgercore.jsonio import dumps_json
from ledgercore.paths import ensure_inside_base
from ledgercore.storage_binding import read_storage_binding
from pydantic import ValidationError

from probeledger.errors import (
    CorruptRecordError,
    DuplicateRecordError,
    ExpectationConflictError,
    ExpectationPolicyError,
    RecordNotFoundError,
    RunLifecycleError,
    UnsupportedSchemaError,
)
from probeledger.fingerprints import (
    MAX_RECORD_BYTES,
    input_fingerprint,
    validate_json_value,
    validate_record_id,
)
from probeledger.models import (
    Case,
    CaseExpectation,
    Category,
    CategoryEvent,
    Expectation,
    Finding,
    Observation,
    Record,
    Review,
    Run,
    RunEvent,
    Session,
    SessionEvent,
    Target,
    TargetActivation,
    TargetRevision,
)

RecordType = TypeVar("RecordType", bound=Record)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number {value}")


def _read_bounded(path: Path) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise CorruptRecordError(
            f"record exceeds the {MAX_RECORD_BYTES}-byte size limit: {path}"
        )
    return raw


def serialize_record(record: Record) -> str:
    """Serialize a JSON-safe record within the repository size limit.

    raises: CorruptRecordError
    post: len(__return__.encode('utf-8')) <= MAX_RECORD_BYTES
    post: json.loads(__return__) == record.model_dump(mode='json')
    """
    payload = record.model_dump(mode="json")
    validate_json_value(payload, path="$record")
    text = dumps_json(payload, compact=True, ensure_ascii=False, sort_keys=True)
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CorruptRecordError("record contains invalid Unicode") from exc
    if len(encoded) > MAX_RECORD_BYTES:
        raise CorruptRecordError(
            f"record exceeds the {MAX_RECORD_BYTES}-byte size limit"
        )
    return text


class RecordStore(Generic[RecordType]):
    """Create-only, schema-checked records inside one bound data mount."""

    def __init__(
        self,
        root: Path,
        collection: str,
        model_type: type[RecordType],
        project_uuid: str,
    ) -> None:
        if root.is_symlink() or not root.is_dir():
            raise CorruptRecordError(f"record mount is missing or unsafe: {root}")
        self.root = root.resolve(strict=False)
        self.collection = collection
        self.model_type = model_type
        self.project_uuid = project_uuid
        marker = self.root / ".ledger-project.toml"
        if marker.is_symlink() or not marker.is_file():
            raise CorruptRecordError(
                f"record mount binding is missing or unsafe: {marker}"
            )
        try:
            binding = read_storage_binding(marker)
        except StorageBindingError as exc:
            raise CorruptRecordError(f"invalid record mount binding: {exc}") from exc
        if (
            binding.tool != "probeledger"
            or binding.mount != "data"
            or binding.project_uuid != project_uuid
            or binding.storage != "external"
        ):
            raise CorruptRecordError(
                f"record mount identity does not match {project_uuid}"
            )
        self._collection_path = self.root / collection
        self._lock_path = self.root / ".locks" / "records.lock"

    def _record_path(self, record_id: str) -> Path:

        try:
            validate_record_id(record_id, kind=self.model_type.record_kind)
        except ValueError as exc:
            raise RecordNotFoundError(str(exc)) from exc
        return ensure_inside_base(
            self.root,
            self._collection_path / f"{record_id}.json",
            field_name="record path",
        )

    def _validate_record(self, record: RecordType) -> None:
        if not isinstance(record, self.model_type):
            raise TypeError(
                f"expected {self.model_type.__name__}, got {type(record).__name__}"
            )
        if record.project_uuid != self.project_uuid:
            raise CorruptRecordError("record project identity does not match its store")

    def _record_lock(self) -> FileLock:
        lock_directory = self._lock_path.parent
        if lock_directory.is_symlink():
            raise CorruptRecordError(
                f"record lock directory must not be a symlink: {lock_directory}"
            )
        try:
            lock_directory.mkdir(exist_ok=True)
        except OSError as exc:
            raise CorruptRecordError(
                f"unable to create record lock directory: {exc}"
            ) from exc
        lock_path = ensure_inside_base(
            self.root,
            self._lock_path,
            field_name="record lock path",
        )
        if lock_path.is_symlink():
            raise CorruptRecordError(f"record lock must not be a symlink: {lock_path}")
        return FileLock(str(lock_path))

    def _write_locked(self, record: RecordType, text: str) -> RecordType:
        path = self._record_path(record.id)
        if self._collection_path.is_symlink():
            raise CorruptRecordError(f"record collection must not be a symlink: {path}")
        try:
            atomic_create_text(path, text)
        except AtomicWriteError as exc:
            raise DuplicateRecordError(f"record already exists: {record.id}") from exc
        return record

    def save(self, record: RecordType) -> RecordType:
        """Atomically create and return a record belonging to this store.

        raises: TypeError
        raises: CorruptRecordError
        raises: DuplicateRecordError
        post: __return__ is record
        """
        self._validate_record(record)
        text = serialize_record(record)
        with self._record_lock():
            return self._write_locked(record, text)

    def get(self, record_id: str) -> RecordType:
        """Load the requested record without modifying the store.

        raises: RecordNotFoundError
        raises: CorruptRecordError
        raises: UnsupportedSchemaError
        post: isinstance(__return__, self.model_type) and __return__.id == record_id
        """
        path = self._record_path(record_id)
        if path.is_symlink():
            raise CorruptRecordError(f"record must not be a symlink: {path}")
        try:
            raw = _read_bounded(path)
        except FileNotFoundError as exc:
            raise RecordNotFoundError(f"record does not exist: {record_id}") from exc
        except OSError as exc:
            raise CorruptRecordError(f"unable to read record {path}: {exc}") from exc
        return self._decode(raw, path)

    def list(self) -> list[RecordType]:
        """Load all records in deterministic ID order without writing.

        raises: CorruptRecordError
        raises: UnsupportedSchemaError
        post: [record.id for record in __return__] == sorted(record.id for record in __return__)
        post: all(isinstance(record, self.model_type) for record in __return__)
        """
        if not self._collection_path.exists():
            return []
        if self._collection_path.is_symlink() or not self._collection_path.is_dir():
            raise CorruptRecordError(
                f"record collection is not a real directory: {self._collection_path}"
            )
        records: list[RecordType] = []
        for path in sorted(
            self._collection_path.glob("*.json"), key=lambda item: item.name
        ):
            if path.is_symlink():
                raise CorruptRecordError(f"record must not be a symlink: {path}")
            try:
                raw = _read_bounded(path)
            except OSError as exc:
                raise CorruptRecordError(
                    f"unable to read record {path}: {exc}"
                ) from exc
            records.append(self._decode(raw, path))
        return records

    def _decode(self, raw: bytes, path: Path) -> RecordType:
        if len(raw) > MAX_RECORD_BYTES:
            raise CorruptRecordError(
                f"record exceeds the {MAX_RECORD_BYTES}-byte size limit: {path}"
            )
        try:
            payload = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            RecursionError,
        ) as exc:
            raise CorruptRecordError(f"invalid JSON record {path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise CorruptRecordError(f"record root must be a JSON object: {path}")
        schema_version = payload.get("schema_version")
        if type(schema_version) is not int or schema_version != 1:
            raise UnsupportedSchemaError(
                f"unsupported {self.model_type.__name__} schema "
                f"{schema_version!r} in {path}"
            )
        try:
            record = self.model_type.model_validate(payload)
        except ValidationError as exc:
            raise CorruptRecordError(
                f"invalid {self.model_type.__name__} record {path}: {exc}"
            ) from exc
        if record.id != path.stem:
            raise CorruptRecordError(f"record ID does not match filename: {path}")
        self._validate_record(record)
        return record


class TargetStore(RecordStore[Target]):
    """Immutable targets, revisions, and activation events."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "targets", Target, project_uuid)
        self.revisions: RecordStore[TargetRevision] = RecordStore(
            root, "target-revisions", TargetRevision, project_uuid
        )
        self.activations: RecordStore[TargetActivation] = RecordStore(
            root, "target-activations", TargetActivation, project_uuid
        )

    def create(self, target: Target, revision: TargetRevision) -> Target:
        """Create a target with its matching initial revision.

        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is target
        """
        self._validate_record(target)
        self.revisions._validate_record(revision)
        if target.active_revision_id != revision.id or revision.target_id != target.id:
            raise ExpectationPolicyError(
                "initial target revision must match the target's active revision"
            )
        if revision.revision != 1:
            raise ExpectationPolicyError(
                "the initial target revision must be revision 1"
            )
        target_text = serialize_record(target)
        revision_text = serialize_record(revision)

        with self._record_lock():
            for store, record in ((self, target), (self.revisions, revision)):
                path = store._record_path(record.id)
                if path.exists() or path.is_symlink():
                    raise DuplicateRecordError(f"record already exists: {record.id}")
            self.revisions._write_locked(revision, revision_text)
            return self._write_locked(target, target_text)

    def add_revision(self, revision: TargetRevision) -> TargetRevision:
        """Append the next sequential revision for an existing target.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is revision
        """
        self.revisions._validate_record(revision)
        text = serialize_record(revision)
        with self._record_lock():
            target = self.get(revision.target_id)
            revisions = [
                item
                for item in self.revisions.list()
                if item.target_id == revision.target_id
            ]
            if not any(item.id == target.active_revision_id for item in revisions):
                raise CorruptRecordError(
                    f"active revision is missing for target {target.id}"
                )
            next_revision = max(item.revision for item in revisions) + 1
            if revision.revision != next_revision:
                raise ExpectationPolicyError(
                    f"target revision must be {next_revision}, got {revision.revision}"
                )
            return self.revisions._write_locked(revision, text)

    def activate_revision(self, activation: TargetActivation) -> TargetActivation:
        """Append an activation for a revision owned by the target.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is activation
        """
        self.activations._validate_record(activation)
        text = serialize_record(activation)
        with self._record_lock():
            self.get(activation.target_id)
            revision = self.revisions.get(activation.target_revision_id)
            if revision.target_id != activation.target_id:
                raise ExpectationPolicyError(
                    "target activation revision belongs to another target"
                )
            return self.activations._write_locked(activation, text)

    def revision_history(self, target_id: str) -> list[TargetRevision]:
        """Return the target's revisions in revision-number order.

        post: all(r.target_id == target_id for r in __return__)
        post: [r.revision for r in __return__] == sorted(r.revision for r in __return__)
        """
        self.get(target_id)
        return sorted(
            (
                revision
                for revision in self.revisions.list()
                if revision.target_id == target_id
            ),
            key=lambda revision: revision.revision,
        )

    def active_revision(self, target_id: str) -> TargetRevision:
        """Return the active revision for the requested target.

        post: __return__.target_id == target_id
        """
        target = self.get(target_id)
        activations = [
            event for event in self.activations.list() if event.target_id == target_id
        ]
        revision_id = (
            max(activations, key=lambda event: event.id).target_revision_id
            if activations
            else target.active_revision_id
        )
        revision = self.revisions.get(revision_id)
        if revision.target_id != target_id:
            raise CorruptRecordError(
                f"active revision {revision.id} belongs to another target"
            )
        return revision


class CategoryStore(RecordStore[Category]):
    """Immutable category definitions with append-only status transitions."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "categories", Category, project_uuid)
        self.targets: RecordStore[Target] = RecordStore(
            root, "targets", Target, project_uuid
        )
        self.events: RecordStore[CategoryEvent] = RecordStore(
            root, "category-events", CategoryEvent, project_uuid
        )

    def create(self, category: Category) -> Category:
        """Create a category whose target and optional parent are valid.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is category
        """
        self._validate_record(category)
        text = serialize_record(category)
        with self._record_lock():
            self.targets.get(category.target_id)
            if category.parent_category_id is not None:
                parent = self.get(category.parent_category_id)
                if parent.target_id != category.target_id:
                    raise ExpectationPolicyError(
                        "parent category belongs to another target"
                    )
            if (
                category.status in {"deferred", "not-applicable"}
                and not category.review_reason
            ):
                raise ExpectationPolicyError(
                    "deferred and not-applicable categories require a reason"
                )
            if any(
                item.target_id == category.target_id and item.slug == category.slug
                for item in self.list()
            ):
                raise DuplicateRecordError(
                    f"category slug already exists for target: {category.slug}"
                )
            return self._write_locked(category, text)

    def current_status(self, category_id: str) -> str:
        """Return the category's latest recorded status.

        post: __return__ in ('unexplored', 'explored', 'deferred', 'not-applicable')
        """
        category = self.get(category_id)
        events = [
            event for event in self.events.list() if event.category_id == category.id
        ]
        if not events:
            return category.status
        return max(events, key=lambda event: event.id).status

    def append_event(self, event: CategoryEvent) -> CategoryEvent:
        """Append a category status transition that changes current status.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is event and self.current_status(event.category_id) == event.status
        """
        self.events._validate_record(event)
        text = serialize_record(event)
        with self._record_lock():
            category = self.get(event.category_id)
            if event.status == self.current_status(category.id):
                raise ExpectationPolicyError(
                    "category status event must change the current status"
                )
            return self.events._write_locked(event, text)

    def for_target(
        self, target_id: str, *, status: str | None = None
    ) -> list[Category]:
        """Return target categories ordered by ID, optionally filtered by status.

        post: all(category.target_id == target_id for category in __return__)
        post: [category.id for category in __return__] == sorted(category.id for category in __return__)
        """
        self.targets.get(target_id)
        categories = [
            category for category in self.list() if category.target_id == target_id
        ]
        if status is not None:
            categories = [
                category
                for category in categories
                if self.current_status(category.id) == status
            ]
        return sorted(categories, key=lambda category: category.id)


class SessionStore(RecordStore[Session]):
    """Immutable exploration session intents and append-only decisions."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "sessions", Session, project_uuid)
        self.targets = TargetStore(root, project_uuid)
        self.events: RecordStore[SessionEvent] = RecordStore(
            root, "session-events", SessionEvent, project_uuid
        )

    def start(self, session: Session) -> Session:
        """Start a session from an active revision within its target scope.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is session and self.status(session.id) == 'open'
        """
        self._validate_record(session)
        text = serialize_record(session)
        with self._record_lock():
            for target_id in session.target_ids:
                self.targets.get(target_id)
            revision = self.targets.revisions.get(session.starting_revision_id)
            if revision.target_id not in session.target_ids:
                raise ExpectationPolicyError(
                    "session starting revision is outside its target scope"
                )
            if self.targets.active_revision(revision.target_id).id != revision.id:
                raise ExpectationPolicyError(
                    "session must start from the target's active revision"
                )
            return self._write_locked(session, text)

    def status(self, session_id: str) -> str:
        """Return whether the requested session is open or finished.

        post: __return__ in ('open', 'finished')
        """
        self.get(session_id)
        events = self.events_for_session(session_id)
        finished = [event for event in events if event.kind == "finished"]
        if len(finished) > 1:
            raise CorruptRecordError(
                f"session has multiple finish events: {session_id}"
            )
        return "finished" if finished else "open"

    def events_for_session(self, session_id: str) -> list[SessionEvent]:
        """Return session events ordered by ID.

        post: all(event.session_id == session_id for event in __return__)
        post: [event.id for event in __return__] == sorted(event.id for event in __return__)
        """
        self.get(session_id)
        return sorted(
            (event for event in self.events.list() if event.session_id == session_id),
            key=lambda event: event.id,
        )

    def append_event(self, event: SessionEvent) -> SessionEvent:
        """Append an event to an existing session.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is event
        """
        self.events._validate_record(event)
        text = serialize_record(event)
        with self._record_lock():
            session = self.get(event.session_id)
            if self.status(session.id) != "open":
                raise ExpectationPolicyError(
                    "cannot append events to a finished session"
                )
            return self.events._write_locked(event, text)

    def finish(self, event: SessionEvent) -> SessionEvent:
        """Finish an open session with a finished event.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is event and self.status(event.session_id) == 'finished'
        """
        if event.kind != "finished":
            raise ExpectationPolicyError("session finish requires a finished event")
        return self.append_event(event)

    def append_decision(self, event: SessionEvent) -> SessionEvent:
        """Append a decision event to an open session.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is event and self.status(event.session_id) == 'open'
        """
        if event.kind != "decision":
            raise ExpectationPolicyError("session decision requires a decision event")
        return self.append_event(event)


class CaseStore(RecordStore[Case]):
    """Immutable cases with typed lookup, batch preflight and deduplication."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "cases", Case, project_uuid)
        self.targets: RecordStore[Target] = RecordStore(
            root, "targets", Target, project_uuid
        )
        self.categories = CategoryStore(root, project_uuid)
        self.sessions = SessionStore(root, project_uuid)

    def _validate_relations(self, case: Case) -> None:
        self._validate_record(case)
        self.targets.get(case.target_id)
        for category_id in case.category_ids:
            category = self.categories.get(category_id)
            if category.target_id != case.target_id:
                raise ExpectationPolicyError("case category belongs to another target")
        if case.parent_case_id is not None:
            parent = self.get(case.parent_case_id)
            if parent.target_id != case.target_id:
                raise ExpectationPolicyError("parent case belongs to another target")
        if case.session_id is not None:
            session = self.sessions.get(case.session_id)
            if (
                self.sessions.status(session.id) != "open"
                or case.target_id not in session.target_ids
            ):
                raise ExpectationPolicyError(
                    "case session must be open and include the target"
                )

    def save(self, record: Case) -> Case:
        """Create a case after validating its target, relations, and session budget.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is record
        """
        case = record
        self._validate_record(case)
        text = serialize_record(case)
        with self._record_lock():
            self._validate_relations(case)
            if self._record_path(case.id).exists():
                return self._write_locked(case, text)
            if case.session_id is not None:
                session = self.sessions.get(case.session_id)
                budget = session.limits.get("new_cases")
                used = sum(item.session_id == session.id for item in self.list())
                if budget is not None and used >= budget:
                    raise ExpectationPolicyError(
                        f"session new-case budget is exhausted: {session.id}"
                    )
            return self._write_locked(case, text)

    def lookup(
        self,
        target_id: str,
        args: list[Any],
        kwargs: dict[str, Any],
    ) -> Case | None:
        """Find the case matching the exact typed invocation, if recorded.

        raises: RecordNotFoundError
        post: __return__ is None or (__return__.target_id == target_id and __return__.input_fingerprint == input_fingerprint(target_id, args, kwargs))
        """
        fingerprint = input_fingerprint(target_id, args, kwargs)
        return next(
            (
                case
                for case in self.list()
                if case.target_id == target_id and case.input_fingerprint == fingerprint
            ),
            None,
        )

    def page_for_target(
        self,
        target_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        category_id: str | None = None,
    ) -> tuple[list[Case], int]:
        """Return a page of matching cases and the total matching count.

        post: len(__return__[0]) <= limit and __return__[1] >= len(__return__[0])
        post: all(case.target_id == target_id for case in __return__[0])
        post: category_id is None or all(category_id in case.category_ids for case in __return__[0])
        post: [case.id for case in __return__[0]] == sorted(case.id for case in __return__[0])
        """
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError(
                "case pagination requires 1 <= limit <= 500 and offset >= 0"
            )
        self.targets.get(target_id)
        if category_id is not None:
            category = self.categories.get(category_id)
            if category.target_id != target_id:
                raise ExpectationPolicyError(
                    "case-list category belongs to another target"
                )
        cases = [case for case in self.list() if case.target_id == target_id]
        if category_id is not None:
            cases = [case for case in cases if category_id in case.category_ids]
        cases.sort(key=lambda case: case.id)
        return cases[offset : offset + limit], len(cases)

    def create_many(self, cases: list[Case]) -> list[tuple[Case, bool]]:
        """Preflight the whole batch before saving any new case records.

        post: len(__return__) == len(cases)
        post: all(result.target_id == case.target_id and result.input_fingerprint == case.input_fingerprint for case, (result, created) in zip(cases, __return__))
        post: all(not created or result == case for case, (result, created) in zip(cases, __return__))
        """
        prepared: list[tuple[Case, str]] = []
        seen_ids: set[str] = set()
        for case in cases:
            self._validate_record(case)
            if case.id in seen_ids:
                raise DuplicateRecordError(
                    f"case batch contains the same record id twice: {case.id}"
                )
            seen_ids.add(case.id)
            prepared.append((case, serialize_record(case)))
        if not prepared:
            return []

        with self._record_lock():
            for case, _ in prepared:
                self._validate_relations(case)
            existing = self.list()
            by_id = {case.id: case for case in existing}
            canonical_by_input = {
                (case.target_id, case.input_fingerprint): case for case in existing
            }
            results: list[tuple[Case, bool]] = []
            pending: list[tuple[Case, str]] = []
            for case, text in prepared:
                stored_with_id = by_id.get(case.id)
                if stored_with_id is not None:
                    if stored_with_id != case:
                        raise DuplicateRecordError(
                            f"record id already belongs to another case: {case.id}"
                        )
                    results.append((stored_with_id, False))
                    continue
                key = (case.target_id, case.input_fingerprint)
                canonical = canonical_by_input.get(key)
                if canonical is not None:
                    results.append((canonical, False))
                    continue
                canonical_by_input[key] = case
                pending.append((case, text))
                results.append((case, True))

            session_counts: dict[str, int] = {}
            for case, _ in pending:
                if case.session_id is not None:
                    session_counts[case.session_id] = (
                        session_counts.get(case.session_id, 0) + 1
                    )
            for session_id, new_count in session_counts.items():
                session = self.sessions.get(session_id)
                budget = session.limits.get("new_cases")
                used = sum(item.session_id == session.id for item in existing)
                if budget is not None and used + new_count > budget:
                    raise ExpectationPolicyError(
                        f"session new-case budget is exhausted: {session.id}"
                    )

            for case, text in pending:
                self._write_locked(case, text)
            return results

    def create_or_get(self, case: Case) -> tuple[Case, bool]:
        """Converge concurrent identical case additions on one canonical record.

        post: __return__[0].target_id == case.target_id and __return__[0].input_fingerprint == case.input_fingerprint
        post: not __return__[1] or __return__[0] == case
        """
        return self.create_many([case])[0]


class ExpectationStore(RecordStore[Expectation]):
    """Append-only expectations with explicit supersession and conflict queries."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "expectations", Expectation, project_uuid)
        self.cases = CaseStore(root, project_uuid)
        self.revisions: RecordStore[TargetRevision] = RecordStore(
            root, "target-revisions", TargetRevision, project_uuid
        )

    def save(self, record: Expectation) -> Expectation:
        """Append an expectation whose case and revision share a target.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is expectation
        """
        expectation = record
        self._validate_record(expectation)
        text = serialize_record(expectation)
        with self._record_lock():
            case = self.cases.get(expectation.case_id)
            revision = self.revisions.get(expectation.target_revision_id)
            if case.target_id != revision.target_id:
                raise ExpectationPolicyError(
                    "expectation revision does not belong to the case target"
                )
            if expectation.supersedes is not None:
                previous = self.get(expectation.supersedes)
                if (
                    previous.case_id != expectation.case_id
                    or previous.target_revision_id != expectation.target_revision_id
                ):
                    raise ExpectationPolicyError(
                        "superseded expectation must use the same case "
                        "and target revision"
                    )
                if any(item.supersedes == previous.id for item in self.list()):
                    raise ExpectationPolicyError(
                        f"expectation {previous.id} has already been superseded"
                    )
            return self._write_locked(expectation, text)

    def for_case(
        self,
        case_id: str,
        target_revision_id: str | None = None,
    ) -> list[Expectation]:
        """Return expectations for the case and optional target revision.

        post: all(e.case_id == case_id for e in __return__)
        post: target_revision_id is None or all(e.target_revision_id == target_revision_id for e in __return__)
        """
        case = self.cases.get(case_id)
        if target_revision_id is not None:
            revision = self.revisions.get(target_revision_id)
            if revision.target_id != case.target_id:
                raise ExpectationPolicyError(
                    "target revision does not belong to the case target"
                )
        return [
            expectation
            for expectation in self.list()
            if expectation.case_id == case_id
            and (
                target_revision_id is None
                or expectation.target_revision_id == target_revision_id
            )
        ]

    def current_for_case(
        self,
        case_id: str,
        target_revision_id: str | None = None,
    ) -> list[Expectation]:
        """Exclude expectations superseded within the filtered set.

        post: all(e.case_id == case_id for e in __return__)
        post: all(e.id not in {other.supersedes for other in __return__} for e in __return__)
        """
        expectations = self.for_case(case_id, target_revision_id)
        superseded_ids = {
            expectation.supersedes
            for expectation in expectations
            if expectation.supersedes is not None
        }
        return [
            expectation
            for expectation in expectations
            if expectation.id not in superseded_ids
        ]

    def conflicts_for(
        self,
        case_id: str,
        target_revision_id: str,
    ) -> list[Expectation]:
        """Return current expectations when their signatures conflict.

        post: len(__return__) != 1
        post: all(e.case_id == case_id and e.target_revision_id == target_revision_id for e in __return__)
        """
        expectations = self.current_for_case(case_id, target_revision_id)
        signatures = {
            dumps_json(
                {
                    "outcome": (
                        expectation.outcome.model_dump(mode="json")
                        if expectation.outcome is not None
                        else None
                    ),
                    "comparator": expectation.comparator.model_dump(mode="json"),
                },
                compact=True,
                ensure_ascii=False,
                sort_keys=True,
            )
            for expectation in expectations
        }
        return expectations if len(signatures) > 1 else []

    def unresolved_for_case(
        self,
        case_id: str,
        target_revision_id: str | None = None,
    ) -> list[Expectation]:
        """Return current expectations without an outcome.

        post: all(e.case_id == case_id and e.outcome is None for e in __return__)
        """
        return [
            expectation
            for expectation in self.current_for_case(case_id, target_revision_id)
            if expectation.outcome is None
        ]


class ReviewStore(RecordStore[Review]):
    """Append-only expectation approvals and finding review transitions."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "reviews", Review, project_uuid)
        self.expectations = ExpectationStore(root, project_uuid)
        self.findings = FindingStore(root, project_uuid)

    def save(self, record: Review) -> Review:
        """Append a valid expectation or finding review transition.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: ExpectationConflictError
        raises: DuplicateRecordError
        post: __return__ is review
        """
        review = record
        self._validate_record(review)
        text = serialize_record(review)
        with self._record_lock():
            if review.subject_kind == "expectation":
                expectation = self.expectations.get(review.subject_id)
                if review.decision == "approve":
                    current = self.expectations.current_for_case(
                        expectation.case_id,
                        expectation.target_revision_id,
                    )
                    if not any(item.id == expectation.id for item in current):
                        raise ExpectationPolicyError(
                            "a superseded expectation cannot be approved"
                        )
                    if expectation.outcome is None:
                        raise ExpectationPolicyError(
                            "an unresolved expectation cannot be approved"
                        )
                    if self.expectations.conflicts_for(
                        expectation.case_id,
                        expectation.target_revision_id,
                    ):
                        raise ExpectationConflictError(
                            "conflicting active expectations cannot be approved"
                        )
            else:
                self.findings.get(review.subject_id)
                current_status = self.finding_status(review.subject_id)
                allowed = {
                    "suspected": {"confirm", "reject", "duplicate"},
                    "confirmed": {"duplicate", "resolve"},
                    "rejected": {"reopen"},
                    "duplicate": {"reopen"},
                    "resolved": {"reopen"},
                    "reopened": {"confirm", "reject", "duplicate"},
                }
                if review.decision not in allowed[current_status]:
                    raise ExpectationPolicyError(
                        f"finding cannot transition from {current_status} "
                        f"with decision {review.decision}"
                    )
            return self._write_locked(review, text)

    def for_expectation(self, expectation_id: str) -> list[Review]:
        """Return reviews of the requested expectation.

        post: all(r.subject_kind == 'expectation' and r.subject_id == expectation_id for r in __return__)
        """
        self.expectations.get(expectation_id)
        return [
            review
            for review in self.list()
            if review.subject_kind == "expectation"
            and review.subject_id == expectation_id
        ]

    def latest_for_expectation(self, expectation_id: str) -> Review | None:
        """Return the matching review with the greatest ID, or None.

        post: __return__ is None or (__return__.subject_kind == 'expectation' and __return__.subject_id == expectation_id)
        """
        reviews = self.for_expectation(expectation_id)
        return max(reviews, key=lambda review: review.id) if reviews else None

    def for_finding(self, finding_id: str) -> list[Review]:
        """Return reviews of the requested finding.

        post: all(r.subject_kind == 'finding' and r.subject_id == finding_id for r in __return__)
        """
        self.findings.get(finding_id)
        return [
            review
            for review in self.list()
            if review.subject_kind == "finding" and review.subject_id == finding_id
        ]

    def latest_for_finding(self, finding_id: str) -> Review | None:
        """Return the matching review with the greatest ID, or None.

        post: __return__ is None or (__return__.subject_kind == 'finding' and __return__.subject_id == finding_id)
        """
        reviews = self.for_finding(finding_id)
        return max(reviews, key=lambda review: review.id) if reviews else None

    def finding_status(self, finding_id: str) -> str:
        """Return the status associated with the latest finding review.

        post: __return__ in ('suspected', 'confirmed', 'rejected', 'duplicate', 'resolved', 'reopened')
        """
        review = self.latest_for_finding(finding_id)
        if review is None:
            return "suspected"
        return {
            "confirm": "confirmed",
            "reject": "rejected",
            "duplicate": "duplicate",
            "resolve": "resolved",
            "reopen": "reopened",
        }[review.decision]


class RunStore(RecordStore[Run]):
    """Immutable run intents with append-only observations and final events."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "runs", Run, project_uuid)
        self.targets = TargetStore(root, project_uuid)
        self.cases = CaseStore(root, project_uuid)
        self.expectations = ExpectationStore(root, project_uuid)
        self.events: RecordStore[RunEvent] = RecordStore(
            root, "run-events", RunEvent, project_uuid
        )
        self.observations: RecordStore[Observation] = RecordStore(
            root, "observations", Observation, project_uuid
        )

    def create(self, run: Run) -> Run:
        """Create a run from current, non-conflicting case expectations.

        raises: RecordNotFoundError
        raises: RunLifecycleError
        raises: DuplicateRecordError
        post: __return__ is run and self.status(run.id) == 'started'
        """
        self._validate_record(run)
        text = serialize_record(run)
        with self._record_lock():
            target = self.targets.get(run.target_id)
            revision = self.targets.revisions.get(run.target_revision_id)
            if revision.target_id != target.id:
                raise RunLifecycleError("run target revision belongs to another target")
            pairs: set[tuple[str, str]] = set()
            case_ids: set[str] = set()
            for link in run.case_expectations:
                pair = (link.case_id, link.expectation_id)
                if pair in pairs or link.case_id in case_ids:
                    raise RunLifecycleError(
                        "a run may contain only one expectation per case"
                    )
                pairs.add(pair)
                case_ids.add(link.case_id)
                case = self.cases.get(link.case_id)
                expectation = self.expectations.get(link.expectation_id)
                if case.target_id != target.id:
                    raise RunLifecycleError("run case belongs to another target")
                if expectation.case_id != case.id:
                    raise RunLifecycleError(
                        "run expectation does not belong to its case"
                    )
                if expectation.target_revision_id != revision.id:
                    raise RunLifecycleError(
                        "run expectation must use the run target revision"
                    )
                current_expectations = self.expectations.current_for_case(
                    case.id, revision.id
                )
                if expectation.id not in {
                    current.id for current in current_expectations
                }:
                    raise RunLifecycleError("run expectation has been superseded")
                if self.expectations.conflicts_for(case.id, revision.id):
                    raise RunLifecycleError(
                        "run case has conflicting current expectations"
                    )
            if run.linked_run_id is not None:
                previous = self.get(run.linked_run_id)
                if self.status(previous.id) != "interrupted":
                    raise RunLifecycleError("linked rerun requires an interrupted run")
                if (
                    previous.target_id != run.target_id
                    or previous.target_revision_id != run.target_revision_id
                ):
                    raise RunLifecycleError(
                        "linked rerun must preserve target and revision identity"
                    )
                unfinished = {
                    (link.case_id, link.expectation_id)
                    for link in self.unfinished_case_expectations(previous.id)
                }
                if not pairs or not pairs.issubset(unfinished):
                    raise RunLifecycleError(
                        "linked rerun may contain only unfinished case expectations"
                    )
            return self._write_locked(run, text)

    def status(self, run_id: str) -> str:
        """Return the run's initial or final status.

        post: __return__ in ('started', 'completed', 'interrupted', 'failed')
        """
        self.get(run_id)
        events = [event for event in self.events.list() if event.run_id == run_id]
        if len(events) > 1:
            raise CorruptRecordError(f"run has multiple final events: {run_id}")
        return events[0].status if events else "started"

    def append_observation(self, observation: Observation) -> Observation:
        """Append an observation to an unfinished run.

        post: __return__ == observation
        """
        self.observations._validate_record(observation)
        text = serialize_record(observation)
        with self._record_lock():
            run = self.get(observation.run_id)
            if self.status(run.id) != "started":
                raise RunLifecycleError("cannot append observations to a finalized run")
            expected_pairs = {
                (link.case_id, link.expectation_id) for link in run.case_expectations
            }
            pair = (observation.case_id, observation.expectation_id)
            if pair not in expected_pairs:
                raise RunLifecycleError(
                    "observation does not belong to the run's frozen intent"
                )
            if any(
                item.run_id == run.id and item.case_id == observation.case_id
                for item in self.observations.list()
            ):
                raise RunLifecycleError("run already has an observation for this case")
            return self.observations._write_locked(observation, text)

    def finish(self, event: RunEvent) -> RunEvent:
        """Append a final event to an unfinished run.

        post: __return__ == event
        """
        self.events._validate_record(event)
        text = serialize_record(event)
        with self._record_lock():
            run = self.get(event.run_id)
            if self.status(run.id) != "started":
                raise RunLifecycleError("run already has a final event")
            if event.status == "completed":
                required = {
                    (link.case_id, link.expectation_id)
                    for link in run.case_expectations
                }
                observed = {
                    (item.case_id, item.expectation_id)
                    for item in self.observations.list()
                    if item.run_id == run.id
                }
                if not required.issubset(observed):
                    raise RunLifecycleError(
                        "a completed run requires an observation for every case"
                    )
            return self.events._write_locked(event, text)

    def observations_for_run(self, run_id: str) -> list[Observation]:
        """Return observations belonging to the requested run.

        post: all(item.run_id == run_id for item in __return__)
        """
        return [item for item in self.observations.list() if item.run_id == run_id]

    def unfinished_case_expectations(self, run_id: str) -> list[CaseExpectation]:
        """Return run links that do not yet have observations.

        raises: RecordNotFoundError
        post: all((link.case_id, link.expectation_id) not in {(item.case_id, item.expectation_id) for item in self.observations_for_run(run_id)} for link in __return__)
        """
        run = self.get(run_id)
        observed = {
            (item.case_id, item.expectation_id)
            for item in self.observations_for_run(run_id)
        }
        return [
            link
            for link in run.case_expectations
            if (link.case_id, link.expectation_id) not in observed
        ]


class FindingStore(RecordStore[Finding]):
    """Immutable discrepancy records linked to same-target observations."""

    def __init__(self, root: Path, project_uuid: str) -> None:
        super().__init__(root, "findings", Finding, project_uuid)
        self.runs = RunStore(root, project_uuid)
        self.cases = CaseStore(root, project_uuid)

    def save(self, record: Finding) -> Finding:
        """Create a finding backed by same-target observations including a mismatch.

        raises: RecordNotFoundError
        raises: ExpectationPolicyError
        raises: DuplicateRecordError
        post: __return__ is record
        """
        finding = record
        self._validate_record(finding)
        text = serialize_record(finding)
        with self._record_lock():
            target_id: str | None = None
            has_mismatch = False
            for observation_id in finding.observation_ids:
                observation = self.runs.observations.get(observation_id)
                run = self.runs.get(observation.run_id)
                if target_id is None:
                    target_id = run.target_id
                elif run.target_id != target_id:
                    raise ExpectationPolicyError(
                        "finding observations must belong to one target"
                    )
                has_mismatch = has_mismatch or (
                    observation.comparison_outcome == "mismatch"
                )
            if not has_mismatch:
                raise ExpectationPolicyError(
                    "a finding requires at least one mismatch observation"
                )
            if finding.minimized_case_id is not None:
                case = self.cases.get(finding.minimized_case_id)
                if case.target_id != target_id:
                    raise ExpectationPolicyError(
                        "finding minimized case belongs to another target"
                    )
            return self._write_locked(finding, text)
