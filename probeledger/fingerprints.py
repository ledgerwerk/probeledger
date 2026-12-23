"""Typed JSON validation, IDs, references, and exact case fingerprints."""

import math
from hashlib import sha256
from typing import Any

import ledgercore
from ledgercore.errors import IdFormatError

LEDGER_CODE = "pl"
MAX_JSON_DEPTH = 64
MAX_RECORD_BYTES = 1_048_576
MAX_OUTPUT_BYTES = 65_536


def validate_json_value(value: Any, *, path: str = "$", depth: int = 0) -> None:
    """Reject values that cannot be represented safely and exactly as JSON."""
    if depth > MAX_JSON_DEPTH:
        raise ValueError(f"JSON nesting exceeds {MAX_JSON_DEPTH} levels at {path}")
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"Non-finite JSON number at {path}")
        return
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError(f"Invalid Unicode string at {path}") from exc
        return
    if type(value) is list:
        for index, item in enumerate(value):
            validate_json_value(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError(f"JSON object key must be a string at {path}")
            validate_json_value(key, path=f"{path}.<key>", depth=depth + 1)
            validate_json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    raise ValueError(f"Unsupported JSON value {type(value).__name__} at {path}")


def new_record_id(kind: str) -> str:
    """Generate a local kind-prefixed UUIDv7 record identity."""
    try:
        return ledgercore.Uuid7IdFormat(prefix=kind).new()
    except (IdFormatError, ValueError) as exc:
        raise ValueError(f"Invalid record kind {kind!r}: {exc}") from exc


def validate_record_id(value: str, *, kind: str | None = None) -> str:
    """Validate a local Ledgercore UUIDv7 record reference."""
    try:
        reference = ledgercore.parse_uuid_local_ref(value)
    except (IdFormatError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid local record ID {value!r}: {exc}") from exc
    if kind is not None and reference.kind != kind:
        raise ValueError(f"Expected a {kind!r} ID, got {reference.kind!r}")
    return value


def global_reference(value: str) -> str:
    """Return a canonical ProbeLedger-qualified reference for a local ID."""
    try:
        reference = ledgercore.parse_uuid_local_ref(value)
        return ledgercore.LedgerUuidResourceRef(
            ledger=LEDGER_CODE,
            kind=reference.kind,
            resource_uuid=reference.resource_uuid,
        ).global_ref
    except (IdFormatError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid local record ID {value!r}: {exc}") from exc


def canonical_invocation(args: list[Any], kwargs: dict[str, Any]) -> str:
    """Serialize an invocation with type-preserving deterministic JSON."""
    validate_json_value(args, path="$.args")
    validate_json_value(kwargs, path="$.kwargs")
    return ledgercore.canonical_json({"args": args, "kwargs": kwargs})


def input_fingerprint(
    target_id: str,
    args: list[Any],
    kwargs: dict[str, Any],
) -> str:
    """Hash target identity and the exact typed invocation representation."""
    validate_record_id(target_id, kind="target")
    invocation = {"args": args, "kwargs": kwargs}
    value = {"target": target_id, "invocation": invocation}
    validate_json_value(value)
    payload = ledgercore.canonical_json(value)
    return sha256(payload.encode("utf-8")).hexdigest()
