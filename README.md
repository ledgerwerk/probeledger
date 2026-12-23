# ProbeLedger

ProbeLedger is a durable ledger for bounded exploratory testing. It records exact typed inputs and independently reasoned expectations before target execution, preserves observations across sessions, and distinguishes mismatches from confirmed defects. A passing example is evidence, not proof.

Normal use is deterministic and offline. ProbeLedger does not require an LLM provider or make network requests. Python callable targets are trusted subprocesses, not security sandboxes.

## Install

ProbeLedger requires Python 3.11 or newer. Install from a checkout with development tools using:

```bash
python -m pip install -e '.[dev]'
```

The `probeledger` executable is installed by the package. Its version comes from installed distribution metadata. The package includes typing metadata and a portable harness skill.

## Quick start

Create a separate project directory and copy the sample target into it. This avoids initializing storage inside the ProbeLedger checkout.

```bash
mkdir -p /tmp/probeledger-demo
cp /path/to/probeledger/examples/sample_target.py /tmp/probeledger-demo/sample_target.py
cd /tmp/probeledger-demo
probeledger init
probeledger doctor
probeledger target add decimal-demo --callable sample_target:convert
probeledger category add decimal-demo decimals Decimals \
  --rationale 'Check the documented fractional format.' --priority 10
probeledger session start decimal-demo \
  --purpose 'Explore integer and decimal formatting.' --budget 20
```

The sample target has an intentional bug: `convert(1.5)` returns `"one"`, although the sample policy expects `"one point five"`. Create a case JSON file before running the target:

```json
{
  "invocation": { "args": [1.5], "kwargs": {} },
  "category_ids": [],
  "rationale": "Check the documented decimal spelling.",
  "source": "human"
}
```

Then use `case add` to register it, copy the returned case ID, and propose the expectation from the documented policy:

```json
{
  "outcome": { "kind": "return", "value": "one point five" },
  "comparator": { "kind": "exact" },
  "rationale": "The sample policy spells the fractional part.",
  "oracle_kind": "documented",
  "author": "sample-policy"
}
```

```bash
probeledger case add decimal-demo --file case.json
probeledger expectation propose CASE_ID --file expectation.json
probeledger run --target decimal-demo --pending
```

The mismatch is retained as evidence and returns exit code 1. It is not automatically a defect. Investigate independently, then create a suspected finding and obtain an explicit review. After fixing the sample target, create a new target revision with `target revise`, propose and review an expectation for that revision, and run again. Historical observations remain available. Full commands and the JSON contract are in [docs/cli.md](docs/cli.md).

## Storage and project lifecycle

`probeledger init` is explicit. It registers ProbeLedger in the canonical Ledgercore schema-3 project and initializes its bindings. Durable data defaults to the external `../ledger` root and is isolated by project UUID. The cache mount is registered for rebuildable indexes, but the MVP does not materialize index data. Read-only commands do not create or repair project state.

Use `probeledger storage where` to inspect resolved paths. `probeledger storage set data PATH --scope local` writes a checkout-local override without moving existing records. See [docs/storage.md](docs/storage.md).

## Workflow and safety

Register cases and their expectations before execution. Derive expected behavior from documentation, a reference implementation, or an explicit human decision, never from the target under test. Mark unresolved policy questions as unresolved. A mismatch can indicate a defect, a false expectation, or an unspecified policy.

Python targets execute with the configured interpreter, working directory, and timeout in a fresh subprocess. This is not a sandbox. Only run trusted code. See [docs/workflow.md](docs/workflow.md) and [docs/security.md](docs/security.md).

## Packaged harness skill

Inspect the installed skill with:

```bash
probeledger skill show
```

To load it in Pi:

```bash
mkdir -p ~/.pi/agent/skills/probeledger
probeledger skill show > ~/.pi/agent/skills/probeledger/SKILL.md
```

## Development and validation

```bash
python -m pytest -q
python -m ruff check probeledger tests
python -m ruff format --check probeledger tests
python -m mypy probeledger tests
python -m build
python -m twine check dist/*
```

CI targets Linux and Python 3.11 through 3.13. Termux and WSL are not claimed as tested platforms. Release publishing and tagging require separate authorization.
