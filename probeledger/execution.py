"""Bounded trusted-subprocess execution for registered Python callables."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal

from ledgercore.errors import LedgerCoreError
from ledgercore.jsonio import dumps_json
from ledgercore.paths import ensure_inside_base

from probeledger.fingerprints import (
    MAX_OUTPUT_BYTES,
    MAX_RECORD_BYTES,
    validate_json_value,
)
from probeledger.models import ExceptionOutcome, ReturnOutcome, TargetRevision

ExecutionStatus = Literal["completed", "timeout", "execution_error"]


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    actual: ReturnOutcome | ExceptionOutcome | None
    duration_seconds: float
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    error_classification: str | None = None


def _capture(stream: IO[bytes]) -> tuple[bytes, bool]:
    captured = bytearray()
    total = 0
    while chunk := stream.read(8192):
        total += len(chunk)
        remaining = MAX_OUTPUT_BYTES - len(captured)
        if remaining > 0:
            captured.extend(chunk[:remaining])
    return bytes(captured), total > MAX_OUTPUT_BYTES


def _decode_output(raw: bytes) -> tuple[str, bool]:
    """Decode output while preserving the UTF-8 byte limit.

    post: len(__return__[0].encode('utf-8')) <= MAX_OUTPUT_BYTES
    post: __return__[1] == (len(raw.decode('utf-8', errors='replace').encode('utf-8')) > MAX_OUTPUT_BYTES)
    """
    value = raw.decode("utf-8", errors="replace")
    encoded = value.encode("utf-8")
    if len(encoded) > MAX_OUTPUT_BYTES:
        return encoded[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"), True
    return value, False


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif process.poll() is None:
        process.kill()
    process.wait()


def _environment(
    project_root: Path,
    extra_environment: Mapping[str, str] | None,
) -> dict[str, str]:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": str(project_root),
    }
    if os.name == "nt":
        for name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if name in os.environ:
                environment[name] = os.environ[name]
    if extra_environment is not None:
        for name, value in extra_environment.items():
            if (
                not isinstance(name, str)
                or not isinstance(value, str)
                or not name
                or "=" in name
                or "\0" in name
                or "\0" in value
            ):
                raise ValueError("worker environment contains an invalid entry")
            environment[name] = value
        environment["PYTHONPATH"] = os.pathsep.join(
            filter(
                None,
                (
                    str(project_root),
                    (extra_environment or {}).get("PYTHONPATH", ""),
                ),
            )
        )
    return environment


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build an object from unique keys, rejecting duplicate keys.

    post: set(__return__) == {key for key, value in pairs}
    post: all(__return__[key] is value for key, value in pairs)
    """
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number {value}")


def _decode_protocol_result(
    raw: bytes,
) -> tuple[ExecutionStatus, ReturnOutcome | ExceptionOutcome | None, str | None]:
    """Decode a worker result or return an execution error classification.

    post: __return__[0] in ('completed', 'execution_error')
    post: (__return__[0] == 'completed') == (__return__[1] is not None and __return__[2] is None)
    post: __return__[0] != 'execution_error' or (__return__[1] is None and __return__[2] in ('invalid_protocol', 'import_error', 'unsupported_return', 'invalid_request'))
    """
    if len(raw) > MAX_RECORD_BYTES:
        return "execution_error", None, "invalid_protocol"
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return "execution_error", None, "invalid_protocol"
    if (
        type(payload) is not dict
        or type(payload.get("protocol_version")) is not int
        or payload["protocol_version"] != 1
        or type(payload.get("status")) is not str
    ):
        return "execution_error", None, "invalid_protocol"

    status = payload["status"]
    if status == "return" and set(payload) == {"protocol_version", "status", "value"}:
        try:
            validate_json_value(payload["value"], path="$.worker.value")
            actual: ReturnOutcome | ExceptionOutcome = ReturnOutcome.model_validate(
                {"kind": "return", "value": payload["value"]}
            )
        except (ValueError, TypeError):
            return "execution_error", None, "invalid_protocol"
        return "completed", actual, None
    if status == "exception" and set(payload) == {
        "protocol_version",
        "status",
        "exception_type",
        "message",
    }:
        if (
            type(payload["exception_type"]) is not str
            or type(payload["message"]) is not str
        ):
            return "execution_error", None, "invalid_protocol"
        try:
            actual = ExceptionOutcome.model_validate(
                {
                    "kind": "exception",
                    "exception_type": payload["exception_type"],
                    "message": payload["message"],
                }
            )
        except (ValueError, TypeError):
            return "execution_error", None, "invalid_protocol"
        return "completed", actual, None
    if status == "import_error" and set(payload) == {
        "protocol_version",
        "status",
        "error_type",
        "message",
    }:
        return "execution_error", None, "import_error"
    if status == "unsupported_return" and set(payload) == {
        "protocol_version",
        "status",
        "reason",
    }:
        return "execution_error", None, "unsupported_return"
    if status == "invalid_request" and set(payload) == {
        "protocol_version",
        "status",
        "error_type",
        "message",
    }:
        return "execution_error", None, "invalid_request"
    return "execution_error", None, "invalid_protocol"


