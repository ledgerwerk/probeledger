# Architecture decisions

## Scope and dependencies

ProbeLedger is a Python 3.11+ flat-layout package. Domain modules remain independent of Typer and Rich. The Typer CLI owns input/output and composes repository, execution, exploration, reporting, and storage functions. The runtime depends on Typer, Rich, Pydantic v2, filelock, tomlkit, and Ledgercore. Ledgercore is constrained to `>=0.6.1,<0.7.0`, matching TaskLedger's declared compatibility range. The integration uses documented, exported APIs rather than copied storage primitives.

## Canonical project identity and storage

A ProbeLedger project is discovered from the nearest canonical `.ledger/ledger.toml`, using Ledgercore's project locator. The manifest is schema 3 and owns project identity and the authoritative `[ledgers.probeledger]` registration. ProbeLedger never creates a second manifest beside an existing one and preserves unrelated registrations and TOML comments through Ledgercore's manifest reader and writer.

The manifest registration declares a persistent `data` mount with `storage = "external"` and `root = "../ledger"`, plus an `indexes` mount with `storage = "cache"`. The external root is resolved relative to the discovered project root, not the command's current directory. Ledgercore derives the project-isolated data path as:

```text
<resolved external root>/probeledger/<project UUID>/data
```

The cache mount is likewise derived by Ledgercore beneath the platform cache root and includes the ledger name, project UUID, checkout ID, and mount name. The local project configuration is `.ledger/probeledger/config.toml`. This is distinct from the optional schema-3 local mount overlay at `.ledger/ledger.local.toml`.

All layout resolution goes through `load_ledger_project` and `resolve_ledger_layout`. The application uses the actual `ResolvedLedgerLayout.mounts` paths and validates ownership markers through Ledgercore. It does not derive an assumed sibling-ledger path itself. Changing a local data mount writes a Ledgercore local override and does not move or merge data. An explicit project-scoped mount change updates the manifest; any data migration must remain an explicit, reviewed operation.

Initialization is an explicit CLI operation. It creates the project config and initializes the resolved bindings only after validation. Read commands load and validate existing project state without creating files or repairing it. Missing registration, invalid schema, missing configuration, invalid binding, or identity mismatch is reported as an error; no repository-local fallback is permitted. `storage where` reports the resolved project root, manifest, config, data mount, project identity, and cache mount.

## Durable records and execution boundary

The resolved data mount contains immutable versioned JSON records. The cache mount is registered for rebuildable indexes, but the MVP does not materialize index data. Record identity uses Ledgercore UUIDv7 and reference conventions. Writes use Ledgercore deterministic serialization and atomic/create-only operations inside short filelock-protected transactions. No lock is held while a target runs. Future record schemas fail clearly; records are never automatically deleted or migrated.

Target code is imported only by the Python subprocess runner. A fresh process receives structured JSON inputs through an argv-based, shell-free protocol and writes its result through a separate channel. Read commands never import targets. Subprocess execution is explicitly for trusted targets, not a sandbox, and does not promise network or filesystem isolation.

## Packaging and CI

Setuptools and setuptools_scm provide tag-derived versions. `probeledger/_version.py` is generated during builds and ignored in Git. The wheel includes `py.typed` and the portable skill resource. CI runs tests, Ruff, mypy, wheel and source-distribution builds, and Twine metadata checks on Linux for Python 3.11 through 3.13. No publishing or release tagging is performed by CI.

## CLI and report semantics

`probeledger.cli` owns Typer parsing and Rich or JSON presentation. Domain modules do not import the CLI framework. Commands compose storage diagnostics, repositories, the subprocess runner, deterministic exploration, and reporting. JSON mode emits a versioned envelope and never prompts. Exact command names, input JSON, output envelopes, and exit precedence are documented in `docs/cli.md`.

A target's execution configuration is immutable per revision. Expectations are tied to target revisions and retain their review history. Regression reports compare prior actual outcomes against the current approved expectation, so a newly reviewed expectation can be checked against historical behavior. Unapproved mismatches remain hypothesis evidence and do not become approved regression failures.

The packaged harness skill is exposed through `probeledger skill show`. The sample callable under `examples/` deliberately truncates decimal values for an end-to-end discovery and fix demonstration.
