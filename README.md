# ALVIONTA Core

A small, provider-neutral Python scheduler for dependency-aware AI agent workflows, with explicit cost reservations and fail-closed recovery for paid tasks.

Extracted as a standalone adaptation of scheduling rules used in the ALVIONTA automation project. This is an initial developer preview, not the full ALVIONTA Studio. No video assets, studio configuration, private integration code, credentials, or live provider connections are included.

## Why

A multi-step agent workflow may contain local work and billable API calls. An interrupted local computation can often be retried; an interrupted paid request may have succeeded remotely. Retrying blindly can cause duplicate charges or actions. ALVIONTA Core treats these cases differently.

- Dependency graph validation (missing keys and cycles rejected).
- Transactional task claims with SQLite, per-attempt ownership tokens and leases.
- Integer cost reservations with a per-run budget; a paid task is never automatically replayed.
- Local tasks may retry within a configured attempt limit.
- An expired or failed paid task enters `needs_review`; an authorized caller must reconcile it before further dispatch.
- Pause/resume and a metadata-only status snapshot.
- Python 3.10+, standard library only; no network or provider credentials required.

## Quickstart

From a checkout:

```sh
python -m examples.demo
python -m unittest discover -s tests -v
```

```python
from alvionta_core import Queue, TaskSpec

queue = Queue("workflow.sqlite")
run = queue.create_run([
    TaskSpec("draft", reserve=5),  # caller-defined integer cost units
    TaskSpec("review", deps=("draft",), reserve=3),
    TaskSpec("package", deps=("review",)),
], budget=8)

while job := queue.claim(run):
    # Replace this mock result with an authorized worker/provider adapter.
    # Renew the lease before it expires for long-running operations.
    queue.finish(job, {"stage": job.key, "inputs": job.inputs})

print(queue.snapshot(run))
```

## Operational boundaries

Cost units are estimates/reservations, not an external billing cap. A reservation is not automatically refunded, even after an uncertain outcome. Use separate provider-side limits where available. Choose reserve > 0 for any externally billable/non-idempotent work. Local retries are intended only for operations safe to repeat. A lease token fences database completion, not external side effects. Workers must not start external work after expiry. Review reconciliation requires a trusted operator with independent evidence. Access control, secrets, provider routing, distributed execution, and immutable audit logs are outside this initial scope; do not expose the database or methods to untrusted callers. Keep input and output JSON free of sensitive information unless operating within a suitably protected local deployment.

## Roadmap

- Explicit durable attempt and reconciliation journal.
- Provider-agnostic adapters and independently enforceable request budgets.
- Typed agent interfaces and repeatable workflow evaluation.
- Automated PR review, issue triage, regression/security testing and release workflows.

Contributions and reproducible bug reports are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

Apache License 2.0. No affiliation with OpenAI or any external model provider is implied.
