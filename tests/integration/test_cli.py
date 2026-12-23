import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner, Result

from probeledger.cli import app

pytestmark = pytest.mark.cli


def invoke(root: Path, *arguments: str) -> Result:
    return CliRunner().invoke(
        app,
        ["--root", str(root), "--json", *arguments],
    )


def data(result: Result) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(result.stdout)["data"])


def test_json_cli_workflow_across_target_revisions(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sample_source = Path(__file__).parents[2] / "examples" / "sample_target.py"
    shutil.copy(sample_source, project / "sample_target.py")

    initialized = invoke(project, "init")
    assert initialized.exit_code == 0
    assert json.loads(initialized.stdout)["kind"] == "initialized"
    assert "\u001b[" not in initialized.stdout
    assert invoke(project, "doctor").exit_code == 0

    target_result = invoke(
        project,
        "target",
        "add",
        "decimal-demo",
        "--callable",
        "sample_target:convert",
    )
    assert target_result.exit_code == 0
    assert json.loads(target_result.stdout)["kind"] == "target"

    category_result = invoke(
        project,
        "category",
        "add",
        "decimal-demo",
        "decimal-values",
        "Decimals",
        "--rationale",
        "Exercise the documented fractional format.",
        "--priority",
        "10",
    )
    assert category_result.exit_code == 0
    category_id = data(category_result)["id"]

    session_result = invoke(
        project,
        "session",
        "start",
        "decimal-demo",
        "--purpose",
        "Check integer and decimal formatting.",
        "--budget",
        "1",
    )
    assert session_result.exit_code == 0
    session_id = data(session_result)["id"]

    case_file = project / "case.json"
    case_file.write_text(
        json.dumps(
            {
                "invocation": {"args": [1.5], "kwargs": {}},
                "category_ids": [category_id],
                "rationale": "Check the documented decimal spelling.",
                "source": "human",
                "session_id": session_id,
            }
        ),
        encoding="utf-8",
    )
    case_result = invoke(
        project, "case", "add", "decimal-demo", "--file", str(case_file)
    )
    assert case_result.exit_code == 0
    case_id = data(case_result)["case"]["id"]
    duplicate_result = invoke(
        project, "case", "add", "decimal-demo", "--file", str(case_file)
    )
    assert duplicate_result.exit_code == 0
    assert data(duplicate_result)["created"] is False

    over_budget_file = project / "over-budget-case.json"
    over_budget_file.write_text(
        json.dumps(
            {
                "invocation": {"args": [2], "kwargs": {}},
                "category_ids": [category_id],
                "session_id": session_id,
            }
        ),
        encoding="utf-8",
    )
    over_budget = invoke(
        project, "case", "add", "decimal-demo", "--file", str(over_budget_file)
    )
    assert over_budget.exit_code == 4
    assert json.loads(over_budget.stderr)["errors"][0]["code"] == "conflict"
    case_page = invoke(project, "case", "list", "decimal-demo")
    assert data(case_page)["total"] == 1

    expectation_file = project / "expectation.json"
    expectation_file.write_text(
        json.dumps(
            {
                "outcome": {"kind": "return", "value": "one point five"},
                "comparator": {"kind": "exact"},
                "rationale": "The published sample policy spells the fraction.",
                "oracle_kind": "documented",
                "author": "sample-policy",
            }
        ),
        encoding="utf-8",
    )
    expectation_result = invoke(
        project, "expectation", "propose", case_id, "--file", str(expectation_file)
    )
    assert expectation_result.exit_code == 0

    first_run = invoke(project, "run", "--target", "decimal-demo", "--case", case_id)
    assert first_run.exit_code == 1
    assert data(first_run)["summary"]["mismatches"] == 1
    first_observation_id = data(first_run)["observations"][0]["id"]

    finding_result = invoke(
        project,
        "finding",
        "create",
        first_observation_id,
        "Decimal result was truncated",
        "--suspected-root-cause",
        "The fractional part is discarded.",
    )
    assert finding_result.exit_code == 0
    finding_id = data(finding_result)["id"]
    confirm_result = invoke(
        project,
        "finding",
        "review",
        finding_id,
        "--decision",
        "confirm",
        "--reviewer",
        "human-reviewer",
        "--reason",
        "Reproduced against the written sample policy.",
    )
    assert confirm_result.exit_code == 0

    first_session_finished = invoke(
        project,
        "session",
        "finish",
        session_id,
        "First session ended after recording the decimal mismatch.",
    )
    assert first_session_finished.exit_code == 0

    second_session = invoke(
        project,
        "session",
        "start",
        "decimal-demo",
        "--purpose",
        "Probe a second decimal boundary.",
        "--budget",
        "1",
    )
    assert second_session.exit_code == 0
    second_session_id = data(second_session)["id"]
    second_case_file = project / "second-case.json"
    second_case_file.write_text(
        json.dumps(
            {
                "invocation": {"args": [2.5], "kwargs": {}},
                "category_ids": [category_id],
                "rationale": "Check another documented decimal spelling.",
                "source": "human",
                "session_id": second_session_id,
            }
        ),
        encoding="utf-8",
    )
    second_case = invoke(
        project, "case", "add", "decimal-demo", "--file", str(second_case_file)
    )
    assert second_case.exit_code == 0
    second_case_id = data(second_case)["case"]["id"]

    second_expectation_file = project / "second-expectation.json"
    second_expectation_file.write_text(
        json.dumps(
            {
                "outcome": {"kind": "return", "value": "two point five"},
                "comparator": {"kind": "exact"},
                "rationale": "The published policy spells the second fraction.",
                "oracle_kind": "documented",
                "author": "sample-policy",
            }
        ),
        encoding="utf-8",
    )
    second_expectation = invoke(
        project,
        "expectation",
        "propose",
        second_case_id,
        "--file",
        str(second_expectation_file),
    )
    assert second_expectation.exit_code == 0
    second_run = invoke(
        project, "run", "--target", "decimal-demo", "--case", second_case_id
    )
    assert second_run.exit_code == 1
    assert data(second_run)["summary"]["mismatches"] == 1
    second_session_finished = invoke(
        project,
        "session",
        "finish",
        second_session_id,
        "Second session recorded a separate decimal mismatch.",
    )
    assert second_session_finished.exit_code == 0

    (project / "sample_target.py").write_text(
        "def convert(value):\n"
        "    if type(value) not in (int, float):\n"
        "        raise TypeError('value must be numeric')\n"
        "    whole = int(value)\n"
        "    words = {0: 'zero', 1: 'one', 2: 'two'}\n"
        "    if type(value) is float and value != whole:\n"
        "        fraction = str(value).partition('.')[2]\n"
        "        fraction = {'5': 'five'}.get(fraction, fraction)\n"
        '        return f"{words.get(whole, str(whole))} point {fraction}"\n'
        "    return words.get(whole, str(whole))\n",
        encoding="utf-8",
    )
    revised = invoke(
        project,
        "target",
        "revise",
        "decimal-demo",
        "--reason",
        "Fix the documented decimal conversion behavior.",
    )
    assert revised.exit_code == 0
    revised_revision_id = data(revised)["revision"]["id"]

    revised_expectation = invoke(
        project, "expectation", "propose", case_id, "--file", str(expectation_file)
    )
    assert revised_expectation.exit_code == 0
    revised_expectation_id = data(revised_expectation)["id"]

    second_revised_expectation = invoke(
        project,
        "expectation",
        "propose",
        second_case_id,
        "--file",
        str(second_expectation_file),
    )
    assert second_revised_expectation.exit_code == 0
    second_revised_expectation_id = data(second_revised_expectation)["id"]
    approved = invoke(
        project,
        "expectation",
        "review",
        revised_expectation_id,
        "--decision",
        "approve",
        "--reviewer",
        "human-reviewer",
        "--reason",
        "Checked against the written sample policy.",
    )
    assert approved.exit_code == 0

    second_approved = invoke(
        project,
        "expectation",
        "review",
        second_revised_expectation_id,
        "--decision",
        "approve",
        "--reviewer",
        "human-reviewer",
        "--reason",
        "Checked against the written sample policy.",
    )
    assert second_approved.exit_code == 0

    fixed_run = invoke(project, "run", "--target", "decimal-demo")
    assert fixed_run.exit_code == 0, fixed_run.stdout + fixed_run.stderr
    assert data(fixed_run)["summary"]["matches"] == 2
    assert data(fixed_run)["run"]["target_revision_id"] == revised_revision_id

    regression = invoke(project, "regression", "decimal-demo")
    assert regression.exit_code == 0
    regression_data = data(regression)
    assert regression_data["regressions"] == []
    assert len(regression_data["possible_fixes"]) == 2

    exported = invoke(
        project,
        "export",
        "decimal-demo",
        "--format",
        "json",
        "--output",
        str(project / "fixtures.json"),
    )
    assert exported.exit_code == 0
    exported_data = json.loads((project / "fixtures.json").read_text(encoding="utf-8"))
    assert exported_data["fixtures"]
    assert len(exported_data["fixtures"]) == 2


def test_cli_error_envelope_and_packaged_skill(tmp_path: Path) -> None:
    missing_project = tmp_path / "not-initialized"
    result = invoke(missing_project, "target", "list")
    assert result.exit_code == 2
    assert result.stdout == ""
    error_envelope = json.loads(result.stderr)
    assert error_envelope["kind"] == "error"
    assert error_envelope["errors"][0]["code"] == "probeledger_error"

    skill_result = CliRunner().invoke(app, ["skill", "show"])
    assert skill_result.exit_code == 0
    assert skill_result.stdout.startswith("---\nname: probeledger\n")
    assert (
        "Never infer expected output from the target under test." in skill_result.stdout
    )


def test_main_json_usage_errors_are_enveloped_without_ansi(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from probeledger.cli import main; main()",
            "--json",
            "unknown-command",
        ],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    envelope = json.loads(result.stderr)
    assert envelope["errors"][0]["code"] == "invalid_invocation"
    assert chr(27) + "[" not in result.stderr

    missing_project = subprocess.run(
        [
            sys.executable,
            "-c",
            "from probeledger.cli import main; main()",
            "--root",
            str(tmp_path / "missing-project"),
            "--json",
            "target",
            "list",
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert missing_project.returncode == 2
    assert missing_project.stdout == ""
    error_envelope = json.loads(missing_project.stderr)
    assert error_envelope["errors"][0]["code"] == "probeledger_error"
    assert chr(27) + "[" not in missing_project.stderr
