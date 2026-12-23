# CLI contract

The installed executable is `probeledger`. Global options are `--root PATH`, `--json`, and `--version`. Put `--root` and `--json` before a command. `--root` may be a project root or a nested path. No command prompts for input.

## Commands shipped

```text
init
status
doctor
storage where
storage set data PATH --scope local
target add SLUG --callable MODULE:NAME
target revise TARGET --reason TEXT [--callable MODULE:NAME]
target list
target show TARGET
category add TARGET SLUG TITLE --rationale TEXT
category list TARGET
category defer ID REASON
session start TARGET --purpose TEXT [--budget N]
session show ID
session finish ID REASON
explore next TARGET [--limit N] [--offset N] [--session ID]
explore context TARGET [--limit N] [--session ID]
case lookup TARGET --file INPUT.json
case add TARGET --file CASE.json
case add-many TARGET --file CASES.json
case list TARGET [--category ID] [--limit N] [--offset N]
case show ID
expectation propose CASE --file EXPECTATION.json
expectation review ID --decision approve|reject --reviewer ID --reason TEXT
run --target TARGET [--case ID] [--pending] [--limit N]
run show ID
observation list CASE
finding create OBSERVATION TITLE [--suspected-root-cause TEXT]
finding list [--status STATUS]
finding review ID --decision confirm|reject|duplicate|resolve|reopen --reviewer ID --reason TEXT
coverage report TARGET
regression TARGET
export TARGET --format json [--output FILE]
skill show
```

`run execute TARGET ...` is also available as an explicit subcommand form. `target revise` clones the current execution configuration, applies optional overrides, and activates a new immutable revision. It does not update expectations. Propose a policy-backed expectation for each case on the new revision before running it.

The MVP does not ship `coverage gaps`, Markdown export, arbitrary command/HTTP adapters, automatic minimization, session decision events, or interactive prompts. Use `explore next` for deterministic category ranking and `export --format json` for approved fixtures.

## JSON files

All input files are UTF-8 JSON. Use `--file -` to read JSON from standard input. Duplicate object keys and non-finite numbers are rejected.

A case file contains `invocation` with `args` and `kwargs`, optional `category_ids`, `rationale`, `source`, `session_id`, and parent/transformation links. Case additions are create-only and deduplicate by exact typed invocation. `case add-many` accepts a JSON array or `{"cases": [...]}` and validates the whole batch before saving.

An expectation file contains `outcome`, `comparator`, `rationale`, `oracle_kind`, `author`, and optional `policy_refs`, `supersedes`, and `unresolved_reason`. A resolved return outcome is `{"kind":"return","value":...}`. An exception outcome is `{"kind":"exception","exception_type":"module.Error","message":null}`. An unresolved expectation uses `"outcome": null` and a non-empty `unresolved_reason`.

## Output envelope and exit codes

Successful JSON commands write one envelope to stdout:

```json
{ "schema_version": 1, "kind": "...", "data": {}, "errors": [] }
```

The `data` value depends on the command. JSON output contains no ANSI escapes. Error envelopes and diagnostics go to stderr, leaving stdout available for machine-readable success data.

| Code | Meaning                                                                            |
| ---- | ---------------------------------------------------------------------------------- |
| 0    | Success, no mismatch or approved regression failure                                |
| 1    | `run` recorded a mismatch, or `regression` found an approved regression            |
| 2    | Invalid invocation, missing project setup, or configuration/storage error          |
| 3    | Run execution or infrastructure failure                                            |
| 4    | Expectation conflict, duplicate identity conflict, or invalid lifecycle transition |
| 5    | Run interrupted                                                                    |

For mixed run results, interruption takes precedence, then infrastructure failure, then mismatch. Unresolved expectations are not passes or failures. A `run` mismatch may be an incorrect expectation or unspecified policy. Regression detection only treats a mismatch as an approved regression when the current expectation is approved. Hypothesis-only mismatches appear separately in the regression report and do not produce a regression exit code.

## Command notes

- `init` is the only command that initializes the project and durable storage. `status`, `doctor`, and `storage where` are read-only.
- `target add` defaults to the current Python interpreter, project-root working directory, exact comparison, and a 10-second timeout. Set `--python-executable`, `--working-directory`, or `--timeout` explicitly when needed.
- `category defer` appends a status event; it does not rewrite the category record.
- `session start` records a target revision and a new-case budget. An open session remains resumable by ID; pass it to `explore` and use its ID in case input.
- `run` executes cases with current expectations for the active target revision. By default it may rerun cases. `--pending` excludes case/expectation pairs already observed on that revision.
- `expectation review` and `finding review` require a reviewer identity and a reason. The CLI records the provided identity and does not claim that an agent is a human reviewer.
- `export` writes only resolved, non-conflicting current-revision expectations whose latest review is approval. If `--output` is supplied, the raw fixture object is written there; the normal CLI envelope still appears on stdout.
- `skill show` prints the packaged harness skill. In JSON mode the skill text is returned in the `data` field.
