"""Typer command-line interface for ProbeLedger."""

from __future__ import annotations

# ruff: noqa: B008
import functools
import getpass
import importlib.metadata
import importlib.resources
import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar, cast

import typer

try:
    from typer._click.exceptions import ClickException as TyperClickException
except ImportError:
    from click.exceptions import (  # type: ignore[assignment]
        ClickException as TyperClickException,
    )
from pydantic import BaseModel, ValidationError
from rich.console import Console
from rich.pretty import Pretty

from probeledger.comparison import compare_expectation
from probeledger.errors import (
    DuplicateRecordError,
    ExpectationConflictError,
    ExpectationPolicyError,
    ProbeLedgerError,
    ProjectError,
    RunLifecycleError,
    StorageError,
)
from probeledger.execution import run_callable
from probeledger.exploration import build_exploration_context
from probeledger.fingerprints import input_fingerprint, new_record_id
from probeledger.layout import load_layout
from probeledger.models import (
    Case,
    Category,
    CategoryEvent,
    Expectation,
    Finding,
    Invocation,
    Observation,
    Review,
    Run,
    RunEvent,
    Session,
    SessionEvent,
    Target,
    TargetActivation,
    TargetRevision,
)
from probeledger.provenance import capture_provenance
from probeledger.reporting import (
    coverage_report,
    detect_regressions,
    export_approved_fixtures,
)
from probeledger.repository import (
    CaseStore,
    CategoryStore,
    ExpectationStore,
    FindingStore,
    ReviewStore,
    RunStore,
    SessionStore,
    TargetStore,
)
from probeledger.storage import doctor, init_project, storage_set_data, storage_where


class CliState:
    def __init__(self, root: Path, json_output: bool) -> None:
        self.root = root
        self.json_output = json_output
        self.exit_code = 0


_current_state: CliState | None = None


app = typer.Typer(no_args_is_help=True, help="Durable exploratory testing ledger.")
storage_app = typer.Typer(no_args_is_help=True, help="Inspect project storage.")
storage_set_app = typer.Typer(no_args_is_help=True, help="Set local storage overrides.")
target_app = typer.Typer(no_args_is_help=True, help="Register Python callable targets.")
category_app = typer.Typer(
    no_args_is_help=True, help="Manage declared exploration categories."
)
session_app = typer.Typer(
    no_args_is_help=True, help="Manage bounded exploration sessions."
)
explore_app = typer.Typer(
    no_args_is_help=True, help="Inspect deterministic exploration context."
)
case_app = typer.Typer(no_args_is_help=True, help="Manage immutable input cases.")
expectation_app = typer.Typer(
    no_args_is_help=True, help="Propose and review expectations."
)
run_app = typer.Typer(no_args_is_help=True, help="Execute registered cases.")
observation_app = typer.Typer(
    no_args_is_help=True, help="Inspect durable run observations."
)
finding_app = typer.Typer(no_args_is_help=True, help="Review suspected discrepancies.")
coverage_app = typer.Typer(no_args_is_help=True, help="Summarize exploration coverage.")

app.add_typer(storage_app, name="storage")
storage_app.add_typer(storage_set_app, name="set")
app.add_typer(target_app, name="target")
app.add_typer(category_app, name="category")
app.add_typer(session_app, name="session")
app.add_typer(explore_app, name="explore")
app.add_typer(case_app, name="case")
app.add_typer(expectation_app, name="expectation")
app.add_typer(run_app, name="run")
app.add_typer(observation_app, name="observation")
app.add_typer(finding_app, name="finding")
app.add_typer(coverage_app, name="coverage")


F = TypeVar("F", bound=Callable[..., Any])


def _version_callback(value: bool) -> bool:
    if value:
        try:
            version = importlib.metadata.version("probeledger")
        except importlib.metadata.PackageNotFoundError:
            version = "unknown"
        typer.echo(version)
        raise typer.Exit()
    return value


