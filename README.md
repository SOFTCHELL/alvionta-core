# ALVIONTA Core

[![Tests](https://github.com/SOFTCHELL/alvionta-core/actions/workflows/ci.yml/badge.svg)](https://github.com/SOFTCHELL/alvionta-core/actions/workflows/ci.yml)

**A lightweight safety layer for agent workflows: reserve cost, require human approval, and recover without blindly replaying paid work.**

Python 3.10+ · SQLite · Apache-2.0 · zero runtime dependencies

When a worker crashes after sending a billable AI request, the remote service may have already processed it. Replaying that request can duplicate charges or actions. ALVIONTA Core persists task ownership and reservations, and stops new dispatch when a paid outcome is uncertain. A trusted operator reconciles the outcome with independent evidence.

This is a standalone, early developer preview extracted and reimplemented from ALVIONTA's scheduling policies, not the private video studio or a hosted agent service. Includes explicit, opt-in text adapters for OpenAI, Claude, DeepSeek and local Ollama, with offline tests; live providers have not yet been validated.

## Try it in under a minute

[Interactive offline browser demo](https://softchell.github.io/alvionta-core/) (when the GitHub Pages deployment is enabled).

```sh
git clone https://github.com/SOFTCHELL/alvionta-core.git
cd alvionta-core
python -m alvionta_core demo
```

No API key or external service is needed. The demo shows three snapshots:

| Step | Outcome |
| --- | --- |
| Before approval | Paid task waits; no budget reserved |
| Worker lease expires | Paid task enters `needs_review`; further dispatch stops |
| Manual reconciliation | Verified mock outcome is recorded; downstream work resumes |

The demo simulates the provider result; it does not send requests or demonstrate real billing savings.

Install from the checkout with `python -m pip install .`; the installed command is `alvionta-core demo`. PyPI distribution is not yet published; a manual [trusted-publishing workflow](docs/PUBLISHING.md) is prepared.

## Use it in Python

```python
from alvionta_core import Queue, TaskSpec

queue = Queue("workflow.sqlite")
run = queue.create_run([
    TaskSpec("prepare"),
    TaskSpec("review", deps=("prepare",), reserve=5, requires_approval=True),
    TaskSpec("package", deps=("review",)),
], budget=5)

job = queue.claim(run)
queue.finish(job, {"draft": "Example material"})
assert queue.claim(run) is None

# In a real application, show this to an authenticated, trusted operator.
context = queue.approval_context(run, "review")
# Explicit mock approval for this example only:
queue.decide_approval(run, "review", approved=True)

while job := queue.claim(run):
    # Mock worker; use a vetted provider adapter for actual external work.
    queue.finish(job, {"stage": job.key, "inputs": job.inputs})

print(queue.snapshot(run))
print(queue.events(run))
```

## What it does

- Validates the dependency graph and atomically claims ready tasks.
- Reserves integer cost units before work starts; no automatic paid-task retry.
- Uses per-attempt lease tokens to reject stale completions.
- Supports safe, repeatable local-task retries, pause/resume, explicit task approval and paid-outcome reconciliation.
- Persists a transition journal without task payloads, results or lease tokens.
- Atomically admits an external dispatch only once per reserved task; no automatic model fallback.
- Explains pending work: dependencies, failed immediate dependency, approval, budget, pause or unresolved review.

## Model adapters (v0.3)

Try the mock model workflow without an API key:

```sh
python -m examples.model_workflow
```

Explicit routes support OpenAI Responses, Anthropic Claude Messages, DeepSeek Chat Completions and localhost Ollama. They use positive reservations, one-shot dispatch admission and no hidden retries. Live calls require explicit opt-in and caller credentials. See [provider usage and safety limits](docs/PROVIDERS.md).

## Local web dashboard

```sh
python -m alvionta_core monitor --demo
# Or monitor an existing local v0.3 run:
python -m alvionta_core monitor workflow.sqlite RUN_ID
```

Open http://127.0.0.1:8765/ while the monitor runs. A read-only, local-only view shows reservations, tasks, dispatch reasons and recent events, without sending data to a hosted service or displaying prompts, results and lease tokens. Press Ctrl+C to stop.

## Local monitoring and verification

```sh
python -m alvionta_core status workflow.sqlite RUN_ID
python -m alvionta_core events workflow.sqlite RUN_ID --after 0 --limit 100
python -m unittest discover -s tests -v
python -m benchmarks.concurrency --tasks 100 --workers 8 --budget 70
```

The CLI is local; opening an older queue may migrate it and status may recover expired leases. The benchmark uses simulated reservations, not actual AI cost. Tests include concurrent claims, approval races, migration from v0.1, stale tokens and abrupt worker-process termination.

Read [operational limits and upgrade notes](docs/OPERATIONS.md), the [roadmap](ROADMAP.md), and [contribution guide](CONTRIBUTING.md). A useful first contribution is a reproducible failure case or an integration example for an existing agent framework.

## Scope

For cooperating workers on a trusted host with a local database. Not a distributed execution engine, hard provider billing cap, external exactly-once guarantee, or authentication/authorization layer. Never expose its methods or database to untrusted clients. Use separate provider-side limits. Read [adapter safety limits](docs/PROVIDERS.md) before opting into live requests. In-flight external work cannot be cancelled by a pause or lease expiry.

No affiliation with OpenAI or any external model provider is implied.
