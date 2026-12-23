# Security and trust boundary

ProbeLedger runs user-registered Python callables. The subprocess runner bounds normal execution time and captured stdout/stderr, uses an argv-based shell-free launch, validates JSON input/output, and records execution provenance. These controls improve reliability. They do not make target code safe to run.

## Trusted targets only

A target can execute arbitrary Python with the operating-system permissions of the ProbeLedger process. It can read or change accessible files, use the network, start other processes, inspect environment variables, and consume resources before timeout cleanup. There is no filesystem, network, credential, syscall, or resource sandbox. Register only code the user trusts. Do not execute code from untrusted repositories, uploaded inputs, or agent-generated source without review.

The target's configured interpreter and project-relative working directory are part of an immutable target revision. Target import happens only in the worker subprocess during execution. Read-only commands do not import the target. No shell is used by the runner to build its worker command, but trusted target code can itself invoke a shell.

## Inputs, outputs, and provenance

Case inputs and expectations are typed JSON, not executable expressions. Duplicate JSON object keys, non-finite numbers, excessive record size, and invalid schema are rejected. Worker requests use a versioned protocol and separate request/result files in a temporary directory. Captured stdout and stderr are bounded and stored with observations; avoid printing secrets from target code because those logs become durable evidence.

Timeouts terminate the worker process group where supported. Ctrl-C terminates the worker before marking the run interrupted. On platforms without process-group support, cleanup is limited to the child process. Git provenance is best-effort and records unknown state when it cannot be observed. Dirty source fingerprints are not a security or reproducibility guarantee.

## Storage and review authority

Durable records are stored outside the source checkout by default. Ledgercore resolves ownership and project isolation. ProbeLedger rejects symlinked manifest, config, and record paths in the paths it validates, and uses atomic create-only writes under short file locks. Storage markers are not an encryption or access-control system. Protect the external ledger directory with operating-system permissions and backups appropriate to the data.

Review commands require an explicit reviewer name and rationale, and review events are append-only. The name is recorded as supplied; ProbeLedger does not authenticate a person or prove that an approval was human. The packaged skill directs agents not to approve their own hypotheses and to use only an identity explicitly supplied by a human reviewer.

## Network and provider behavior

Normal CLI workflows do not call an LLM provider or require network access. Package installation may require access to a package index unless dependencies are already available. Git provenance reads local repository state only.
