# Incident intelligence: matched architecture red team

Baseline main: `7e545037365167c45e66861a3777fe80080a5f03`. Six top-level workstreams ran in parallel on the local source: competitive research/runtime integration, diagnosis planning, replay planning, workflow durability, backend correctness, independent qualification. All tests used controlled owner-controlled observations and local fixtures; external mutation/effects remain disabled. No comparison below measures natural incident-detection accuracy, market superiority, or uncontrolled enterprise recovery.

## What current incident platforms teach us

| Primary reference | Relevant transferable design principle | This wave |
|---|---|---|
| [Datadog Bits AI investigations](https://docs.datadoghq.com/bits_ai/bits_investigation/investigate_issues/) | Iteratively test competing hypotheses against observations and allow inconclusive results. | Prioritize fresh health-derived witness obligations in the real read-only runtime instead of consuming the limited probe budget on unrelated hints. |
| [incident.io investigation accuracy](https://docs.incident.io/investigations/measuring-accuracy) | Grade conclusions against responder-established investigation truth and distinguish findings/reach from the headline diagnosis. | Independent integrated root-set scoring vetoed a planning-only optimization; retain exact recall, precision and F1 rather than substituting a solver proxy. |
| [PagerDuty Probable Origin](https://docs.pagerduty.com/ai-automation/aiops/probable-origin) and [Related Incidents](https://docs.pagerduty.com/ai-automation/aiops/related-incidents) | Historical similarity and service context can inform hypothesis prioritization. | Research direction only: context is a prior, not evidence of a new fault; require consent, intact retained evidence, source identity and chronology. |
| [Google SRE canarying releases](https://sre.google/workbook/canarying-releases/) | Matched observations and explicit controls distinguish attributable behavior from shared disturbances. | Offline replay prioritizes missing comparisons necessary to establish minimal repair, rather than interpreting one successful intervention as proof of cause. Physical causality and external recovery remain out of scope. |

## Independent results

### Controlled replay planning

The previously successful-but-unverified repair might wait behind speculative comparisons. Scheduling now settles the smallest remaining strict-subset evidence debt, breaking ties by shared proof obligations; the verifier and possible-minimal envelope are unchanged. A missing or attempted-unknown result never establishes failure, a repair or authority.

The development comparator (`python -m scripts.qualify_replay_certificate_debt` with an exact baseline copy of `backend/evaluation/replay_frontier.py`) contains 192 cases, two fixed seeds, and a full independently specified nonmonotone postcondition oracle. Verified repair cases at two additional comparisons improved 13/192 to 144/192, and at four 29/192 to 146/192; both arms spent 768 additional comparisons. Forty-eight cold-start controls remained unchanged. The existing parser-derived 72-case benchmark retained its prior result and costs.

The separate evaluator froze 240 construction-disjoint cases, SHA-256 `3a24ae7bc6dfcd533491bb509f58068bf98e0afed34b54b6f343b4663a395f95`, including cold start, sparse/overlapping warm evidence, and attempted-unknown controls. At two matched follow-ups (480 receipts each), 81/240 to 147/240 cases acquired a verified minimal repair (33.75% to 61.25%); at four (960 each), 137/240 to 176/240; at six, 167/240 to 206/240 at equal realized cost of 1,425 each. Total verified alternatives at six increased 275 to 373. Across 3,360 sequential checks there were zero false verified repairs, lost true possible repairs, repeated probes, causal certifications or effects. Cold controls and complete frontier count (11/240 at six) remained unchanged. The modified policy can leave more unresolved alternatives, so these gains concern obtaining a first independent minimal-repair witness sooner, not claiming complete frontier recovery.

This evaluator is a local/offline research entry point. It is not yet invoked by the live Workbench or production recovery workflow.

### Rejected scalable diagnosis planner

An exact fixed-subset objective was explored over the seven bounded probe kinds. A 512-case development population (511 feasible) improved optimal first-probe choice under the fixed-subset model from 426/511 to 511/511. It did not establish actual diagnosis gains. On a separate 180-case integrated holdout (SHA-256 `b5dbf24645c4d58f2a1fb8334faa5c8e38c6a3dc8f79be33a407dd98206c2f71`), exact certified root-set recovery was 59/180 vs 60/180 while recall decreased from 776/1,231 to 769/1,231 and F1 from 77.33% to 76.90%. Precision stayed 100% within that controlled scope, zero false positives; cost 829 vs 824. Asymmetric-price family recall declined 198/371 to 187/371. The candidate is rejected and the production planner is restored byte-for-byte to the baseline. No tuning against the holdout or benchmark-specific logic was introduced.

### Runtime operational witness ordering

At a matched read budget of two, in four controlled cases traversing the real gateway, persisted probe receipts and SQLite assessment path, the previous runtime spent its second read on unrelated diagnostics. Witness scheduling prioritizes physically available health-derived obligations, replans after each admitted observation, and does not let unavailable or stale attempts satisfy fresh-evidence early-stop requirements. The correct resource-pressure recommendation was recovered in the one positive case; all three clean, unavailable and stale cases still abstained. Eight read probes per arm, no simulator plan or effect records. This is an initial bounded runtime correctness qualification, not broad multi-root accuracy.

### Durable workflow cancellation

A committed cancellation could be left at CANCEL_REQUESTED while the workflow returned NEEDS_REVIEW; a delayed outbox signal could then target an already completed workflow. The guarded projection now atomically resolves accepted cancellation to CANCELLED at pre-effect decision boundaries and returns that durable result to workflow orchestration. Repeated activity deliveries return the same terminal result without duplicate events. A late signal is acknowledged only when Temporal identifies the exact completed IncidentWorkflow run and its pinned result is CANCELLED; unrelated/missing runs or other terminal outcomes retain the prior failure behavior. Effect authorization and existing effect checkpoints are unchanged.

Controlled SQLite workflow/projection controls improved from 1/7 to 7/7; the delayed signal guard passed seven cases after one reproduced baseline failure. One hundred targeted tests passed with one integration-marked test deselected. The native local Temporal CLI 1.11.0/server 1.33.0 generated incumbent histories from the unchanged baseline. Candidate history replay passed 7/7: approve, reject, cancel, acknowledge, handoff, abstain and effect failure. Legacy null projection activity results retain the same command path.

### Backend and memory integrity

Experience capture, idempotent capture replay and retained-list reads now share bounded proof validation, reject mismatched, expired or altered payloads and refresh stored ORM identities rather than trusting a stale in-session copy. Valid observations retain their existing data. Monitoring history normalizes offset-aware request clocks to UTC before querying SQLite, so different timezone representations of one instant select the same history.

In matched local controls, memory correctness improved 1/11 to 11/11 and monitoring timezone correctness 1/4 to 4/4 (overall 2/15 to 15/15). The exact candidate passed 133 targeted tests. An independent evaluator found a further stale-capsule-cache control, coordinated its correction, and reran both independent context-cache controls successfully.

The independently rerun combined new runtime, workflow and cache controls passed 20/20. These engineering qualifications preserve tenant scope, consent, simulator-only effects, existing API contracts, the completed UI and mandatory runtime dependency independence. Hosted CI and real production deployment are separate gates.

The native candidate workflow was also exercised on the local Temporal server: a durable SQLite cancellation accepted while routing was paused resolved to CANCELLED in both workflow and database. Late signal delivery returned correctly, its new history replayed successfully, and one terminal event was retained (1/1 integration control). PostgreSQL/live production effects were not exercised.

Independent replay reproducibility: extract the exact baseline module from the commit above, then call `python -m scripts.qualify_replay_debt_independent baseline.py --output receipt.json`. The independent script validates the parent and generated panel SHA-256 before executing. The disclosed panel is diagnostic only for later versions.
