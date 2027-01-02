# Declared observation scope and current native operation detection

Parent: `9245404ab397c232ed602058d22a90839e1c5bb4`.

This increment addresses a practical information gap: transport liveness is not business-operation correctness, and collecting unrelated sensors cannot establish a complete diagnosis. A prospectively declared local measurement roster bounds applicability without supplying the answer. It is optional library functionality, not a new default or incident-wide clear. Existing registered runtime collection remains read-only and authorization-bounded.

## Detection and architecture

- **Explicit applicability.** The new opt-in `observation_roster` declares service, source identity, source revision, target revision and measurement kind. Integer observations additionally bind the existing independently declared exact `required_probes` contract. Current admitted paid observations are analyzed under their own contracts; missing, corrupt, stale, wrong-identity, mixed or incomplete observations are not treated as negative evidence. The roster is not an external source authentication certificate or a complete incident hypothesis set. Its separately reported state is `OBSERVED_SCOPE_CLEAN`, `OBSERVED_SCOPE_FAULT`, or `OBSERVED_SCOPE_INCOMPLETE`. Even complete scope is not global assurance; no new recovery authority follows.
- **Budgeted measurement portfolio.** Select feasible portfolios of declared authorized modalities by coverage under actual caps and replan only after paid reads. A purchased measured binding can request its enclosing trace; unpaid payloads are never consulted. Legacy default, configured operation-only, unprofiled functional and diversified modes are retained separately.
- **Shared exact arithmetic.** A dependency-free bounded integer replay implementation supports minimum, maximum, distinct count, truncating signed quotient and remainder in addition to identity, sum, product and difference. It preserves signed int64 bounds, rejects zero divisors and the overflow domain, and does not infer arbitrary SQL equivalence. The registry uses the same exact semantics while maintaining its narrower original input/output limits. Native SQLite comparison and independently declared measured operand contracts are separately qualified.
- **Chronological direct evidence.** A genuinely quantified clear following an earlier measured positive on exactly the same source/service/revision/measurement profile makes the old positive historical, not a sustained recovery proof. Unrelated independent current measured roots can survive this transition without a complete cause or recovery plan. Tied, missing, stale, corrupt, future-delivered, differently bound and contradictory heads cannot authorize a supersession. Unqualified legacy flag semantics are not widened.
- **Governed native SQLite terminal profile.** An explicit server-owned `sqlite_operation_profile` on the existing registered runtime source exposes observed native terminal BUSY/LOCKED/FULL (and separately unclassified other terminal outcomes). A clean return establishes only a measured terminal invocation, not a semantic match or whole-database healthy result. Real SQLite connection lock and limited-page-capacity failures are observed through an existing authorized local read-only HTTP collector; no command or arbitrary database location can come from an incident request. Scope, trial identity, code, explicit source exception class and source revision are preserved. Workbench shows supported scoped symptoms without adding a recovery action or calibrated causal probability.
- **One incomplete-scope policy.** Recovery planning, adaptive certification and runtime actionability share the same pure `incomplete_scope_reasons` implementation for known incomplete scopes. This preserves old exact blocker codes and adds the declared roster and direct-transition restrictions. Independent local diagnostic evidence is not erased merely because a complete recovery plan is withheld.

## Qualification discipline

Independent populations were frozen before candidate scoring, and the disclosed loopback development workload uses actual ordinary local operations and separate health GETs. No hidden expected outcome is used by acquisition. Compare exact measured site results, source-specific scoped statuses, true/false positives, abstentions, realized costs and complete observation separately. There are no unrestricted claims about natural enterprise incidents, arbitrary targets, or software correctness. Inputs physically unavailable cannot be recovered through computation alone.

## Opt-in library use

Use the approved source/service names and exact revisions from the measurement contract. For example, if the source is already authorized and a local integer check is independently specified:

```python
observation_roster = {
    "timeseries_metrics": (
        ("settlement", "local-instrument", "v1", "target-rev-1", ("integer_operation",)),
    ),
    "resource_queue_metrics": (
        ("worker", "queue-instrument", "v1", "target-rev-1", ("queue_admission",)),
    ),
}
required_probes = {
    "timeseries_metrics": (("settlement", "net", "difference", (120, 25)),),
}
```

Pass both to `run_robust_adaptive_investigation` or `run_belief_state_investigation` along with the authorized metered menu, tariffs, time and caps. Inspect `report.evidence_summary["observation_roster_assessment"]` and the separate scoped status/coverage instead of converting it into a system-wide healthy claim. Declaration values are examples, not automatically registered sources or observed measurements. The legacy calls accept no roster and retain their previous behavior.

## Actual validation results

The independent 112-case loopback cohort used prospectively declared source and operation specifications, genuine ordinary local HTTP requests, bounded Queue.Full/recovery, real SQLite locks/retries, independently checked configuration and arithmetic, and deliberately missing or malformed evidence. All lanes used the same observation menu and fixed per-case caps. The new mode measures declared scope, not unrestricted system health.

