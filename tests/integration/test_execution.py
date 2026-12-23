import sys
import time
from pathlib import Path
from uuid import uuid4

from probeledger.execution import _decode_protocol_result, run_callable
from probeledger.fingerprints import new_record_id
from probeledger.models import ExceptionOutcome, ReturnOutcome, TargetRevision


def make_revision(
    callable_name: str,
    *,
    timeout_seconds: float = 2.0,
    python_executable: str = sys.executable,
) -> TargetRevision:
    return TargetRevision.model_validate(
        {
            "schema_version": 1,
            "id": new_record_id("target-revision"),
            "created_at": "2026-01-01T00:00:00Z",
            "project_uuid": str(uuid4()),
            "actor": "test-agent",
            "target_id": new_record_id("target"),
            "revision": 1,
            "callable": callable_name,
            "python_executable": python_executable,
            "working_directory": ".",
            "timeout_seconds": timeout_seconds,
            "comparison_default": {"kind": "exact"},
        }
    )


def write_target(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    (project / "sample_target.py").write_text(
        """
import os
import subprocess
import sys
import time
from pathlib import Path


def echo(value):
    print("target stdout")
    print("target stderr", file=sys.stderr)
    return value


def fail():
    raise ValueError("bad input")


def unsupported():
    return {1, 2}


def noisy():
    print("x" * 100000)
    print("y" * 100000, file=sys.stderr)
    return "done"


def read_environment():
    return os.environ.get("PROBELEDGER_TEST_VALUE")


def sleep_with_child():
    child = Path.cwd() / "child.py"
    sentinel = Path.cwd() / "child.done"
    child_process = subprocess.Popen([sys.executable, str(child), str(sentinel)])
    (Path.cwd() / "child.pid").write_text(str(child_process.pid), encoding="utf-8")
    time.sleep(30)
""",
        encoding="utf-8",
    )
    (project / "child.py").write_text(
        """
import sys
import time
from pathlib import Path


time.sleep(1)
Path(sys.argv[1]).write_text("survived", encoding="utf-8")
""",
        encoding="utf-8",
    )


def test_worker_returns_typed_value_and_keeps_target_output_separate(
    tmp_path: Path,
) -> None:
    write_target(tmp_path)
    revision = make_revision("sample_target:echo")

    result = run_callable(revision, ["é"], {}, tmp_path)

    assert result.status == "completed"
    assert result.actual == ReturnOutcome.model_validate(
        {"kind": "return", "value": "é"}
    )
    assert "target stdout" in result.stdout
    assert "target stderr" in result.stderr
    assert result.error_classification is None
    assert "sample_target" not in sys.modules


def test_target_exceptions_are_actual_outcomes(tmp_path: Path) -> None:
    write_target(tmp_path)

    result = run_callable(make_revision("sample_target:fail"), [], {}, tmp_path)

    assert result.status == "completed"
    assert result.actual == ExceptionOutcome.model_validate(
        {
            "kind": "exception",
            "exception_type": "builtins.ValueError",
            "message": "bad input",
        }
    )


def test_import_and_unsupported_return_errors_are_classified(tmp_path: Path) -> None:
    write_target(tmp_path)

    missing = run_callable(make_revision("missing_target:run"), [], {}, tmp_path)
    unsupported = run_callable(
        make_revision("sample_target:unsupported"), [], {}, tmp_path
    )

    assert missing.status == "execution_error"
    assert missing.error_classification == "import_error"
    assert unsupported.status == "execution_error"
    assert unsupported.error_classification == "unsupported_return"


def test_noisy_output_is_bounded_and_extra_environment_is_explicit(
    tmp_path: Path,
) -> None:
    write_target(tmp_path)
    noisy = run_callable(make_revision("sample_target:noisy"), [], {}, tmp_path)
    environment = run_callable(
        make_revision("sample_target:read_environment"),
        [],
        {},
        tmp_path,
        extra_environment={"PROBELEDGER_TEST_VALUE": "provided"},
    )

    assert noisy.status == "completed"
    assert noisy.stdout_truncated is True
    assert noisy.stderr_truncated is True
    assert len(noisy.stdout.encode("utf-8")) <= 65_536
    assert len(noisy.stderr.encode("utf-8")) <= 65_536
    assert environment.actual == ReturnOutcome.model_validate(
        {"kind": "return", "value": "provided"}
    )


def test_timeout_terminates_the_worker_process_group(tmp_path: Path) -> None:
    write_target(tmp_path)

    result = run_callable(
        make_revision("sample_target:sleep_with_child", timeout_seconds=0.3),
        [],
        {},
        tmp_path,
    )

    assert result.status == "timeout"
    assert result.error_classification == "timeout"
    assert (tmp_path / "child.pid").is_file()
    time.sleep(1.2)
    assert not (tmp_path / "child.done").exists()


def test_invalid_worker_protocol_is_classified_without_comparison() -> None:
    status, actual, classification = _decode_protocol_result(
        b'{"protocol_version":2,"status":"return","value":1}'
    )

    assert status == "execution_error"
    assert actual is None
    assert classification == "invalid_protocol"
