# OpsBlaze backend recovery — Round 6

Qualified base: `311e40ec618b38f498c5e1a4a58e91e27ee2d3cc`. Six concurrent Astra 6.2 Ultra workstreams ran after the requested Astra 6.3 launch was rejected by the account.

## Measured result, scope and limitations

| Workstream | Matched measurement | Scope |
|---|---|---|
| Task capacity | 24 → 1 retained queue payloads under 24 cancellations; 6 MiB → 256 KiB; zero stopped bodies executed | Ordinary controlled local thread-pool workload, not process RSS or task throughput |
| API read projection | 512 historical rows: 55.45 → 18.10 ms median; 5,704,202 → 157,589 peak Python bytes; 1029 → 1 ORM loads, SQL count 5 → 5 | Direct actual handler with SQLite; original values and selection order preserved in 0/3/129/512 cases; empty case slightly slower |
| Atomic journal | 3 → 1 commits; 25.121 → 12.411 ms median batch insertion (all 12 paired repeats improved); late conflict leaves 2 → 0 rows; exact 10,650 bytes and 18 spans retained | Existing three local archived trace records, no new acquisition. Single insert median 27.09 ms vs 25.12 ms, read neutral |
| Anomaly metric integrity | 46/66 → 66/66 matched contract controls; 54 existing controls retained. 254,914-point engineering stress vector VUS-PR 5.630 → 0.307 s (same 0.2495 and buffer hash) | Reject missing/misaligned score populations; no NAB accuracy claim |
| Forecast origin | 0/234 → 234/234 correct target alignment; Brier 0.275799 → 0.224893 (~18.46% lower), dense legacy output preserved | Matched ordinal-gap replay of 544 existing local gateway calls, not regular time-series/fresh field accuracy |
| Causal ambiguity | 22/22 unresolved latency incidences explained by observed request-aligned components, residual necessary for observed breach; prior 24/24 candidate sets and 14/24 decisive unchanged | Offline research only; does not establish causal fault or new production authority |

Five backend files and five regression files. Integrated local run: 143 passed. Additional worker-scoped anomaly regression 120/120 and forecast 13/13 (overlapping with integrated test counts). The sixth research artifact is not imported or enabled.

No production trace-source registration, external activation, authorization change, or production-grade certification. Hosted CI is separate. Archive contains exact local receipts and research-only source; negative and neutral measurements retained.
