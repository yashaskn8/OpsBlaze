# Runtime qualification on frozen OpsBlaze 956fd81


This was internal, simulator-only qualification. **All 20 responsibilities were exercised or tested within their declared scope; 20/20 field accuracy or production readiness was not established.** No real-world action was attempted.

## What actually changed

Removing identity intelligence from the control plane cost two of the ten suspicious fixture decisions; removing endpoint or financial intelligence separately cost one each. Removing the joint domain group cost four. Removing independent verification changed all 14 verification verdicts but did not change triage classification. These are paired ablation observations, not generalizable per-role accuracy estimates.

## One row per responsibility

The full arm replayed 14 original banking reference fixtures. “Changed if omitted” counts cases, not necessarily improvements. The complete [individual](TITAN_OMEGA_XIII_AGENT_QUALIFICATION.json) and [ablation records](TITAN_OMEGA_XIII_AGENT_ABLATION.json) retain all categories and case identifiers.

| # | Runtime responsibility | Completed / abstained | Changed if omitted from full arm |
|---:|---|---:|---|
| 01 | threat intelligence | 0 / 14 | No change to these decision-level counts. |
| 02 | telemetry integrity | 14 / 0 | recommendation sets: 1, verification verdicts: 12 |
| 03 | alert triage | 14 / 0 | triage decisions: 14, recommendation sets: 1, verification verdicts: 2, impact counts: 6, disagreement counts: 2 |
| 04 | network intelligence | 3 / 11 | recommendation sets: 2 |
| 05 | identity intelligence | 8 / 6 | triage decisions: 2, recommendation sets: 4, impact counts: 2 |
| 06 | endpoint intelligence | 1 / 13 | triage decisions: 1, recommendation sets: 1 |
| 07 | exposure management | 2 / 12 | recommendation sets: 2 |
| 08 | rca investigation | 1 / 13 | verification verdicts: 1, RCA states: 14, disagreement counts: 1 |
| 09 | incident correlation | 14 / 0 | No change to these decision-level counts. |
| 10 | predictive intelligence | 0 / 14 | No change to these decision-level counts. |
| 11 | response recommendation | 14 / 0 | recommendation sets: 12, verification verdicts: 1 |
| 12 | independent verification | 14 / 0 | verification verdicts: 14 |
| 13 | application api security | 3 / 11 | recommendation sets: 1, impact counts: 2 |
| 14 | cloud security | 3 / 11 | No change to these decision-level counts. |
| 15 | data protection | 3 / 11 | recommendation sets: 3 |
| 16 | financial transaction intelligence | 3 / 11 | triage decisions: 1, recommendation sets: 1, impact counts: 1 |
| 17 | adversarial verification | 14 / 0 | verification verdicts: 3, disagreement counts: 2 |
| 18 | business impact intelligence | 11 / 3 | impact counts: 11 |
| 19 | controlled response executor | 0 analytical calls | Isolated executor; simulator lifecycle and recovery checked separately. |
| 20 | recovery outcome verification | 14 / 0 | No change to these decision-level counts. |

**Limits:** Threat intelligence and predictive intelligence both abstained in all 14 cases: the fixtures did not supply an appropriate threat feed or dense forecast history. RCA abstained in 13 cases. A completed recovery-role invocation in an analytical run does not mean a recovery occurred. Role-specific external ground truth remains absent.

## Controls and evidence

- All 23 fixed policy arms used the same 14 cases (322 investigations). Full triage: 10 TP, 4 TN, no FP/FN/abstentions. All 23 confusion matrices match the archived baseline. The 322 executions are not 322 unique incidents.
- Each one of the 19 analytical roles was also made unavailable once. The unavailable role produced no output or authenticated handoff; each of the 18 siblings still returned output. No privileged effects were authorized.
- Full-arm recommendation verifier: 52/52 checked citations resolved, 10/10 historical stress controls passed. This is not a claim about every assertion in every graph.
- 24/24 tests of isolated executor/recovery, resource and temporal-admission contracts passed; one test covers the simulator lifecycle and 12 failure modes. No external recovery or real operator approval was established.
- The [120-case recommendation replay](recommendation-replay.json) covers eight existing synthetic families; see the full counts and unresolved/unadjudicated authored cases below. All 120 independently supported suggestions were retained and accepted; all 135 wrong-target controls were rejected. Fifteen other authored suggestions lack independent adjudication. Count repeated variants separately from unique scenarios.

### Recommendation counts

| Recorded metric | Count |
|---|---:|
| authored recommendations | 135 |
| cases | 120 |
| expected slots | 120 |
| independently supported accepted | 120 |
| independently supported authored | 120 |
| missing expected slots | 0 |
| no recommendation cases | 15 |
| other authored not prejudged | 15 |
| unsupported controls | 135 |
| unsupported controls rejected | 135 |

See the [full dashboard](dashboard.json) and [collaboration receipts](TITAN_OMEGA_XIII_COLLABORATION_QUALIFICATION.json) for exact source/tree, commands, hashes, role accounting, omitted-role deltas, timing and limitations.
