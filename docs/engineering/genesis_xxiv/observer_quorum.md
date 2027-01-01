# Robust observer-set union under bounded authenticated contamination

This offline research-only prototype is intentionally stricter than signed agreement. It adds a **separately pinned** observer policy to the pre-enrolled experiment: 3–7 distinct observer principals and public keys, at most f corrupt observers over the entire panel (0 ≤ f ≤ 2 and n > 2f), a common physical measurement basis, and independently calibrated common-factor and residual blind-spot/error bounds. No signer or system may infer that these bounds or observer independence actually hold from agreement, signatures, the source registry or the numerical fit. They are real-world assumptions. Target/sham and local-operation source integrity are separate prerequisites; the Byzantine threat model concerns the enlisted observers, not arbitrary forged base observations or a compromised trust root.

Every observer signs the same physical-quantity schema and explicitly binds the site/block pair, target/sham and operator IDs, measurement basis, start/end times, and observed versus unknown quantities. A fifth logical role (reviewer) signs the complete manifest including the pinned policy and experiment; it does **not** prove physical truth. The public Ed25519 registry enforces key/tenant roles and lifetimes, independent observer principals, signed content and observations, exact scope, unique IDs, freshness and challenge binding. The caller-provided consumed-challenge set refuses known replay. This **pure function** does not atomically consume challenges; the earlier local SQLite prototype remains a separate transactional pattern, not a new distributed anti-replay guarantee. No operational connector, real key, live database or runtime action is used.

## Numerical projection

For each global observer subset of size n-f:

- Widen every measured common-factor/residual interval by the **externally grounded** blind-spot allowance. Unknown observation is not zero. If two included measured intervals cannot overlap for the same physical quantity, that subset cannot consist entirely of honest calibrated observations under this contract.
- If a plausible subset lacks coverage, admits out-of-profile residuals, contradicts the shared nuisance/mismatch/sham model, or cannot be fully evaluated, abstain rather than silently assuming the convenient bounded model is true. Signed but malformed or missing panel records also withhold results; robustness does not guarantee availability against deliberate denial of service.
- For every remaining compatible subset, compute the feasible persistent local-effect boxes under the bounded integer model. Union worlds **across** all compatible subsets. The final forced set is the intersection of effects forced by every subset; the possible set is the union of their possible effects; absence is supported only conditionally by exclusion from every feasible subset.

If at most f observers corrupt their reports and the calibrated independent coverage contract holds, some n-f subset is all honest; the actual world cannot be deleted by choosing an incompatible majority explanation. A narrow malicious report overlapping honest uncertainty must not delete honest alternatives. The explicit regression with two honest broad residual intervals [0,3] and a lying point interval [3,3] would make an all-report intersection falsely rule out a true local effect. The quorum union correctly retains the local effect as possible without forcing it. Even unanimous point measurements are widened by a declared blind spot; another test preserves that uncertainty.

## Matched signed simulation

48 panels per arm, five independently generated test observers with at most one corrupt reported measurement stream in the in-contract comparison. Four site/block pairs per panel, 8 role receipts per pair, one reviewer: 33 authenticated receipts per panel. Both methods see identical signed instrument measurements; their separate reviewer manifests bind their declared policy. The naive baseline requires all five sources to agree (f=0). The robust arm uses f=1. The first controlled experiments use exact synthetic instrument intervals, not real calibrated sensor observations.

| Scenario | Unanimous correct complete | Quorum correct complete | Quorum unsupported | Quorum wrong complete conditional |
|---|---:|---:|---:|---:|
| Accurate calibrated reports | 48/48 | 48/48 | 0 | 0 |
| One signed minority outlier, true bounded model | 0/48 | 48/48 | 0 | 0 |
| Real out-of-bound hidden cointervention, one deceptive reporter | 0/48 | 0/48 | 48 | 0 |
| Real out-of-bound hidden cointervention, four colluding reporters (>f) | 0/48 | 0/48 | 0 | **48** |

The final row is a required negative result. Under collusion beyond the admitted contamination limit an apparently coherent subset can conceal the actual physical nuisance. The unanimous baseline withheld all 48 of these cases; the robust method is less safe outside its threat model. Alternatively unobserved shared blind spots exceeding the declared bound can fool every honest instrument. Byzantine bounds, modality diversity, control calibration/coverage and physical exclusion restrictions cannot be proven by signatures or consensus; external qualification remains essential. All 192 cases produced **zero causal certifications**, including the wrong conditional sets. No historical passive causal coverage, real diagnosis accuracy, or fixed-budget route score is amended.

The seven genuine scoped test methods cover bounded minority recovery, overlapping deceptive uncertainty, calibrated blind spots, unknown and outside-envelope bounds, full collusion failure, review/scope/signature/epoch/replay and work-limit checks, and matched controlled results.

Reproduce: `python -m scripts.genesis24_quorum_lab` and `python -m unittest discover -s tests -p test_genesis24_quorum.py -v`.