| 112-case lane | Exact local fault sets | TP | FP | FN | Root F1 | Realized cost |
|---|---:|---:|---:|---:|---:|---:|
| Default (unchanged) | 32/112 | 0 | 0 | 120 | 0% | 112 |
| Previous functional cross-check | 44/112 | 35 | 0 | 85 | 45.16% | 877 |
| Previous diversified cross-check | 61/112 | 66 | 4 | 54 | 69.47% | 1106 |
| Fixed declared portfolio | 56/112 | 62 | 0 | 58 | 68.13% | 980 |
| New declared roster | 58/112 | 66 | 0 | 54 | 70.97% | 1044 |

The declared roster eliminates all four incorrect assignments while retaining the 66 true sites, reducing cost by 62 units and paid reads 614→492 against the prior diversified option. Strict exact local fault sets are three lower. The fixed declared portfolio costs fewer units than roster collection, but retrieves four fewer true sites. These are paired local results, not general superiority or universal accuracy. No global no-fault conclusion, whole-root completeness claim, complete certificate or recovery recommendation was emitted by the new roster mode. Independently checked declared-cell outcomes/references were correct 448/448 per runner (266 matches, 66 mismatches, 116 unobserved). There were 40 physically complete-available profiles before the budget; among those, exact sets were 34/40, TP50/FP0/FN6, F1 94.34%. Only 20/112 entire profiles were actually purchased and completed (16 fault, four locally clean); their exact sets were 20/20, a conditional observed-coverage subset, not broad accuracy. The other 92 profiles were not fully acquired, including 72 with missing or insufficient physical measurement. Of 58 exact sets overall, 32 were abstentions, not definitive whole-case results. Separate scope statuses were 38 local fault, four local clean, and 70 incomplete. Four latent arithmetic errors were correctly withheld because their recorder revision did not match the independently declared revision; newly recovered true sites offset that recall loss.

A separate developer-controlled 20-case actual wire workload (600 business spans, 100 separate green health GETs, known applicability) verifies 10/13 faulty local sets exactly, TP13/FP0/FN3 (F1 89.66%), 3/3 complete clean scopes and 7/7 incomplete-observation statuses; total140 units/80 reads. It matches the predeclared strongest fixed scoped comparator exactly, not a claimed gain over it. Earlier diversified baseline was 5/13 exact fault sets; current diversified recovers 10/13 after native contract improvements but cannot emit scoped clean. Default recovers 0/13; prior required-probe mode cannot accept the newly supported arithmetic operators. Current required-only mode attains 7/13 exact faults but has two raw incomplete clears, so it is not substituted for the declared-scope mode. See [actual development receipt](../../TITAN_DECLARED_ROSTER_WIRE_DEV.json).

New separate independent native integer qualification: 60/90→90/90; 15 actual clean matches and 15 actual conditional output mismatches recovered, all 60 invalid/missing/unavailable guards withheld, no causal certificates. Disclosed differential testing matched SQLite 206/206 signed division/remainder cases including range boundary handling.

New separate independent epoch56 qualification: exact local sets 8/56→16/56, TP32→40, FP16 unchanged, FN32→24, F1 57.14%→66.67%. Within the independently identified 16 unambiguous same-source cases, exact 8→16, TP16→24, FP0, FN8→0. Eight recovered sibling positives remain partial scoped findings with no recovery recommendation. Forty information-limited cases are unchanged; 16 existing legacy time/availability ambiguity recommendations remain, and are not claimed as qualified causal recovery.

The [sanitized independent receipt](../../TITAN_DECLARED_ROSTER_INDEPENDENT_RECEIPT.json) contains exact source and seal hashes, all matched metrics and separate evaluation populations. In disclosed historical replays the earlier default/functional/full policies retained 600/600 decision/root/cost parity; typed48 and competing24 retained exact legacy parity. The prior diversified120 result (48/120, F1 76.09%, zero false healthy) is retained but realized evidence cost increased 887→896 (+9 units, +6 reads) on two direct-transition cases collecting additional observations; this is a real cost regression, not an efficiency gain. Storage48/60, scoped composition48/48 and guard36 retained their prior results. The native governed runtime selected independent checks passed 52/52.

## Final exact-source regression qualification

- Linux non-native full selection: 6,215 passed, 785 subtests passed; the two known strict historical scikit-learn 1.8.0 numerical pin checks failed in the general environment (197.27 seconds). The entire five-method module passed under the explicit pinned environment (8.12 seconds). Nineteen new dedicated roster methods, added after full-suite collection, independently passed on the same frozen production source (0.24 seconds). Thus 6,236 applicable non-native methods passed across correct configurations, not a single all-green unpinned invocation. Windows-only tests are outside this Linux execution. Existing test cases remain intact; two files were extended with additional parametrizations.
- Exact native isolated PostgreSQL/Temporal selection: 91/91 passed (176.50 seconds). All independent candidate source SHA-256 identities match the final staged source. Ruff correctness checks, compilation, six import contracts, zero static import cycles (1,646 modules and 4,482 edges), unchanged 67 migrations/single head, medium-high Bandit, and tracked secret checks passed. No frontend, migration, dependency lock, new branch, production deployment or scheduled execution change. No live browser rerun is claimed for unchanged frontend files.
