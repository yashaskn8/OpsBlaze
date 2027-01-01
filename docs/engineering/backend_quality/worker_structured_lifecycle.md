# Structured worker lifetimes and cancellation

## Dispatcher orphaned sibling
Actual backend import and controlled in-process local RPC substitution at main 18d15b7 established the failure: one already claimed item independently raises asyncio.CancelledError while a second delivery is still waiting. Both batch branches used asyncio.gather without exception return. The first cancellation made the parent batch return/raise before the sibling finished, orphaning the sibling relative to process and database-pool lifetime. In the batch-ack branch even the subsequently successful sibling received no acknowledgment because the parent had already skipped the final CAS. The cancelled claim must not be acknowledged, but its cancellation is not proof that all independent claims failed.

The minimal fix replaces the two gather fan-outs with structured asyncio.TaskGroup. An individually cancelled child remains leased for durable retry and does not abort independent siblings; the batch waits before returning and acknowledges only successful completed deliveries. Caller cancellation is still propagated after group children are cancelled/joined. Existing database claim domains, lease timing, unique workflow IDs, per-incident ordering, CAS attempt/tenant checks, approved typed payloads, deadlines and concurrency cap are unchanged. No effect is authorized by this change.

Reproduction: old parent already done while sibling still held and after release ACK none; fixed parent pending before release, returns claimed count two and ACKs only the actually completed sibling. Actual local SQLite control also checks both normal batched and per-intent ACK paths, persisted cancelled claim attempt remains one and undelivered, completed sibling acknowledged. Parent cancellation drains both and leaves both unacknowledged; ordinary cap preserved.

## Incident worker cleanup
Actual backend main controlled with fake local worker, heartbeat and signal callbacks:
- Shutdown task failure previously raised before heartbeat cancellation, leaving the presence reporter active and signal handlers installed.
- Caller cancellation while waiting for the separately started graceful shutdown task was swallowed by suppress(CancelledError), producing normal return even though the caller requested cancellation.

The correction tracks only successfully registered handlers, disarms stale callbacks and removes those handlers before asynchronous cleanup, distinguishes child-task cancellation (returned exception) from caller cancellation (propagated by gather), and always cancels/joins heartbeat. Ordinary cleanup failure after a primary worker failure does not mask the original; the diagnostic records only its exception class. Shutdown failure still surfaces when no primary failure exists. Repeated signals create at most one graceful shutdown task. Windows-style unsupported signal registration remains tolerated. No Temporal service or real OS signal was used in the reproduced controls.

## Qualification boundary
70 actual local tests passed (13 added, 57 inherited dispatcher/fencing/identity/timing/worker controls), using isolated source and in-memory SQLite, fake local Temporal delivery and fake signals. Actual production behavior in a running remote worker or native PostgreSQL/Temporal cluster was not exercised by these local controls; existing integration qualification remains separate.

## Independent matched qualification (W6)
Dispatcher 8/12→12/12 full control invariants, with four independently cancelled child scenarios corrected across batched/fallback and queued cases; normal delivery, caller cancellation, timeout/exception deferral, cap and no claim controls preserved. Fixture SHA `398e4391ce3d15604f58730e303a31dea013129ca3eee5f2a94ec3613569a63b`; result SHA `986ed17765d4aff27c0bf429e60941f48854f5f4993aa9ae16703e46cf4ad6af`.

Incident worker 0/9→9/9 complete lifecycle invariant. Every incumbent case omitted handler removal; the more consequential disclosed cases additionally had a heartbeat left active or a swallowed external cancellation/primary failure. The aggregate 0/9 does not mean every incumbent run leaked a live heartbeat. Fixture SHA `885fea96963ae9eab25106efe80fbd4f1a75497d6f1ee9cce3fcad8edb82bb11`; result SHA `174bd0693bf228f1bc641502f2cf350a8f2510a5f8696effb077dc7a2081a505`.

Source hashes: dispatcher `18236d596b64d1644156dbcb0733a3f3c22a5860269d193429b374965de51fd1`; incident worker `7553090cf8b3e83707f6d4f653e5d08934f886f3c9ad2a63bbe582ce964886e9`. Independent evaluator confirmed the exact pinned source identities. These are local deterministic correctness/failure-mode controls, not field availability measurements.
