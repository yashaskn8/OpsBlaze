# Agent 15 — separate unlinked-egress evidence correction

Exact baseline `710a925f6bf14d1cf2868704fab57026909082ea` / tree `7299523731b89a0b467c5c04fb56c4d994ef26ef`.
Separate later candidate `cb4bc3b90f4272d87e2436f2c84378c3f96ae4b8` / tree `ddc972095efbccbf6e10d6ba583480b9439df551`. No W1 collective or W3 financial source changed.

Source review identified that a raw bytes-sent counter above an absolute threshold created a suspicious data-protection finding without a bound data observation, destination authorization, classification or flow-to-access relationship. The fallback only excluded assets with *structured findings*, not those with an authorized backup record, so it could create an unsupported security allegation despite observed authorized activity. The original independent verifier had accepted those reviews because the network citation resolved to the same asset, but ownership alone doesn't establish the DLP policy predicate.

Corrected role keeps exact, de-duplicated raw large volume as unattributed context, makes no destination/data/authorization inference, preserves real structured counterevidence and separately supported structured policy findings, and abstains from an unsupported conclusion. Structured findings remain as before. The graph may retain neutral context without promotion into a DLP hypothesis or a financial/security action. No change to runtime authorizations.

Actual same script, direct role and integrated plane on each source:

| Input scope | Incumbent suspicious DLP findings / DLP reviews | Corrected | Corrected role |
|---|---:|---:|---|
| Raw network volume only | 1 / 1 | 0 / 0 | abstained |
| Authorized structured backup plus unlinked volume | 1 / 1 | 0 / 0 | abstained on unlinked volume; authorized backup evidence retained |
| Structured explicitly unapproved access plus raw volume | 1 / 1 | 1 / 1 | completed on actual structured record |

The two unsupported ordinary triage suspicious claims also disappeared; the actual structured positive remains triage-suspicious with the same `data:service:access-1` citation. All old and new effects false; all three independent-verifier verdicts `APPROVED_WITH_WARNINGS`; this means old unsupported recommendations were genuinely proposed on the same controlled inputs, not merely hypothetical code. See [raw receipts](provenance-controls.json). Do not use these three authored provenance controls as fraud/exfiltration precision or recall.

Exact tests on cb4bc3b: `PYTHONHASHSEED=0 taskset -c 3 python -m pytest -q tests/test_data_protection_egress_context.py --override-ini addopts='' -p no:cacheprovider --tb=short` → 6/6 pass in 1.82s, including both original structured banking positive families (not changed labels or a rerun of the full 322 matrix). Exact replay against either source checkout: `PYTHONPATH=<checkout> python <replay-script>/scripts/replay_dlp_egress_contract.py`.

Independent W6 separately asked to reproduce and check evidence on the same controls. Actual field DLP corpus and generalized false-alert/recall estimates are still absent. The remaining separate independent-verifier limitation is predicate semantics on deliberately malformed agent-produced DLP observations; it cannot be inferred that ownership checking now independently proves authorization. Other five outstanding individual source issues remain on the role audit. No real system activity or external acceptance.
