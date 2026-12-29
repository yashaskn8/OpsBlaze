# TITAN GENESIS V | First independent research round

Baseline main `345862b71dda4c760470af1fec85cd2e8d328e14`, tree `17f912af4a29a11d38bfdd6289f0c464c2503074`. Six requested Astra 6.2 workers were launched with Ultra reasoning, separate roles and separate worktrees; coordinator observed all six running concurrently. CPU allocation was 2/2/1/1/1/2 across nine logical cores, single-threaded numerical workloads; memory approximately 9.7 GiB. Workstreams completed and resumed at different times; this is not a claim of continuous overlap.

## Independently measured results

| Workstream | Exact result | Classification |
|---|---|---|
| Enterprise multimodal | Fresh OPS-Lite roster was incomplete (13 of 16 complete, 106/112 files) and two identities overlapped known previous exposure. No keys joined or selective subset score. | INCONCLUSIVE; admission stopped |
| Causal | Fit-only topology, 192 simulated graphs, 1,152 cases: 55/576 two-root exact vs IV 58/576, sparse 20/576; V micro F1 .511 vs IV .497, paired 95% difference includes zero, propagation node and structural-proxy edge F1 zero. | REJECTED |
| Collective | Controlled healthy, strongly persistent input at rho=.98: 92/300 false referrals, max-family 95/300. Separate calibration yielded zero referrals because the attainable score was saturated and no incident could exceed its gate. No held operational score. | REJECTED / research-only |
| Anomaly | CalIt2 building-event proxy, 2,352 held half-hours, 12 events: 4 hits and 22 false starts; strict F1 .2105 vs marginal .4348 (5 hits, 6 false starts); paired 95% difference [-.4168,-.0293]. | REJECTED |
| Prediction | NESO 2024, 96 chronological origins/288 target points, 864 endpoints: V 741.785 MW MAE vs native 1736.108, equal IV within normalized 5.83e-15. W90 4618.309 vs native 9956.962. Traced peak 145,671 vs IV 797,329 bytes; median 11.761 vs 11.890 ms, p95 33.508 vs 32.128 ms. Equivalence and resource gates pass; joint superiority and per-horizon calibration fail. | RESEARCH-ONLY efficiency, no new accuracy vs IV |

NESO data attribution: Supported by National Energy SO Open Data. Archive chronology and retrospective measurement differ from live availability. No external certification. CalIt2 scheduled events are a building-activity proxy rather than technical faults, and the synthetic causal comparison is not a continuation of the privileged-graph IV synthetic study.

## Opt-in source correctness

Three distinct changes were independently exercised. None changes default inference, response authorization, signed event schema, tenant retention or public API.

- W1 matched observed operation-level comparisons reject unsupported failures when reference status is unknown, missing post observations, and pooled composition shifts; definite evidence remains usable. Historical default paired decisions were preserved. Existing extractor's HTTP 4xx interpretation is not fully resolved as verified OTel client/server status.
- W2 strict retrospective clock witness requires measured comparable grids, separates run-start and final supporting sample (neither is online alert time), filters invalid timestamps and preserves alternate local hypotheses instead of treating sample offsets as shared seconds.
- W5 optional declared numerical reference makes controlled physical-unit scaling consistent; legacy default results are unchanged. The reference is caller-declared, not authenticated physical units or verified outcomes.

The sources and all failed hypotheses remain research-only / optional internal callables; no default promotion. Existing IV six observed GitHub workflows succeeded. IV Windows coverage 93.92% statements and 87.18% branches belongs to the previous frozen revision; no new global coverage claim. New integrated regression and native CI must be independently measured. External G1–G6 remain open.

The original causal seeds and prediction artifacts remain private; public-safe evidence contains commitments and aggregate results. No opaque custody keys or protected source payloads are included.
