# User workflow

ProbeLedger supports a human-led, bounded exploratory-testing loop. It has no hidden oracle generation and no target-import side effects during read commands.

## 1. Initialize and inspect

Start with `probeledger status` or `probeledger doctor`. Initialize only after an explicit request:

```bash
probeledger --root /path/to/project init
probeledger --root /path/to/project target add converter --callable package.module:convert
```

A target is a trusted Python `module:qualified_name` callable with a configured interpreter, project-relative working directory, timeout, comparator default, and active immutable revision. `target revise` creates and activates a new revision. Execution configuration changes never rewrite an existing revision.

## 2. Bound a session and read context

Declare categories from known policy boundaries. A category's status is a manually reviewed state, not inferred completeness. Start a bounded session and inspect context:

```bash
probeledger session start converter --purpose 'Probe documented boundaries' --budget 20
probeledger explore next converter --limit 10 --session SESSION_ID
```

Use the ranked suggestions and recent evidence to choose a new boundary or a mismatch neighborhood. Deferred and not-applicable categories are not presented as next probes. A session remains open across process restarts until explicitly finished.

## 3. Deduplicate inputs and reason about expectations

Use `case lookup` before costly reasoning. Inputs are exact JSON values, preserving type, whitespace, and Unicode. Add cases with rationale and category links, one at a time or through a preflighted batch.

Propose an expectation before execution. Use `documented`, `reference`, or `human` only when supported by a source or decision. `llm_hypothesis` can be recorded but is not a reviewed oracle. For ambiguous policy, store an unresolved expectation and reason instead of guessing. A resolved expectation includes an explicit comparator. Approval is a separate append-only review event with an explicit reviewer identity and reason.

When a target revision changes, propose expectations tied to the new revision. Existing expectations and observations remain intact. Do not copy an old oracle to a new revision without confirming the policy still applies.

## 4. Run and classify evidence

`probeledger run --target TARGET --pending` executes registered cases with current expectations for the active revision. The run intent is stored before the first subprocess starts. Every result, including timeout, import error, unsupported output, and mismatch, is stored as an observation. A rerun creates new observations instead of replacing old ones.

A match is not proof of correctness. A mismatch can be a target defect, a false expectation, or unspecified policy. Investigate the implementation and policy independently. Add adjacent probes to see whether the mismatch is isolated. The subprocess boundary is for bounded execution, not containment of untrusted code.

## 5. Review findings and evaluate fixes

Create a finding from a mismatch as a suspected discrepancy. It remains suspected until reviewed. Finding reviews are append-only and support confirm, reject, duplicate, resolve, and reopen transitions. A finding must be confirmed before it can be resolved.

`coverage report` separates reviewed expectations, unresolved expectations, current matches/mismatches, infrastructure failures, stale evidence, and declared category progress. Category coverage is not code coverage or proof of completeness.

`regression TARGET` uses approved expectations for the active revision. It compares current observations and prior actual outputs under the current approved oracle. A transition from match to mismatch is a regression. A transition from mismatch to match is a possible fix. Unapproved current mismatches are hypothesis-only and do not fail regression checks.

## 6. Export and stop

`export TARGET --format json` includes only current-revision resolved expectations without active conflicts whose latest review is approval. It excludes unresolved and hypothesis-only expectations.

Finish sessions with a reason when exploration stops. Report new unique inputs, duplicates, category gaps, reviewed findings, unresolved questions, infrastructure failures, and next recommended probes. Stop at the session budget, on a blocking policy question, or when the user asks.
