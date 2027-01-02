# Operational contract

## Reservations and uncertain outcomes

A reservation is an integer supplied by the caller, in consistent units selected by the application. It is booked atomically when a task is claimed, never automatically refunded, and does not enforce real provider billing, token usage, or cost. Use a positive reservation for every billable or non-idempotent external task and separate provider-side caps where available. Free side effects also need a positive reservation if they cannot safely be replayed.

A local task may retry only if it is safe to repeat. An expired or failed paid task enters `needs_review` and blocks new claims for that run. This does not stop workers that already hold a claim. `resolve_review` records a terminal outcome and never requeues or refunds a paid task. Before calling it, independently verify the external outcome and ensure the old worker is no longer able to act. Never infer that a request failed simply because no response was recorded.

## Manual approval

Set `TaskSpec(..., requires_approval=True)` explicitly. Once all dependencies are done, `approval_context` returns the payload and dependency results to a trusted reviewer. Keep this information private. `decide_approval` approves or terminally rejects the task; a trusted application must authenticate the human and enforce its own access policy. Approval is once per task, not per safe local retry. It does not override pause, review, dependencies, or budget. Approval is not an access control boundary.

## Leases and concurrency

Use a local file-backed database accessible only to trusted cooperating workers. Renew leases before expiry and verify eligibility before starting an external action. A lease fences database completion; it cannot fence an external service. An old worker may still execute remotely, so design your integration for provider idempotency where supported. Pause prevents new claims, not in-flight work. Clock values must come from the same trustworthy time reference; large clock adjustments can affect leases. Keep transactions short. Network filesystems, distributed workers, malicious processes and hostile SQLite files are out of scope.

### Crash recovery (v0.3.1)

Local replay-safe tasks can be reclaimed at lease expiry, up to their
configured attempt limit. The next claim uses a new ownership token; stale
heartbeats and completions must fail. Dependents remain blocked until the
recovered task completes; exhausted attempts leave the task failed.
A paid claim (including one with a recorded dispatch admission) instead
requires explicit outcome review and retains its reservation.

The regression suite exercises abrupt worker exits and competing claimants
against temporary SQLite databases with a deterministic clock. All work is
synthetic: no external provider is contacted and no real charges are measured.
The v0.3.1 patch changes tests and documentation only; it adds no schema migration.
Follow the same stop-workers and backup guidance when upgrading.

## Journal and monitoring

`events(run_id, after=0, limit=100)` returns metadata ordered by increasing database event ID. Use the last ID for pagination. It records run creation, claims, terminal/retry outcomes, lease expiry, manual decisions, pause and resume. Heartbeats are intentionally not journaled. Task keys are included: use opaque/non-sensitive identifiers. Payloads, results, lease tokens and credentials are excluded from the journal but some task data exists in the database. The journal is not tamper-proof and does not establish reviewer identity. Back up the database, rotate operational data according to your own retention policy, and avoid production data in public bug reports.

The snapshot returns dispatch reasons for pending tasks; a direct dependency's failure is reported when visible, not propagated transitively. The CLI status command may recover expired tasks, like the Python snapshot. It is not a read-only SQLite client.

## Upgrade v0.1 to v0.2

Stop all v0.1 workers, take a consistent SQLite backup, and then open the database using v0.2. The migration adds a task approval column and an events table in a single transaction; existing tasks default to not requiring approval. Existing runs get a `journal_started` marker: old history is not reconstructed. Do not run mixed versions, downgrade against the upgraded database, or restore an old backup while another worker may still process tasks. Test upgrades using a disposable copy. v0.2 remains a developer preview; API and schema stability are not yet guaranteed.

## Upgrade v0.2 to v0.3

Stop all old workers and back up the database. The schema adds a one-shot dispatch marker. A paid task with any prior claim is conservatively marked as already dispatched during migration (the historic external outcome is unknown); this is not evidence that a provider was called. Old and new workers must not share an upgraded database. The local dashboard reads only already-upgraded v0.3 databases and does not recover expired leases.

## External providers

See [model adapters and safety limits](PROVIDERS.md). Positive reservations are required for all adapter dispatch. A recorded dispatch marker is a local admission event, not proof of actual network delivery. Built-in model routing is explicit, with no automatic fallback or retry. Use a trusted operator and separate provider-side limits.
