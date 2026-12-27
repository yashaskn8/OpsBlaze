# Agent 16 — independently evidenced transaction admission and review

## Scope and source

Latest verified main before this work: `7d1e950f3bfcc6b3f8ba281b72876cfacef26a6e`, equivalent local `ff9919660e2cae2b75faba2ec0c8cc9037cc491d`, tree `d49c7463136668db4a418839fc34e26ed59fcc42`.

Direct role source `719b6856cdb6dc74672246472a50a16714fde94f` / tree `ea46254fa82b229ce6ecd83babfa97df2896f444`. Primary roster delta `39aa3a7fbdd124d3d42ab9ad1b796a0dfc5f9610` / tree `05e96b7be39cba74e1dec12959819ca145df3611`.

This work preserves all existing no-transfer/no-balance-change/no-transaction-block/no-effect restrictions. It does not classify fraud from transaction amount alone, treat unknown MFA as verified, infer unauthorized session reuse from bare principal sets or mix monetary units.

- Exact account-scoped receipt identity, digest verification, ambiguous wire-ref quarantine, duplicate delivery collapse, genuine independent underlying observation count.
- Qualified earlier principal-risk context is not same-session proof. Replayed or untimed principal claims do not become security findings.
- Existing numeric USD policy retained within bounded chronological windows and exact currency units; no unsupported FX extrapolation. Signed reversals and ledger sequence gaps alone do not establish attack behavior. Decimal reconciliation distinguishes operational discrepancy from supported suspicious observable behavior.
- Real signal-specific citation witnesses instead of pooling benign/reconciliation/behavior records, explicit missingness and uncalibrated rule-score limitation, independent primary-roster check on real admitted source. Missing source observation precision may require abstention; a coarse hourly source cannot establish a five-minute velocity window.

## Controlled same-input contract comparison

[Actual before/after receipts](paired-contract-controls.json) are from running the same `scripts/replay_financial_role_contract.py` on the exact baseline and corrected local source. These seven authored controls are contract counterexamples, **not fraud accuracy cases**.

| Control | Baseline suspicious assertion | Corrected |
|---|---|---|
| Exact repeated delivery of one valid receipt | Structuring/velocity | One unique receipt, no unsupported suspicion |
| USD + EUR aggregation | Abnormal velocity | No mixed-unit threshold; separate totals |
| Bare revoked principal set | Session inconsistency | No same-session attribution |
| Reconciliation difference only | Suspicious reconciliation anomaly | Operational reconciliation observation |
| Signed reversal records | Suspicious business-rule violation | No unauthorized-behavior inference |
| Activity spread across hours | Structuring | No fabricated short-window pattern |
| Conflicting checksum deliveries | Suspicious integrity + structuring | Integrity monitoring only, all conflicting variants quarantined |

All seven unsupported suspicious labels are eliminated in these controls, not removed from a fraud-classification benchmark. Legitimate distinct positive evidence remains supported: the existing three financial banking-family scenarios retain the actual suspicious transaction pattern, documented reconciled payroll preservation, and benign normal case. Integrity and reconciliation diagnoses are retained in their correct categories. Independent effect authorization remains false in both arms.

## Independently published source-field transfer and missingness

We rejected the official IBM/AMLSim sample (publisher revision `7338a4bcb1af9bcfea2201ad7daccfe2a4d569ca`) as individual transaction evidence: its checked sample outputs have aggregated transaction count/start/end columns. We did not manufacture individual receipts from an aggregate.