@app.callback()
def root_options(
    context: typer.Context,
    root: Path = typer.Option(Path("."), "--root", help="Project root or nested path."),
    json_output: bool = typer.Option(False, "--json", help="Write a JSON envelope."),
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed package version.",
    ),
) -> None:
    """Initialize shared CLI state from the invocation options.

    post: context.obj is _current_state
    post: _current_state.root == root.expanduser()
    post: _current_state.json_output == json_output
    """
    del version
    global _current_state
    _current_state = CliState(root.expanduser(), json_output)
    context.obj = _current_state


def _state() -> CliState:
    if _current_state is None:
        raise TypeError("CLI state was not initialized")
    return _current_state


def _actor() -> str:
    return os.environ.get("PROBELEDGER_ACTOR") or getpass.getuser() or "unknown"


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _to_data(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return _to_data(asdict(value))
    if isinstance(value, dict):
        return {str(key): _to_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_data(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _exit(exit_code: int) -> None:
    _state().exit_code = exit_code
    raise typer.Exit(exit_code)


def _emit(kind: str, data: Any, *, exit_code: int = 0) -> None:
    state = _state()
    envelope = {
        "schema_version": 1,
        "kind": kind,
        "data": _to_data(data),
        "errors": [],
    }
    if state.json_output:
        typer.echo(json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True))
    elif kind == "skill":
        typer.echo(str(data))
    else:
        Console().print(Pretty(_to_data(data), expand_all=False))
    if exit_code:
        _exit(exit_code)


def _fail(message: str, *, code: str, exit_code: int) -> None:
    state = _state()
    envelope = {
        "schema_version": 1,
        "kind": "error",
        "data": None,
        "errors": [{"code": code, "message": message}],
    }
    if state.json_output:
        typer.echo(json.dumps(envelope, ensure_ascii=False, sort_keys=True), err=True)
    else:
        Console(stderr=True).print(f"[red]{code}[/red]: {message}")
    _exit(exit_code)


def _guard(function: F) -> F:
    @functools.wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except KeyboardInterrupt:
            _fail("operation interrupted", code="interrupted", exit_code=5)
        except (
            ExpectationConflictError,
            ExpectationPolicyError,
            DuplicateRecordError,
            RunLifecycleError,
        ) as exc:
            _fail(str(exc), code="conflict", exit_code=4)
        except (ProjectError, StorageError, ProbeLedgerError) as exc:
            _fail(str(exc), code="probeledger_error", exit_code=2)
        except (
            OSError,
            ValueError,
            TypeError,
            ValidationError,
            json.JSONDecodeError,
        ) as exc:
            _fail(str(exc), code="invalid_invocation", exit_code=2)

    return cast(F, wrapped)


def _open_project() -> tuple[Path, str, Path]:
    state = _state()
    layout = load_layout(state.root)
    result = doctor(layout.project_root)
    if not result["ok"]:
        details = "; ".join(issue["message"] for issue in result["issues"])
        raise StorageError(
            f"project storage is not ready; run 'probeledger init': {details}"
        )
    return layout.project_root, layout.project_uuid, layout.mounts["data"].path


def _find_target(store: TargetStore, selector: str) -> Target:
    matches = [
        target
        for target in store.list()
        if target.id == selector or target.slug == selector
    ]
    if not matches:
        raise ValueError(f"target not found: {selector}")
    if len(matches) > 1:
        raise ValueError(f"target selector is ambiguous: {selector}")
    return matches[0]


def _read_json(path: Path) -> Any:
    if str(path) == "-":
        text = sys.stdin.read()
    else:
        text = path.read_text(encoding="utf-8")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key {key!r}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON number {value}")

    return json.loads(
        text, object_pairs_hook=unique_object, parse_constant=reject_constant
    )


def _record_fields(project_uuid: str, kind: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": new_record_id(kind),
        "created_at": _now(),
        "project_uuid": project_uuid,
        "actor": _actor(),
    }


@app.command()
@_guard
def init() -> None:
    """Explicitly initialize the project and canonical storage mounts.

    raises: typer.Exit
    """
    _emit("initialized", init_project(_state().root))


@app.command()
@_guard
def status() -> None:
    """Show project storage health without changing durable state.

    raises: typer.Exit
    """
    result = doctor(_state().root)
    _emit("status", result, exit_code=0 if result["ok"] else 2)


@app.command("doctor")
@_guard
def doctor_command() -> None:
    """Diagnose project registration, config and storage ownership.

    raises: typer.Exit
    """
    result = doctor(_state().root)
    _emit("doctor", result, exit_code=0 if result["ok"] else 2)


@storage_app.command("where")
@_guard
def storage_where_command() -> None:
    """Print canonical manifest, config, data and cache paths.

    raises: typer.Exit
    """
    _emit("storage", storage_where(_state().root))


@storage_set_app.command("data")
@_guard
def storage_set_data_command(
    path: Path,
    scope: str = typer.Option(
        "local", "--scope", help="Only local overrides are supported."
    ),
) -> None:
    """Set a checkout-local external data root without moving records.

    raises: typer.Exit
    """
    if scope != "local":
        raise ValueError("only --scope local is supported")
    _emit("storage", storage_set_data(_state().root, path))


@target_app.command("add")
@_guard
def target_add(
    slug: str,
    callable_ref: str = typer.Option(
        ..., "--callable", help="Python module:qualified_name."
    ),
    description: str = typer.Option("", "--description"),
    python_executable: Path = typer.Option(Path(sys.executable), "--python-executable"),
    working_directory: str = typer.Option(".", "--working-directory"),
    timeout: float = typer.Option(10.0, "--timeout", min=0.01),
) -> None:
    """Register a trusted Python callable and its initial execution revision.

    raises: typer.Exit
    """
    project_root, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target_id = new_record_id("target")
    revision = TargetRevision.model_validate(
        {
            **_record_fields(project_uuid, "target-revision"),
            "target_id": target_id,
            "revision": 1,
            "callable": callable_ref,
            "python_executable": str(python_executable),
            "working_directory": working_directory,
            "timeout_seconds": timeout,
            "comparison_default": {"kind": "exact"},
        }
    )
    target = Target.model_validate(
        {
            **_record_fields(project_uuid, "target"),
            "id": target_id,
            "slug": slug,
            "description": description,
            "adapter_kind": "python_callable",
            "active_revision_id": revision.id,
        }
    )
    targets.create(target, revision)
    _emit(
        "target", {"target": target, "revision": revision, "project_root": project_root}
    )


@target_app.command("revise")
@_guard
def target_revise(
    selector: str,
    reason: str = typer.Option(..., "--reason"),
    callable_ref: str | None = typer.Option(None, "--callable"),
    python_executable: Path | None = typer.Option(None, "--python-executable"),
    working_directory: str | None = typer.Option(None, "--working-directory"),
    timeout: float | None = typer.Option(None, "--timeout", min=0.01),
) -> None:
    """Create and activate a new execution-configuration revision.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target = _find_target(targets, selector)
    previous = targets.active_revision(target.id)
    revision = TargetRevision.model_validate(
        {
            **_record_fields(project_uuid, "target-revision"),
            "target_id": target.id,
            "revision": (
                max(item.revision for item in targets.revision_history(target.id)) + 1
            ),
            "callable": callable_ref or previous.callable,
            "python_executable": str(python_executable or previous.python_executable),
            "working_directory": working_directory or previous.working_directory,
            "timeout_seconds": timeout or previous.timeout_seconds,
            "policy_refs": previous.policy_refs,
            "comparison_default": previous.comparison_default.model_dump(mode="json"),
        }
    )
    targets.add_revision(revision)
    activation = TargetActivation.model_validate(
        {
            **_record_fields(project_uuid, "target-activation"),
            "target_id": target.id,
            "target_revision_id": revision.id,
            "reason": reason,
        }
    )
    targets.activate_revision(activation)
    _emit("target-revision", {"revision": revision, "activation": activation})


@target_app.command("list")
@_guard
def target_list() -> None:
    """List registered targets and their active revisions.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    store = TargetStore(data_root, project_uuid)
    rows = [
        {"target": target, "active_revision": store.active_revision(target.id)}
        for target in store.list()
    ]
    _emit("targets", rows)


@target_app.command("show")
@_guard
def target_show(selector: str) -> None:
    """Show one target and its revision history.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    store = TargetStore(data_root, project_uuid)
    target = _find_target(store, selector)
    _emit(
        "target",
        {
            "target": target,
            "active_revision": store.active_revision(target.id),
            "revisions": store.revision_history(target.id),
        },
    )


@category_app.command("add")
@_guard
def category_add(
    target_selector: str,
    slug: str,
    title: str,
    description: str = typer.Option("", "--description"),
    rationale: str = typer.Option(..., "--rationale"),
    priority: int = typer.Option(0, "--priority", min=0),
    boundaries_file: Path | None = typer.Option(None, "--boundaries-file"),
) -> None:
    """Declare a manually-authored category and representative boundaries.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target = _find_target(targets, target_selector)
    boundaries: list[Any] = []
    if boundaries_file is not None:
        payload = _read_json(boundaries_file)
        if not isinstance(payload, list):
            raise ValueError("boundaries file must contain a JSON array")
        boundaries = payload
    category = Category.model_validate(
        {
            **_record_fields(project_uuid, "category"),
            "target_id": target.id,
            "slug": slug,
            "title": title,
            "description": description,
            "representative_boundaries": boundaries,
            "priority": priority,
            "rationale": rationale,
            "status": "unexplored",
        }
    )
    saved = CategoryStore(data_root, project_uuid).create(category)
    _emit("category", saved)


@category_app.command("list")
@_guard
def category_list(target_selector: str) -> None:
    """List categories with their latest append-only status.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target = _find_target(targets, target_selector)
    store = CategoryStore(data_root, project_uuid)
    rows = [
        {"category": category, "current_status": store.current_status(category.id)}
        for category in store.for_target(target.id)
    ]
    _emit("categories", rows)


@category_app.command("defer")
@_guard
def category_defer(category_id: str, reason: str) -> None:
    """Append a deferred status event with an explicit reason.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    store = CategoryStore(data_root, project_uuid)
    event = CategoryEvent.model_validate(
        {
            **_record_fields(project_uuid, "category-event"),
            "category_id": category_id,
            "status": "deferred",
            "reason": reason,
        }
    )
    _emit("category-event", store.append_event(event))


@session_app.command("start")
@_guard
def session_start(
    target_selector: str,
    purpose: str = typer.Option(..., "--purpose"),
    budget: int = typer.Option(20, "--budget", min=1),
) -> None:
    """Start a bounded exploration session for one target.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target = _find_target(targets, target_selector)
    revision = targets.active_revision(target.id)
    session = Session.model_validate(
        {
            **_record_fields(project_uuid, "session"),
            "target_ids": [target.id],
            "purpose": purpose,
            "limits": {"new_cases": budget},
            "starting_revision_id": revision.id,
        }
    )
    _emit("session", SessionStore(data_root, project_uuid).start(session))


@session_app.command("show")
@_guard
def session_show(session_id: str) -> None:
    """Show a session and its append-only decision history.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    store = SessionStore(data_root, project_uuid)
    session = store.get(session_id)
    _emit(
        "session",
        {
            "session": session,
            "status": store.status(session.id),
            "events": store.events_for_session(session.id),
        },
    )


@session_app.command("finish")
@_guard
def session_finish(session_id: str, reason: str) -> None:
    """Finish an open session with a durable stop reason.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    event = SessionEvent.model_validate(
        {
            **_record_fields(project_uuid, "session-event"),
            "session_id": session_id,
            "kind": "finished",
            "stop_reason": reason,
        }
    )
    _emit("session-event", SessionStore(data_root, project_uuid).finish(event))


@explore_app.command("next")
@_guard
def explore_next(
    target_selector: str,
    limit: int = typer.Option(10, "--limit", min=1, max=100),
    offset: int = typer.Option(0, "--offset", min=0),
    session_id: str | None = typer.Option(None, "--session"),
) -> None:
    """Return deterministic category suggestions and compact prior evidence.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    context = build_exploration_context(
        data_root,
        project_uuid,
        target.id,
        limit=limit,
        offset=offset,
        session_id=session_id,
    )
    _emit("exploration-context", context)


@explore_app.command("context")
@_guard
def explore_context(
    target_selector: str,
    limit: int = typer.Option(10, "--limit", min=1, max=100),
    session_id: str | None = typer.Option(None, "--session"),
) -> None:
    """Show compact exploration context for a target.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    context = build_exploration_context(
        data_root, project_uuid, target.id, limit=limit, session_id=session_id
    )
    _emit("exploration-context", context)


def _make_case(payload: dict[str, Any], target_id: str, project_uuid: str) -> Case:
    invocation = Invocation.model_validate(payload.get("invocation", {}))
    return Case.model_validate(
        {
            **_record_fields(project_uuid, "case"),
            "target_id": target_id,
            "invocation": invocation.model_dump(mode="json"),
            "input_fingerprint": input_fingerprint(
                target_id, invocation.args, invocation.kwargs
            ),
            "category_ids": payload.get("category_ids", []),
            "rationale": payload.get("rationale", "Added through ProbeLedger CLI."),
            "source": payload.get("source", "human"),
            "parent_case_id": payload.get("parent_case_id"),
            "transformation": payload.get("transformation"),
            "session_id": payload.get("session_id"),
        }
    )


@case_app.command("lookup")
@_guard
def case_lookup(
    target_selector: str,
    file: Path = typer.Option(
        ..., "--file", help="JSON invocation file, or - for stdin."
    ),
) -> None:
    """Find an exact typed invocation already registered for a target.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    payload = _read_json(file)
    if not isinstance(payload, dict):
        raise TypeError("invocation file must contain a JSON object")
    invocation = Invocation.model_validate(payload)
    case = CaseStore(data_root, project_uuid).lookup(
        target.id, invocation.args, invocation.kwargs
    )
    _emit("case-lookup", {"found": case is not None, "case": case})


@case_app.command("add")
@_guard
def case_add(
    target_selector: str,
    file: Path = typer.Option(..., "--file", help="Case JSON file, or - for stdin."),
) -> None:
    """Register one case without executing the target.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    payload = _read_json(file)
    if not isinstance(payload, dict):
        raise TypeError("case file must contain a JSON object")
    saved, created = CaseStore(data_root, project_uuid).create_or_get(
        _make_case(payload, target.id, project_uuid)
    )
    _emit("case", {"case": saved, "created": created})


@case_app.command("add-many")
@_guard
def case_add_many(
    target_selector: str,
    file: Path = typer.Option(
        ..., "--file", help="JSON array or an object with cases, or -."
    ),
) -> None:
    """Preflight and register a batch of cases.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    payload = _read_json(file)
    items = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("case batch must be a JSON array of case objects")
    cases = [_make_case(item, target.id, project_uuid) for item in items]
    results = CaseStore(data_root, project_uuid).create_many(cases)
    _emit(
        "case-batch",
        {
            "cases": [{"case": case, "created": created} for case, created in results],
            "created_count": sum(created for _, created in results),
            "duplicate_count": sum(not created for _, created in results),
        },
    )


@case_app.command("list")
@_guard
def case_list(
    target_selector: str,
    category_id: str | None = typer.Option(None, "--category"),
    limit: int = typer.Option(50, "--limit", min=1, max=500),
    offset: int = typer.Option(0, "--offset", min=0),
) -> None:
    """List cases in stable ID order with bounded pagination.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    rows, total = CaseStore(data_root, project_uuid).page_for_target(
        target.id, limit=limit, offset=offset, category_id=category_id
    )
    _emit("cases", {"items": rows, "total": total, "limit": limit, "offset": offset})


@case_app.command("show")
@_guard
def case_show(case_id: str) -> None:
    """Show an input, all current expectations and its observations.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    case = CaseStore(data_root, project_uuid).get(case_id)
    expectations = ExpectationStore(data_root, project_uuid).for_case(case.id)
    observations = [
        item
        for item in RunStore(data_root, project_uuid).observations.list()
        if item.case_id == case.id
    ]
    _emit(
        "case",
        {"case": case, "expectations": expectations, "observations": observations},
    )


@expectation_app.command("propose")
@_guard
def expectation_propose(
    case_id: str,
    file: Path = typer.Option(
        ..., "--file", help="Expectation JSON file, or - for stdin."
    ),
) -> None:
    """Persist an independently reasoned expectation before execution.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    payload = _read_json(file)
    if not isinstance(payload, dict):
        raise TypeError("expectation file must contain a JSON object")
    case = CaseStore(data_root, project_uuid).get(case_id)
    revision = TargetStore(data_root, project_uuid).active_revision(case.target_id)
    expectation = Expectation.model_validate(
        {
            **_record_fields(project_uuid, "expectation"),
            "case_id": case.id,
            "target_revision_id": revision.id,
            "outcome": payload.get("outcome"),
            "comparator": payload.get(
                "comparator", revision.comparison_default.model_dump(mode="json")
            ),
            "policy_refs": payload.get("policy_refs", []),
            "rationale": payload.get("rationale", ""),
            "oracle_kind": payload.get("oracle_kind", "human"),
            "author": payload.get("author", _actor()),
            "supersedes": payload.get("supersedes"),
            "unresolved_reason": payload.get("unresolved_reason"),
        }
    )
    _emit("expectation", ExpectationStore(data_root, project_uuid).save(expectation))


@expectation_app.command("review")
@_guard
def expectation_review(
    expectation_id: str,
    decision: str = typer.Option(..., "--decision", help="approve or reject."),
    reason: str = typer.Option(..., "--reason"),
    reviewer: str = typer.Option(..., "--reviewer", help="Explicit reviewer identity."),
) -> None:
    """Append an expectation approval or rejection by an explicit reviewer.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    review = Review.model_validate(
        {
            **_record_fields(project_uuid, "review"),
            "actor": reviewer,
            "subject_kind": "expectation",
            "subject_id": expectation_id,
            "decision": decision,
            "reason": reason,
        }
    )
    _emit("review", ReviewStore(data_root, project_uuid).save(review))


@run_app.callback(invoke_without_command=True)
@_guard
def run_group_help(
    context: typer.Context,
    target_selector: str | None = typer.Option(None, "--target"),
    case_id: str | None = typer.Option(None, "--case"),
    pending: bool = typer.Option(False, "--pending"),
    limit: int = typer.Option(50, "--limit", min=1, max=500),
) -> None:
    """Show run command guidance when no run subcommand is selected.

    raises: typer.Exit
    """
    if context.invoked_subcommand is None:
        if target_selector is None:
            raise ValueError("run requires --target when no subcommand is given")
        run_execute(target_selector, case_id, pending, limit)


@run_app.command("execute")
@_guard
def run_execute(
    target_selector: str,
    case_id: str | None = typer.Option(None, "--case"),
    pending: bool = typer.Option(False, "--pending"),
    limit: int = typer.Option(50, "--limit", min=1, max=500),
) -> None:
    """Execute cases with current expectations and persist all observations.

    raises: typer.Exit
    """
    project_root, project_uuid, data_root = _open_project()
    targets = TargetStore(data_root, project_uuid)
    target = _find_target(targets, target_selector)
    revision = targets.active_revision(target.id)
    cases_store = CaseStore(data_root, project_uuid)
    expectations = ExpectationStore(data_root, project_uuid)
    runs = RunStore(data_root, project_uuid)
    target_cases = (
        [cases_store.get(case_id)]
        if case_id is not None
        else [case for case in cases_store.list() if case.target_id == target.id]
    )
    for case in target_cases:
        if case.target_id != target.id:
            raise ValueError(f"case {case.id} belongs to another target")
    prior_runs = [
        run
        for run in runs.list()
        if run.target_id == target.id and run.target_revision_id == revision.id
    ]
    prior_run_ids = {run.id for run in prior_runs}
    observed_pairs = {
        (item.case_id, item.expectation_id)
        for item in runs.observations.list()
        if item.run_id in prior_run_ids
    }
    selected: list[tuple[Case, Expectation]] = []
    for case in sorted(target_cases, key=lambda item: item.id):
        current = expectations.current_for_case(case.id, revision.id)
        if not current:
            continue
        if expectations.conflicts_for(case.id, revision.id):
            raise ExpectationConflictError(
                f"case has conflicting expectations: {case.id}"
            )
        expectation = current[0]
        if pending and (case.id, expectation.id) in observed_pairs:
            continue
        selected.append((case, expectation))
    selected = selected[:limit]
    if not selected:
        raise ValueError("no eligible cases with current expectations")

    provenance = capture_provenance(project_root)
    run = Run.model_validate(
        {
            **_record_fields(project_uuid, "run"),
            "target_id": target.id,
            "target_revision_id": revision.id,
            "case_expectations": [
                {"case_id": case.id, "expectation_id": expectation.id}
                for case, expectation in selected
            ],
            "python_version": provenance.python_version,
            "package_versions": provenance.package_versions,
            "git_commit": provenance.git_commit,
            "git_dirty": provenance.git_dirty,
            "dirty_fingerprint": provenance.dirty_fingerprint,
            "runner_settings": {"timeout_seconds": revision.timeout_seconds},
        }
    )
    runs.create(run)
    observations: list[Observation] = []
    interrupted = False
    try:
        for case, expectation in selected:
            result = run_callable(
                revision,
                case.invocation.args,
                case.invocation.kwargs,
                project_root,
            )
            if result.status == "timeout":
                outcome = "timeout"
            elif result.status == "execution_error" or result.actual is None:
                outcome = "execution_error"
            else:
                outcome = compare_expectation(expectation, result.actual)
            observation = Observation.model_validate(
                {
                    **_record_fields(project_uuid, "observation"),
                    "run_id": run.id,
                    "case_id": case.id,
                    "expectation_id": expectation.id,
                    "actual": (
                        result.actual.model_dump(mode="json")
                        if result.actual is not None
                        else None
                    ),
                    "comparison_outcome": outcome,
                    "duration_seconds": result.duration_seconds,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "stdout_truncated": result.stdout_truncated,
                    "stderr_truncated": result.stderr_truncated,
                    "error_classification": result.error_classification,
                }
            )
            observations.append(runs.append_observation(observation))
    except KeyboardInterrupt:
        interrupted = True

    event = RunEvent.model_validate(
        {
            **_record_fields(project_uuid, "run-event"),
            "run_id": run.id,
            "status": "interrupted" if interrupted else "completed",
            "reason": "keyboard interrupt" if interrupted else None,
        }
    )
    runs.finish(event)
    summary = {
        "matches": sum(item.comparison_outcome == "match" for item in observations),
        "mismatches": sum(
            item.comparison_outcome == "mismatch" for item in observations
        ),
        "unresolved": sum(
            item.comparison_outcome == "unresolved" for item in observations
        ),
        "infrastructure_failures": sum(
            item.comparison_outcome in {"timeout", "execution_error"}
            for item in observations
        ),
        "status": "interrupted" if interrupted else "completed",
    }
    if interrupted:
        exit_code = 5
    elif summary["infrastructure_failures"]:
        exit_code = 3
    elif summary["mismatches"]:
        exit_code = 1
    else:
        exit_code = 0
    _emit(
        "run-result",
        {"run": run, "event": event, "observations": observations, "summary": summary},
        exit_code=exit_code,
    )


@run_app.command("show")
@_guard
def run_show(run_id: str) -> None:
    """Show a run intent, final status and immutable observations.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    store = RunStore(data_root, project_uuid)
    run = store.get(run_id)
    _emit(
        "run",
        {
            "run": run,
            "status": store.status(run.id),
            "observations": store.observations_for_run(run.id),
        },
    )


@observation_app.command("list")
@_guard
def observation_list(case_id: str) -> None:
    """List all historical observations for one case.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    CaseStore(data_root, project_uuid).get(case_id)
    observations = [
        item
        for item in RunStore(data_root, project_uuid).observations.list()
        if item.case_id == case_id
    ]
    observations.sort(key=lambda item: (item.created_at, item.id))
    _emit("observations", observations)


@finding_app.command("create")
@_guard
def finding_create(
    observation_id: str,
    title: str,
    suspected_root_cause: str = typer.Option("", "--suspected-root-cause"),
    minimized_case_id: str | None = typer.Option(None, "--minimized-case"),
) -> None:
    """Record a suspected discrepancy without asserting it is a defect.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    finding = Finding.model_validate(
        {
            **_record_fields(project_uuid, "finding"),
            "observation_ids": [observation_id],
            "title": title,
            "suspected_root_cause": suspected_root_cause,
            "minimized_case_id": minimized_case_id,
        }
    )
    _emit("finding", FindingStore(data_root, project_uuid).save(finding))


@finding_app.command("list")
@_guard
def finding_list(
    status_filter: str | None = typer.Option(None, "--status"),
) -> None:
    """List suspected findings and their latest reviewed statuses.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    findings = FindingStore(data_root, project_uuid).list()
    reviews = ReviewStore(data_root, project_uuid)
    rows = [
        {"finding": finding, "status": reviews.finding_status(finding.id)}
        for finding in findings
        if status_filter is None or reviews.finding_status(finding.id) == status_filter
    ]
    _emit("findings", rows)


@finding_app.command("review")
@_guard
def finding_review(
    finding_id: str,
    decision: str = typer.Option(..., "--decision"),
    reason: str = typer.Option(..., "--reason"),
    reviewer: str = typer.Option(..., "--reviewer"),
) -> None:
    """Append a reviewed finding transition using an explicit reviewer identity.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    review = Review.model_validate(
        {
            **_record_fields(project_uuid, "review"),
            "actor": reviewer,
            "subject_kind": "finding",
            "subject_id": finding_id,
            "decision": decision,
            "reason": reason,
        }
    )
    _emit("review", ReviewStore(data_root, project_uuid).save(review))


@coverage_app.command("report")
@_guard
def coverage_report_command(target_selector: str) -> None:
    """Summarize current and stale category/evidence coverage.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    _emit("coverage-report", coverage_report(data_root, project_uuid, target.id))


@app.command("regression")
@_guard
def regression_run(target_selector: str) -> None:
    """Report regressions only for currently approved expectations.

    raises: typer.Exit
    """
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    report = detect_regressions(data_root, project_uuid, target.id)
    _emit("regression-report", report, exit_code=1 if report.regressions else 0)


@app.command("export")
@_guard
def export_command(
    target_selector: str,
    format_name: str = typer.Option("json", "--format"),
    output: Path | None = typer.Option(None, "--output"),
) -> None:
    """Export approved current-revision expectations as reproducible JSON fixtures.

    raises: typer.Exit
    """
    if format_name != "json":
        raise ValueError("only --format json is supported")
    _, project_uuid, data_root = _open_project()
    target = _find_target(TargetStore(data_root, project_uuid), target_selector)
    fixtures = export_approved_fixtures(data_root, project_uuid, target.id)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(fixtures, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    _emit("approved-fixtures", {"fixtures": fixtures, "output": output})


@app.command("skill")
@_guard
def skill_show(
    action: str = typer.Argument(
        ..., help="Use 'show' to print the packaged harness skill."
    ),
) -> None:
    """Print the packaged ProbeLedger harness skill.

    raises: typer.Exit
    """
    if action != "show":
        raise ValueError("the only supported skill action is 'show'")
    text = (
        importlib.resources.files("probeledger")
        .joinpath("resources", "skills", "probeledger", "SKILL.md")
        .read_text(encoding="utf-8")
    )
    _emit("skill", text)


def main() -> None:
    """Run the CLI application and propagate its terminal exit behavior.

    raises: SystemExit
    """
    global _current_state
    _current_state = None
    try:
        app(standalone_mode=False)
    except TyperClickException as exc:
        message = exc.format_message()
        if "--json" in sys.argv:
            envelope = {
                "schema_version": 1,
                "kind": "error",
                "data": None,
                "errors": [{"code": "invalid_invocation", "message": message}],
            }
            typer.echo(
                json.dumps(envelope, ensure_ascii=False, sort_keys=True), err=True
            )
        else:
            Console(stderr=True).print(message)
        raise SystemExit(exc.exit_code) from exc
    except typer.Exit as exc:
        raise SystemExit(exc.exit_code) from exc
    if _current_state is not None and _current_state.exit_code:
        raise SystemExit(_current_state.exit_code)
