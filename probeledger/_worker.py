"""Standalone child process for trusted Python callable execution."""

from __future__ import annotations

import importlib
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1
MAX_PROTOCOL_BYTES = 1_048_576
MAX_DEPTH = 64
MAX_MESSAGE_BYTES = 65_536


def _json_value(value: Any, depth: int = 0) -> bool:
    if depth > MAX_DEPTH:
        return False
    if value is None or type(value) is bool:
        return True
    if type(value) is int:
        try:
            json.dumps(value)
        except ValueError:
            return False
        return True
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_json_value(item, depth + 1) for item in value)
    if type(value) is dict:
        return all(
            type(key) is str and _json_value(item, depth + 1)
            for key, item in value.items()
        )
    return False


def _bounded_message(value: str) -> str:
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= MAX_MESSAGE_BYTES:
        return encoded.decode("utf-8")
    return encoded[:MAX_MESSAGE_BYTES].decode("utf-8", errors="ignore")


def _write_result(path: Path, payload: dict[str, Any]) -> None:
    encoded = b""
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        encoded = text.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        text = ""
    if not encoded or len(encoded) > MAX_PROTOCOL_BYTES:
        fallback = {
            "protocol_version": PROTOCOL_VERSION,
            "status": "unsupported_return",
            "reason": "worker result cannot be encoded within the protocol limit",
        }
        text = json.dumps(fallback, separators=(",", ":"))
    path.write_text(text, encoding="utf-8")


def _resolve_callable(reference: str) -> Any:
    module_name, separator, qualified_name = reference.partition(":")
    parts = qualified_name.split(".")
    if (
        not separator
        or not module_name
        or not qualified_name
        or any(not part.isidentifier() for part in module_name.split("."))
        or any(not part.isidentifier() for part in parts)
    ):
        raise ValueError("callable must use module:qualified_name syntax")
    value = importlib.import_module(module_name)
    for part in parts:
        value = getattr(value, part)
    if not callable(value):
        raise TypeError("configured target is not callable")
    return value


def _read_request(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        raw = stream.read(MAX_PROTOCOL_BYTES + 1)
    if len(raw) > MAX_PROTOCOL_BYTES:
        raise ValueError("worker request exceeds the protocol size limit")
    request = json.loads(raw.decode("utf-8"))
    if (
        type(request) is not dict
        or set(request) != {"protocol_version", "callable", "args", "kwargs"}
        or request.get("protocol_version") != PROTOCOL_VERSION
        or type(request.get("callable")) is not str
        or type(request.get("args")) is not list
        or type(request.get("kwargs")) is not dict
        or not _json_value(request.get("args"))
        or not _json_value(request.get("kwargs"))
    ):
        raise ValueError("worker request does not match protocol version 1")
    return request


def main() -> int:
    """Return 2 for invalid argv shape; otherwise write a result and return 0.

    post: __return__ in (0, 2)
    post: (__return__ == 2) == (len(sys.argv) != 3)
    """
    if len(sys.argv) != 3:
        return 2
    request_path = Path(sys.argv[1])
    result_path = Path(sys.argv[2])
    try:
        request = _read_request(request_path)
    except (OSError, ValueError, RecursionError) as exc:
        _write_result(
            result_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "status": "invalid_request",
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": _bounded_message(str(exc)),
            },
        )
        return 0

    try:
        callable_value = _resolve_callable(request["callable"])
    except Exception as exc:  # noqa: BLE001
        _write_result(
            result_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "status": "import_error",
                "error_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": _bounded_message(str(exc)),
            },
        )
        return 0

    try:
        value = callable_value(*request["args"], **request["kwargs"])
    except Exception as exc:  # noqa: BLE001
        _write_result(
            result_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "status": "exception",
                "exception_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "message": _bounded_message(str(exc)),
            },
        )
        return 0

    if not _json_value(value):
        _write_result(
            result_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "status": "unsupported_return",
                "reason": "target return value is not finite bounded JSON",
            },
        )
        return 0

    _write_result(
        result_path,
        {"protocol_version": PROTOCOL_VERSION, "status": "return", "value": value},
    )
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    raise SystemExit(main())