Instead we used the original author [PaySim v2 Kaggle distribution](https://www.kaggle.com/datasets/ealaxi/paysim1), dataset ID 1069, Edgar Lopez-Rojas, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); official [publisher simulator](https://github.com/EdgarLopezPhD/PaySim). This dataset is an independently pre-existing **synthetic** financial archive based on aggregate mobile-money behavior, not actual customer transactions. Its undisclosed monetary currency must not be assumed USD; see [ISO 4217](https://www.iso.org/iso-4217-currency-codes.html) on unit-specific codes and minor units.

Freeze before outcome interpretation:
- Publisher ZIP SHA256: `f7eef9ffad5cfa64a034143a5c9b30491d189420b273d5ad5723ca40b596613d`.
- Sole member `PS_20174392719_1491204439457_log.csv`, 493,534,783 bytes, SHA256 `16910f90577b0d981bf8ff289714510bb89bc71bff7d3f220f024e287e4eea6b`.
- Original ordinal prefix records 1..5,000, no outcome selection. Projection SHA256 `6a8e985e45b3a3ea73ae10588f45b1b9a05ab42f4c23cad7d23adf2eaf47d76f`.
- Fraud and flag values were not selected, emitted or interpreted. Actual amount, origin/counterparty relations, transaction type where unambiguous, and relative simulation hour retained. Source hour maps to an explicitly coarse 3,600-second interval using a nominal anchor, not an actual calendar observation. MFA, session, principal, ledger attestation/sequence and undisclosed currency remain unknown, not fabricated healthy values. Generated checksum binds projection transport only, not publisher authentication.

[Candidate aggregate receipt](paysim-candidate-intake.json) and W6 independent replay `84ab8c2c12d3cdb61dc0029b65fac7b664e0d028`: `docs/engineering/OMEGA_XV_PAYSIM_ROLE16_INDEPENDENT_REPLAY.json`, SHA256 `f3e6823ee20830f852331a77cb2ffbe03df71b1f2c70c20a1ebe51cc5e5ea2d0`.

| Honest projection | Incumbent | Corrected |
|---|---:|---:|
| Schema admitted | 0/5000 | 5000/5000 |
| Role called | No (missing attestations not representable) | Yes |
| Digest-valid underlying observations, original delivery | unavailable | 5,000 |
| With exact 3× delivery | unavailable | 15,000 received, 10,000 collapsed, 5,000 unique |
| Role assessment | Not called | Abstained, zero findings, confidence 0.0 |
| Effect authorized | No claim | False |

Both corrected actual delivery arms recorded identical account assessment SHA256 `22ca86ee86500f5aa59fac21f720e79381c9539c7dd32787657f3f97b2e1c67d` and citation roster SHA256 `2fac814eda56a08f5aaf570d5e7b5037784e2a7495350b2c3983c6b1935a4b60`. This is representational coverage, exact input accounting, and appropriately scoped abstention; the prefix contains 5,000 separate synthetic origin accounts, not a representative within-account behavior cohort. It is **not a measured 5,000-correct fraud result**, and incumbent schema rejection is not a fraud false negative. No fraud label, true customer session evidence, actual FX policy, or field ground truth was used.

Reproduction (input archive remains external; no dataset rows redistributed in repo):
```
python scripts/prepare_paysim_agent16.py <publisher_zip> <new_projected_json>
# run same script with PYTHONPATH for the exact baseline/candidate checkout:
python scripts/replay_paysim_agent16.py <projected_json> <new_output.json> --arm incumbent
python scripts/replay_paysim_agent16.py <projected_json> <new_output.json> --arm candidate
```

## Tests and compatibility

Direct 17/17 (7.05s), exact role source:
```
PYTHONHASHSEED=0 taskset -c 3 python -m pytest -q tests/test_financial_role_evidence.py tests/test_omega_xiii_defense.py::test_financial_risk_is_not_applied_to_a_past_transaction tests/test_identity_evidence_boundaries.py::test_financial_observation_digest_matches_wire_in_every_represented_offset tests/test_titan_omega_x_redteam.py::test_redteam_tampered_financial_digest_and_cross_tenant_rejection --override-ini addopts='' -p no:cacheprovider --tb=short
```
The initial roster command had a non-existent test selector (zero tests executed; not a regression or a pass). Exact corrected roster/temporal suite 8/8 (12.30s):
```
PYTHONHASHSEED=0 taskset -c 3 python -m pytest -q tests/test_omega_xiii_temporal_admission.py tests/test_financial_role_evidence.py::test_control_plane_only_authoritatively_binds_digest_valid_financial_observations tests/test_omega_xiii_defense.py::test_revocation_without_session_identity_does_not_flag_subsequent_payment --override-ini addopts='' -p no:cacheprovider --tb=short
```
The prior exact cutoff fixture inadvertently modified the checksum-bound transaction timestamp without recomputing its checksum. The test now changes timestamp and rehashes otherwise valid aware data, so future-data exclusion remains a true temporal check; invalid/unzoned timestamps still cannot be admitted. This is not a weakened fraud/provenance test. The new independent roster control requires a valid receipt reference to resolve and the invalid reference to be absent from behavioral authority.

No cumulative or native qualification claim from these overlapping focused tests.

## Exposed-set collaborative review negative transfer

Independent W6 combined-source test at `710a925f6bf14d1cf2868704fab57026909082ea` / tree `7299523731b89a0b467c5c04fb56c4d994ef26ef`, receipt `14a4fbee96e7c55eea5b666bf920ac5112b7b37c`, reports the existing `bank-10-financial-transaction-anomaly` remains suspicious in ordinary triage, but selective review abstains whereas the earlier c0c92ce arm answered positive: the verified reconciliation mismatch and independently supported suspicious behavior are now separate source-category observations. They can coexist. The review conservatively preserves disagreement, but this is a **negative coverage transfer** on that exposed case; it is not automatically correct abstention. Four other cases added correct review, aggregate correct-and-answered 5/14 to 8/14 on the exposed prior population. No result was changed to fit that fixture, and no unseen collaboration or calibration claim follows. W6 tracked three materialized financial wire representations changed by the new null-attestation defaults, despite the same 14 original explicitly authored input incidents; don't describe those as byte-identical old materialized inputs.

See [individual 20-role qualification](../TITAN_OMEGA_XV_INDIVIDUAL_AGENT_QUALIFICATION.json) for the exact historical measured role counts, current source review, new limited evidence and known unresolved weaknesses. W6 owns the actual new collective/joint ablation and integrated final-source verification.
