# Public roadmap

This is a proposed sequence, not a commitment to a delivery date.

| Stage | Deliverable | Acceptance criteria |
| --- | --- | --- |
| v0.2 | Approval, transition journal, inspect CLI, local benchmark | Regression suite, migration and worker-crash test, free offline demo |
| v0.3 (shipped preview) | Typed adapters: OpenAI, Claude, DeepSeek, Ollama; one-shot dispatch; local dashboard; PyPI workflow | Offline protocol, timeout and concurrency tests; opt-in live calls; no hidden retries; PyPI account setup pending |
| v0.4 | Multi-run history, improved cost attribution and provider validation | Privacy-preserving monitoring; measured token usage and live tests with explicit maintainer consent |
| v0.5 | Interoperability examples (OpenAI Agents SDK, local models, LangGraph) | Independent end-to-end examples; no dependence on private ALVIONTA |
| v0.6 | Maintainer automation | CI regression and packaging tests; optional Codex PR review with human review and minimal permissions |

## How to help

Try the offline demo, run the contention benchmark on your machine, or open an issue about a real failure mode. Report OS, Python version, workload, and a minimal synthetic reproduction. We welcome independently reproducible feedback instead of vanity metrics.

Framework integrations are proposals. Bundled provider adapters are tested offline, not yet verified against live APIs or endorsed by upstream maintainers.
