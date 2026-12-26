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
    """Accept only finite, exact JSON values within the configured depth.

    raises: ValueError
    post: __return__ is None
    """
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
    """Generate a local record ID accepted for the requested kind.

    raises: ValueError
    post: validate_record_id(__return__, kind=kind) == __return__
    """
    try:
        return ledgercore.Uuid7IdFormat(prefix=kind).new()
    except (IdFormatError, ValueError) as exc:
        raise ValueError(f"Invalid record kind {kind!r}: {exc}") from exc


def validate_record_id(value: str, *, kind: str | None = None) -> str:
    """Validate a local UUIDv7 reference and any requested record kind.

    raises: ValueError
    post: __return__ == value
    """
    try:
        reference = ledgercore.parse_uuid_local_ref(value)
    except (IdFormatError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid local record ID {value!r}: {exc}") from exc
    if kind is not None and reference.kind != kind:
        raise ValueError(f"Expected a {kind!r} ID, got {reference.kind!r}")
    return value


def global_reference(value: str) -> str:
    """Qualify a valid local ID with the ProbeLedger ledger code.

    raises: ValueError
    post: __return__ == f'{LEDGER_CODE}:{value}'
    """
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
    """Serialize JSON-compatible args and kwargs as canonical JSON.

    raises: ValueError
    post: __return__ == ledgercore.canonical_json({'args': args, 'kwargs': kwargs})
    """
    validate_json_value(args, path="$.args")
    validate_json_value(kwargs, path="$.kwargs")
    return ledgercore.canonical_json({"args": args, "kwargs": kwargs})


def input_fingerprint(
    target_id: str,
    args: list[Any],
    kwargs: dict[str, Any],
) -> str:
    """Hash the target identity and exact typed invocation representation.

    raises: ValueError
    post: len(__return__) == 64 and all(character in '0123456789abcdef' for character in __return__)
    """
    validate_record_id(target_id, kind="target")
    invocation = {"args": args, "kwargs": kwargs}
    value = {"target": target_id, "invocation": invocation}
    validate_json_value(value)
    payload = ledgercore.canonical_json(value)
    return sha256(payload.encode("utf-8")).hexdigest()