def run_callable(
    revision: TargetRevision,
    args: list[object],
    kwargs: dict[str, object],
    project_root: Path,
    *,
    extra_environment: Mapping[str, str] | None = None,
) -> ExecutionResult:
    """Run a trusted callable with bounded output and structured status.

    raises: ValueError
    raises: RuntimeError
    post: __return__.status in ('completed', 'timeout', 'execution_error')
    post: __return__.duration_seconds >= 0
    post: len(__return__.stdout.encode('utf-8')) <= MAX_OUTPUT_BYTES
    post: len(__return__.stderr.encode('utf-8')) <= MAX_OUTPUT_BYTES
    post: __return__.status != 'completed' or __return__.actual is not None
    post: __return__.status != 'timeout' or __return__.actual is None
    """
    try:
        root = project_root.expanduser().resolve(strict=True)
    except OSError as exc:
        return ExecutionResult(
            "execution_error",
            None,
            0.0,
            "",
            str(exc),
            False,
            False,
            "invalid_project_root",
        )
    try:
        working_directory = ensure_inside_base(
            root,
            root / revision.working_directory,
            field_name="target working directory",
        )
    except LedgerCoreError as exc:
        return ExecutionResult(
            "execution_error",
            None,
            0.0,
            "",
            str(exc),
            False,
            False,
            "invalid_working_directory",
        )
    if not working_directory.is_dir():
        return ExecutionResult(
            "execution_error",
            None,
            0.0,
            "",
            f"target working directory is not a directory: {working_directory}",
            False,
            False,
            "invalid_working_directory",
        )

    request = {
        "protocol_version": 1,
        "callable": revision.callable,
        "args": args,
        "kwargs": kwargs,
    }
    validate_json_value(request, path="$.worker.request")
    request_text = dumps_json(request, compact=True, ensure_ascii=False, sort_keys=True)
    if len(request_text.encode("utf-8")) > MAX_RECORD_BYTES:
        raise ValueError("worker request exceeds the protocol size limit")

    worker_path = Path(__file__).with_name("_worker.py")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(
        prefix="probeledger-worker-"
    ) as temporary_directory:
        request_path = Path(temporary_directory) / "request.json"
        result_path = Path(temporary_directory) / "result.json"
        request_path.write_text(request_text, encoding="utf-8")
        command = [
            revision.python_executable,
            str(worker_path),
            str(request_path),
            str(result_path),
        ]
        try:
            process = subprocess.Popen(
                command,
                cwd=working_directory,
                env=_environment(root, extra_environment),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=os.name == "posix",
            )
        except (OSError, ValueError) as exc:
            return ExecutionResult(
                "execution_error",
                None,
                time.monotonic() - started,
                "",
                str(exc),
                False,
                False,
                "worker_start_error",
            )

        if process.stdout is None or process.stderr is None:
            _terminate_process(process)
            raise RuntimeError("worker output pipes were not created")

        captures: list[tuple[bytes, bool] | None] = [None, None]
        streams = (process.stdout, process.stderr)
        threads = [
            threading.Thread(
                target=lambda index=index, stream=stream: captures.__setitem__(
                    index, _capture(stream)
                ),
                daemon=True,
            )
            for index, stream in enumerate(streams)
        ]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            process.wait(timeout=revision.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process(process)
        except KeyboardInterrupt:
            _terminate_process(process)
            for thread in threads:
                thread.join()
            raise
        if not timed_out and os.name == "posix":
            _terminate_process(process)
        for thread in threads:
            thread.join()

        duration = time.monotonic() - started
        stdout_bytes, stdout_truncated = captures[0] or (b"", False)
        stderr_bytes, stderr_truncated = captures[1] or (b"", False)
        stdout, stdout_decode_truncated = _decode_output(stdout_bytes)
        stderr, stderr_decode_truncated = _decode_output(stderr_bytes)
        stdout_truncated = stdout_truncated or stdout_decode_truncated
        stderr_truncated = stderr_truncated or stderr_decode_truncated
        if timed_out:
            return ExecutionResult(
                "timeout",
                None,
                duration,
                stdout,
                stderr,
                stdout_truncated,
                stderr_truncated,
                "timeout",
            )
        if process.returncode != 0:
            return ExecutionResult(
                "execution_error",
                None,
                duration,
                stdout,
                stderr,
                stdout_truncated,
                stderr_truncated,
                "worker_exit_nonzero",
            )
        try:
            with result_path.open("rb") as stream:
                result_bytes = stream.read(MAX_RECORD_BYTES + 1)
        except OSError:
            result_bytes = b""
        status, actual, classification = _decode_protocol_result(result_bytes)
        return ExecutionResult(
            status,
            actual,
            duration,
            stdout,
            stderr,
            stdout_truncated,
            stderr_truncated,
            classification,
        )
