# Research-only finite joint hypotheses for overlapping co-location

The calibrated pressure scorer previously selected each service independently by a threshold. Even a good top-one order need not produce the correct two-member set: the second plausible member may be below a threshold while unrelated services can lie above it. This experiment considers all 254 alternatives on 22 service rows: one null, 22 singletons, 231 unordered pairs, with no prior knowledge of the labels or placement supplied to scoring.

Set features are frozen B support sum, the weakest member and within-set contrast, weakest-member versus strongest-outside contrast, cardinality costs, centered pressure-direction agreement and temporal residual agreement after subtracting work-related volume and common peer effects. A ten-coefficient conditional multinomial estimator fits a fixed .20 L2 penalty, each of the ten development placement groups weighted equally. Training truth never determines the proposed candidate count at inference. Known healthy references are selected using a separate chronological evidence contract. The estimator accepts no names, target IDs, actual cardinalities, placement labels or timestamps in scoring.

A strict all-finite raw observation gate initially rejected all 110 development windows. That failed run is retained. Before training any coefficients, the gate was amended to require each candidate row to have at least 90% observed values in each raw window, sufficient independent B evidence groups, and at least half its instructions samples observed. No candidate row can silently disappear; if one fails the rule, the set and top-one outputs remain unresolved. All 110 development windows then entered fitting. The new gate remains a point estimator under minor gaps, not the separate earlier mathematical completion invariant. The caller must attest its reference to be valid preceding calibration; the scorer cannot independently infer that an anonymous baseline is stale or from another topology. Passing false to that explicit guard returns unresolved. The default assumes a trusted caller that prevalidated the calibration. This is not an automatic freshness or deployment-identity check; false attestation may produce unsupported output.

The held 100-window Hotel comparison is retrospective: these layouts had previously been evaluated and no new unseen field accuracy can be claimed. Independently authored simulated systems are a separate transfer falsification. Co-located victim labels are not independently verified harmed services or true root causes.

Reproduction: use the existing checksum-matched projection, private 10-layout JSON supplied by the evaluator, and the locked previously matched-calibration B model. From repository root:

    python -m scripts.genesis20_hotel_joint_fit <cache-dir> <private-layouts.json> <private-model-b.json> <private-joint-model.json>
    python -m unittest discover -s tests -p test_genesis20_hotel_joint.py

The matched base model has SHA 78f31c660bbcdc589e723bda2dfd18d0042feecb91a4254633906f2ecd776d99; the locked joint model SHA 5ac67fbe09926f39515b54aba6e3a8d4485f2d27df863ad05a1e6ecbca3de49b. The predeclared recipe and prefit evidence-gate amendment remained fixed for all scoring. No production paths, repository UI or runtime were changed.

## Independent decision: reject

| Same already-exposed matched-calibration windows | Exact set | Any true service first | False nonempty healthy shams |
|---|---:|---:|---:|
| B, 100 stress + 10 shams | 52/100 | 77/100 | 2/10 |
| C, joint likelihood | 55/100 | 72/100 | 10/10 |

Actual overlapping two-member exact recovery deteriorated **15→8/30**, while top-one on those 30 cases deteriorated **27→22/30**. Five cases exceeded the input-completeness gate and remained unresolved; they were not removed from the denominator. The three extra aggregate exact sets came from improved single-member outcomes, not the designated pair weakness. The strong healthy regression invalidates the aggregate gain.

Independent fresh synthetic controls: 84 total, of which 72 had the declared valid reference. On 72 eligible cases, the XVIII comparator had 40 exact, B 22, and C 3; the C gate abstained on 36, and the 12 deliberately unverified-reference cases all abstained distinct from the eligibility denominator. C raised nonempty diagnoses on all 12 synthetic healthy controls. This reveals a severely underconstrained null/cardinality competing hypothesis and lack of transferable calibration. The selected hypothesis is not a causal proof; scorer scores are not calibrated physical posterior odds.

**No promotion.** Preserve B unchanged, the rejected C source and model, independent receipts including all failures. Do not rescue it by resetting thresholds against previously evaluated Hotel labels, counting only complete cases or presenting a three-window aggregate increment as an improvement. New genuinely independent deployment evidence is still unavailable.

A bounded auxiliary diagnostic was also retained, never used to select C. In the same 100 chronologically paired active/settle four-scrape comparisons, C admitted 95 pairs and abstained on 5. It ranked a previous co-location target first 73 times during active stress and 7 during settle; exact previous sets 54 vs 6. Yet C emitted a nonempty set on all 95 active **and all 95 settle** admitted pairs. The workload-matched target score-change control showed 84/95 nominated-set marginal contrasts exceeding matched non-nominated peers, median +0.3484. This supports stress sensitivity in marginal ordering yet demonstrates inadequate null-state discrimination. Settle is not an independently guaranteed clean state; the negative result reinforces, rather than replaces, the 10/10 truly no-stress sham failure.

Reproduce that auxiliary contrast with `python -m scripts.genesis20_hotel_joint_specificity <original-cache> <settle-cache> <private-layouts.json> <private-b-model.json> <private-joint-model.json>`.
