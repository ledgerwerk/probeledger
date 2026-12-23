# Storage layout and lifecycle

ProbeLedger joins the nearest canonical Ledgercore schema-3 project. It reads and writes the existing `.ledger/ledger.toml` manifest through Ledgercore and preserves registrations for other tools. It does not create a second manifest beside an existing project.

## Mounts

The ProbeLedger registration declares:

- `data`: persistent external storage with root `../ledger` relative to the project root.
- `indexes`: cache storage resolved by Ledgercore beneath the platform cache root.

The resolved external data mount is project-isolated beneath:

```text
<resolved external root>/probeledger/<project UUID>/data
```

Ledgercore resolves the cache mount, including ledger, project, checkout, and mount identity. ProbeLedger does not calculate assumed sibling-ledger paths in application code. Use `probeledger storage where` to see the actual resolved manifest, project config, data mount, and cache mount.

The project-local config is `.ledger/probeledger/config.toml`. A schema-3 local mount overlay, when needed, is `.ledger/ledger.local.toml` and is written by Ledgercore. `probeledger storage set data PATH --scope local` sets a checkout-local override. It changes resolution only. It does not move, merge, or copy data from the previous mount.

## Initialization and diagnostics

`probeledger init` is explicit. It creates or validates the schema-3 manifest registration, config binding, and storage ownership markers. Existing compatible registrations are left in place. Incompatible manifests and ownership markers fail without automatic migration.

`status`, `doctor`, and `storage where` are read-only. They never initialize missing bindings, repair markers, create index files, or silently fall back to repository-local data. If a data-root override is used, initialize the resolved binding explicitly before record commands.

## Durable records

Versioned JSON records live in the resolved data mount. Target revisions, activation events, cases, expectations, reviews, sessions, observations, and findings are immutable create-only records. Lifecycle state is derived from append-only events. Atomic Ledgercore writes and short file locks protect record creation and batch deduplication. No data lock is held while a target is executing.

The cache mount is registered for rebuildable indexes, but the MVP stores authoritative records only in the data mount and does not yet materialize index data. ProbeLedger does not automatically delete, rewrite, migrate, or merge durable records. Unknown future record schemas fail clearly.
