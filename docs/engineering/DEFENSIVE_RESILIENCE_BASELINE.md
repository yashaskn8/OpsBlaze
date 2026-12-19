# Defensive resilience baseline

Source reviewed: [`1be507bbb9c8742487737c1c47f20b90cfb3989d`](https://github.com/yashaskn8/OpsBlaze/commit/1be507bbb9c8742487737c1c47f20b90cfb3989d). This is an initial engineering baseline, not a penetration test, independent benchmark, compliance assessment, or production sign-off.

## Controls and evidence

| Area | Evidence and boundary |
| --- | --- |
| Identity and isolation | FastAPI authorization dependencies and PostgreSQL row-level isolation are covered by repository regressions and the native PostgreSQL CI job. A real organization IdP, independent reviewer, and operational revocation exercise are still required by G1. |
| API admission | The request middleware bounds body size and receive time. Incident admission has a tenant quota. The disposable in-process ASGI/SQLite capacity profile admitted 12 incidents, rejected four further concurrent admissions with HTTP 429 and a retry interval, and preserved idempotent replay. It made no network requests. It does not measure edge traffic, distributed quotas, PostgreSQL queue saturation, or production SLOs. |
| Telemetry and diagnosis | The pipeline accepts runtime observations and trace references. The reliability changes accompanying this record distinguish unusable or missing evidence from normal evidence and prevent invalid trace fields from creating false dependencies. A ranked suspect is not confirmation of an incident. Healthy-system false alarms and calibrated abstention need separate qualification. |
| Recovery | The Community release is simulator-only for effects; live policy promotion remains disabled. Native Temporal and PostgreSQL evidence covers simulation, replay, migrations and restore, not provider failover or independently witnessed external recovery. |
| Build and supply chain | Existing CI runs Python/npm dependency audits, Bandit, CodeQL, migration and tracked-secret checks, frontend checks, and attested Community packaging. The reviewed CI workflow defaults to read-only repository contents and grants additional scoped permissions to analysis or attestation jobs. Passing scans are not a proof that no vulnerabilities exist. |

## Verified results on the reviewed source

- [Release CI](https://github.com/yashaskn8/OpsBlaze/actions/runs/50478555228): 1,773 tests passed in the Python quality job (84.99% coverage); 196 passed in the security regression selection; 59 passed in the native PostgreSQL job; 62 frontend contract tests passed. The dependency audits, CodeQL, and package/install jobs passed. Counts are per job and may overlap.
- [Native simulator qualification](https://github.com/yashaskn8/OpsBlaze/actions/runs/50478555171) and [offline RCA qualification](https://github.com/yashaskn8/OpsBlaze/actions/runs/50478555214) passed. Neither closes a production gate.
- [Paired Train Ticket diagnostic evaluation](https://github.com/yashaskn8/OpsBlaze/actions/runs/50478555201): both arms ranked 90/90 cases. Rounded service top-1 was 0.83 / 0.84 and service top-3 was 0.93 / 0.97 (baseline / candidate). Evaluator logs recorded about 98 / 326 seconds of total ranking time. These results are scoped to that comparison and do not measure the changes accompanying this record, healthy controls, or cyber-threat recall.
- Local read-only baseline: Bandit reported no medium/high findings, the repository secret check passed across 603 tracked paths, and 14 focused release/capacity checks passed. No vulnerability is classified as confirmed from this initial review.

## Open qualification work

1. Measure small, bounded legitimate bursts and steady saturation with native PostgreSQL/Temporal, checking that authorized reads remain usable and overflow is explicit; keep internet-scale traffic management upstream, out of OpsBlaze.
2. Expand deterministic telemetry provenance and healthy/unknown/fault controls with separate development and sealed evaluation datasets. Correlate a stack frame to an exact deployment revision before presenting a source hypothesis; do not equate correlation with causation.
3. Qualify start/rollback/recovery and evidence retention with an independent reviewer and approved test infrastructure. The [release boundary](../../OPSBLAZE_FINAL_RELEASE_BOUNDARY.md) keeps G1–G6 and manual accessibility sign-off separate from CI.
4. The proposed 1,000-scenario independent suite, production SLOs, banking compliance, distributed traffic defense and cross-host recovery remain unverified. Do not promote or enable external effects on this evidence.

## Bounded body intake

The API admits up to 32 concurrent request-body reads per worker, subject to
the existing byte, frame, and deadline limits. An excess body-bearing write
receives HTTP 503 with `Retry-After: 1` without application dispatch. Read
requests do not consume these slots, and receiving a complete body, timeout,
disconnect, or task cancellation releases the slot. The existing tenant
incident quota remains separate and still returns HTTP 429 when applicable.

This is a process-local limit on reading request bodies, not a distributed
quota, a cap on downstream handler concurrency, or an internet-edge control.
Use the native capacity qualification to establish an operational limit for
the deployment; the default is not a production capacity claim.

## Optional runtime source location

For an authorized `runtime_diagnostics` source, operators can pin one known
frame with `source_location` in the target registry:

```json
{
  "repository": "example-org/checkout",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "path": "checkout/db.py",
  "line": 42,
  "function": "check_schema"
}
```

The diagnostic payload can report the same fields as `source_frame`. A
matching receipt gets an advisory source link in the incident's evidence
details. It is not a source-code finding or recovery authorization. A
mismatched, missing, or oversized frame produces no link. Changing the
registration hides an older link without rewriting its evidence receipt. OpsBlaze does not
fetch the repository or prove that the reported source line caused the fault.

## Dependency and trace evidence

The causal engine accepts directed edges only between distinct, nonempty
normalized service names. Numeric or missing endpoints do not become services.
A trace's error count can strengthen a local diagnosis only when the same
snapshot identifies the edge, its key identifies exactly one edge, and its
integer error count is positive and no greater than its call count. Invalid
statistics do not erase a valid topology edge or independent health evidence.
Topology does not establish confirmed downstream impact or authorize recovery.

The investigation workbench can list potential dependents of a recommended
target. It uses the latest assessment step's fresh dependency registry receipt
only when it matches the current target configuration. The API includes the
receipt ID and independently verified health observation IDs where available.
The operator view keeps healthy, degraded, unreachable, and unverified
dependents distinct. It does not predict failure propagation, confirm that
observed degradation was caused by the target, or authorize any action.
