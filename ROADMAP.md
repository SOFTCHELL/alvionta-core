# Public roadmap

This is a proposed sequence, not a commitment to a delivery date.

| Stage | Deliverable | Acceptance criteria |
| --- | --- | --- |
| v0.2 | Approval, transition journal, inspect CLI, local benchmark | Regression suite, migration and worker-crash test, free offline demo |
| v0.3 | Provider-neutral adapter interface and OpenAI example | Mock timeout/ambiguous outcome tests; no hidden retries; optional dependencies; opt-in network calls |
| v0.4 | Local monitoring UI and run history | Show reasons for blocked tasks, do not expose private inputs by default, localhost only |
| v0.5 | Interoperability examples (OpenAI Agents SDK, local models, LangGraph) | Independent end-to-end examples; no dependence on private ALVIONTA |
| v0.6 | Maintainer automation | CI regression and packaging tests; optional Codex PR review with human review and minimal permissions |

## How to help

Try the offline demo, run the contention benchmark on your machine, or open an issue about a real failure mode. Report OS, Python version, workload, and a minimal synthetic reproduction. We welcome independently reproducible feedback instead of vanity metrics.

Potential integrations are proposals; they are not shipped or endorsed by their upstream maintainers.
