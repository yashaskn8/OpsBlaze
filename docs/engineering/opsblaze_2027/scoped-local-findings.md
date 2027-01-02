# What can an incomplete incident report prove?

Use `analyze_operational_evidence(receipts, now=clock, include_compositional_findings=True)`.
Its additive output is in `report.evidence_summary["compositional_findings"]`. This is an opt-in, read-only evidence contract. A local statement never grants repair authority.

| Output | Meaning | Not established |
| --- | --- | --- |
| `local_observations` | A fresh, typed collector reported a specific state on a named service. Citations identify the corresponding observations. | Independent authentication or truth of the sensor. |
| `supported_local_findings` | An observed local effect follows under the named collector's measurement contract. | The initiator of a systemic fault, independent roots or predicted success of repair. |
| `possible_additional_roots` | Existing root or insufficient-evidence hypotheses, projected as possibilities. | Every possible cause is enumerated. |
| `unresolved_shared_causes` | Shared-dependency, latent-common-cause or feedback-direction alternatives left unresolved by the evidence. | Each alternative actually occurred. |
| `root_set_status`, `complete_explanation` | Incomplete on abstention; otherwise completeness not established. No closed-world proof is available from these observations. | A complete explanation, even if a recommendation exists. |

For example, PostgreSQL may report a blocked query while another service's telemetry is missing. A lock acquisition delayed observed work in the named database; the incident can remain unexplained. The count does **not** identify the lock holder, the time lost by a particular end-user request, or whether releasing that lock would resolve the incident. Cluster-level connection pressure or a caller's contention flag without a local lock witness cannot substitute. Likewise, positive measured queue wait with a crossed resource threshold supports a local queueing-delay statement, not “CPU caused the outage.” The configuration-mismatch flag alone stays an observation.

Witnesses must survive the investigator's ordinary evidence admission. Current, disagreeing observations do not vote each other down. Repeated receipts do not buy independent corroboration. Missing or unavailable newer observations block the affected source rather than erasing unrelated findings.

**Reproduce:** `python -m pytest -q tests/test_partial_local_findings.py` exercises the exposed specification. With local PostgreSQL binaries on PATH, `python -m scripts.qualify_partial_postgres` starts a disposable cluster, checks blocked vs sham sessions against `pg_blocking_pids`, runs the actual read-only collector, and compares the incumbent and candidate on identical receipts. The four development cases establish the scope of the feature, not operational accuracy; the incumbent already retained the correct typed hypothesis in both true waits.

**Design references:** [PostgreSQL monitoring statistics](https://www.postgresql.org/docs/current/monitoring-stats.html#WAIT-EVENT-TABLE) and [pg_locks](https://www.postgresql.org/docs/current/view-pg-locks.html) define the narrow wait semantics. [Dynatrace root cause analysis](https://docs.dynatrace.com/latest/intelligence/root-cause-analysis-concepts) distinguishes incident observations, topology and probable root cause; the local design keeps the evidence attached rather than promoting probable cause to proof. [Pearl, An Introduction to Causal Inference](https://ftp.cs.ucla.edu/pub/stat_ser/r354-corrected-reprint.pdf) distinguishes observation from intervention: no intervention effect is certified here.
