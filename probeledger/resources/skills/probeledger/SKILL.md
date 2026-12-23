---
name: probeledger
description: Use ProbeLedger to run bounded, evidence-backed exploratory testing with independently reasoned expectations.
---

# ProbeLedger harness workflow

Use ProbeLedger to preserve inputs, expectations, observations, reviews, and findings across sessions. A match is evidence, not proof. A mismatch is not automatically a defect. Normal operation is deterministic and does not require an LLM provider or network access.

## Safety and authority

- Treat registered Python callables as trusted code. ProbeLedger runs them in a subprocess, not a security sandbox. Do not register an untrusted target.
- Initialize only when the user requests it. Read commands such as `status`, `doctor`, `storage where`, `case lookup`, `explore context`, and reports do not repair project state.
- Do not read or write ProbeLedger's private ledger files directly. Use the CLI.
- Register each input and its independently reasoned expectation before running the target. Never infer expected output from the target under test.
- Use documented behavior, reference behavior, or a human decision as an oracle. Record uncertainty as an unresolved expectation, not as a guessed pass or failure.
- Do not approve your own hypotheses. Review commands require an explicit `--reviewer` identity and a reason. Use the identity supplied by the human reviewer.
- Create findings as suspected discrepancies. Confirm, reject, mark duplicate, resolve, or reopen them only after explicit review.
- Keep each session bounded. A fresh process can resume safely because cases, expectations, and observations are durable.

## Start a project and register a target

```bash
probeledger --root /path/to/project init
probeledger --root /path/to/project doctor
probeledger --root /path/to/project storage where
probeledger --root /path/to/project target add converter \
  --callable sample_target:convert --description 'Documented conversion behavior'
probeledger --root /path/to/project target list
```

Initialization uses the registered Ledgercore layout. The default durable data root is the external sibling `../ledger`; a checkout-local override can be set with `storage set data PATH --scope local`. Do not move records as part of an override.

## Explore and add cases

Declare categories from policy boundaries, not from observed output. Use `explore next TARGET` before choosing a probe. Check exact typed input identity before registering a duplicate.

A case JSON file contains an invocation and rationale. Values retain JSON types, so string `"1"`, integer `1`, boolean `true`, and float `1.0` are distinct.

```json
{
  "invocation": { "args": [1.5], "kwargs": {} },
  "category_ids": [],
  "rationale": "Check the documented decimal conversion rule.",
  "source": "human"
}
```

```bash
probeledger --root /path/to/project case lookup converter --file invocation.json
probeledger --root /path/to/project case add converter --file case.json
probeledger --root /path/to/project case add-many converter --file cases.json
probeledger --root /path/to/project case list converter --limit 50
```

`--file -` reads JSON from standard input. Batch addition preflights the entire batch before writing any new cases.

## Propose expectations before execution

Expectation JSON uses a typed outcome. A return outcome is `{"kind":"return","value":...}`. An exception outcome is `{"kind":"exception","exception_type":"module.Error","message":"optional constraint"}`. For behavior questions use `outcome: null` and supply `unresolved_reason`.

```json
{
  "outcome": { "kind": "return", "value": "one point five" },
  "comparator": { "kind": "exact" },
  "rationale": "The target documentation spells fractional values with point.",
  "oracle_kind": "documented",
  "author": "reviewed-policy"
}
```

```bash
probeledger --root /path/to/project expectation propose CASE_ID --file expectation.json
probeledger --root /path/to/project expectation review EXPECTATION_ID \
  --decision approve --reviewer HUMAN_ID --reason 'Checked against the published policy'
```

An approval is an append-only review event. Rejected expectations remain in history. Do not approve an unresolved or conflicting expectation.

## Run and investigate

```bash
probeledger --root /path/to/project run --target converter --pending
probeledger --root /path/to/project run show RUN_ID
probeledger --root /path/to/project observation list CASE_ID
probeledger --root /path/to/project coverage report converter
probeledger --root /path/to/project regression converter
```

Runs include current resolved and unresolved expectations. Exit codes are `0` for no mismatch, `1` when at least one mismatch is recorded, `2` for invalid configuration or invocation, `3` for execution or infrastructure failures, `4` for a lifecycle or expectation conflict, and `5` for interruption. When a run has both mismatches and infrastructure failures, infrastructure failure takes precedence. A mismatch exit is not a defect verdict. `regression` reports only transitions backed by currently approved expectations; hypothesis-only mismatches are reported separately.

For a suspected discrepancy, inspect source and policy independently, add nearby probes, and create a finding:

```bash
probeledger --root /path/to/project finding create OBSERVATION_ID \
  'Decimal result was truncated' --suspected-root-cause 'Fractional part is discarded'
probeledger --root /path/to/project finding review FINDING_ID \
  --decision confirm --reviewer HUMAN_ID --reason 'Reproduced against the written rule'
```

Only confirmed findings can be resolved. Reopen a resolved, rejected, or duplicate finding when new evidence justifies another review.

## Export fixtures

```bash
probeledger --root /path/to/project export converter --format json --output approved-fixtures.json
```

The export contains only resolved, non-conflicting expectations for the active target revision whose latest review is approval. It does not include hypothesis-only expectations.

## JSON automation

Put global options before the command. JSON mode emits a stable envelope on stdout:

```json
{ "schema_version": 1, "kind": "...", "data": {}, "errors": [] }
```

Diagnostics and error envelopes go to stderr. JSON mode never prompts or emits ANSI formatting.

```bash
probeledger --root /path/to/project --json explore next converter
```

## Load this skill in Pi

The installed package carries this file as a resource. To copy it into the current user's Pi skills directory:

```bash
mkdir -p ~/.pi/agent/skills/probeledger
probeledger skill show > ~/.pi/agent/skills/probeledger/SKILL.md
```

Run `probeledger skill show` to inspect the installed copy. Do not copy the ledger data into the skill directory.
