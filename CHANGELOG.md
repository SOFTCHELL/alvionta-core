# Changelog

## 0.3.1
- Add a real subprocess exit regression for local-task recovery, lease fencing,
  and zero reservations (thanks @cz-sovv, PR #9).
- Cover competing recovery workers, stale heartbeats/completions, retry
  exhaustion, dependency gating, and crashes after paid dispatch admission.
- Clarify crash recovery and the scope of offline verification.
- Test and documentation patch; scheduler/provider logic and schema are unchanged.

## 0.3.0
- Provider-neutral text adapters for OpenAI Responses, Anthropic Claude Messages,
  DeepSeek Chat Completions, localhost Ollama, and the offline mock.
- Atomic dispatch marker, with conservative v0.2 migration.
- No automatic provider retries, redirects, or fallback.
- Read-only, loopback-only web monitor with synthetic demo.
- Manual PyPI trusted-publishing workflow; actual registry setup pending.
- Offline protocol and safety tests, including concurrent dispatch and local HTTP.


## 0.2.0
- Explicit task approval and a trusted reviewer context.
- Durable, paginated local transition journal.
- Metadata-only status with dispatch reasons and remaining reservations.
- CLI with deterministic offline recovery demonstration.
- Transactional migration for existing v0.1 databases.
- Tests for worker termination, approval races, migration and journal privacy.
- Simulated contention benchmark and operational documentation.

## 0.1.0
- Initial developer preview with dependency-aware scheduling, reservations,
  lease fencing, local retries, paid-outcome review and pause/resume.
