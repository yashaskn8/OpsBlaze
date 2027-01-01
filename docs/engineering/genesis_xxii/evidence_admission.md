# P0 evidence trust boundary: authentication is necessary, not causal proof

This is a standalone, offline research implementation. It does not register a runtime gate, collect telemetry, execute interventions, store authentic credentials, invoke external services, or promote a causal claim. The experiment fixture keys are deterministic **public test material**, not deployable secrets.

## Exact admission and trust assumptions

1. A trusted caller separately pins the immutable source registry and the pre-enrolled experiment by SHA-256 digest. Registry entries define approved source IDs, role, distinct independent principals, 32-byte symmetric authentication keys, and key validity windows. The experiment binds tenant, experiment, epoch, fresh challenge, method ID, enrolled sites/loadings, disjoint block time windows, expiry, freshness, detectable-effect floor and calibrated nuisance limits. **Registry/experiment digest integrity is not proof they came from a legitimate trust authority.**
2. Every receipt has an authenticated envelope (HMAC-SHA256 over source, role, complete experiment scope, site, block, unique event ID, signed time and payload SHA-256). Payloads use bounded canonical JSON and exact schemas. HMAC is a symmetric channel authenticity primitive; it is neither a public-key signature nor nonrepudiation. The externally trusted verifier can also generate a MAC. No real keys appear in the research repository.
3. Every site × block must have four roles: target observation, sham observation, local intervention operation record, and independent control instrument observation. The latter two explicitly bind the target/sham and operation event IDs and exact time window. The control reports measured common-factor and residual envelopes and observable channel coverage, not merely a Boolean assertion that a restoration was valid. A distinct fifth principal reviews the pinned experiment/method and manifest of **all** four-role records after their signed times.
4. Refuse unknown key, same-role mismatch, reused/shared source keys, cross-role principal overlap, modified payload/MAC, malformed content, replayed challenge, overlapping enrolled time windows, incomplete cells, wrong operation, stale or future records, inconsistent scopes/epochs, unbound or premature review, unknown control coverage and measurements contradicting the pre-enrolled bounds. Caller-supplied trusted clock and non-rollback replay ledger are required; the returned challenge must be atomically consumed by the caller before subsequent use. The pure function cannot enforce persistence/concurrency or detect two copies of the same real-world observation that independently approved sources deliberately re-label.
5. The local-effect solver intersects independently measured common-factor ranges across all sites, checks sham consistency with those ranges and calibrated error, conditions on admissible shared restoration/sham mismatch and bounded local residuals, and projects all surviving persistent-effect boxes. Search incompleteness withholds a result. The final status is either unsupported or **model-conditional**. `causally_certified` is **always false**. Complete conditional projection does not certify actual local mechanisms, absence of hidden causes, signer honesty, source calibration, or physical intervention validity. In particular, approval or signature of a false exclusion restriction is not sufficient evidence of its truth.

## Reproduction of catastrophic false attestation

The exact 96-case exposed hostile generator and its seeded draws were reconstructed and the prior Boolean-gated estimator was re-executed. It reproduces **92/96 wrong complete model-conditional results**, matching the previously published stress replay. Each hostile world has an unbounded hidden local cointervention at one site which invents or cancels a shift. All three arms below use the same target/sham readings; control evidence differs. Every panel has 12 site/block cells, 48 authenticated per-cell receipts plus one independent panel review (49). Control observations are additional ideal **simulated instruments**, not unavailable real enterprise telemetry inferred from labels.

| Exact hostile population | Unsupported | Incorrect complete model-conditional local sets | Causal certifications |
|---|---:|---:|---:|
| Prior Boolean gate, falsely attested | 0/96 | 92/96 | Not a causal certificate |
| New admission, independent control observes violated bound | 96/96 | 0/96 | 0/96 |
| New admission, independent control explicitly unobserved | 96/96 | 0/96 | 0/96 |
| New admission, independent authorized control falsely signs plausible bounds and review accepts | 0/96 | **96/96** | 0/96 |

The fourth row is intentionally retained as a counterexample. Authentication protects origin/integrity of submitted bytes; it cannot detect physically unobserved hidden cointerventions or collusion among authorized sources. The extra ideal control evidence, when falsified, can make an incorrect conditional set appear *more* decisive. The layer is therefore not a production release of causal certification. An actual external control-design review, calibrated independent sensors with bounded blind spots, known intervention scope, counterfactual validation, and operator-grounded model/tenant admission would still be needed. Missing such evidence must result in an unsupported or explicitly conditional conclusion.

Under valid simulated matched controls (three 96-case populations), the authenticated-control projection returns 288/288 correct complete model-conditional sets, versus 271/288 with the previous bounded-nuisance model. This supplies additional ideal measured common-factor and residual envelopes. It is **not** an improvement of passive causal coverage, production confidence, or the prior fixed-cost telemetry benchmark.

The scoped unit suite exercises modified MAC/content, untrusted source, wrong tenant/experiment/challenge, pinned registry/plan tampering, duplicated principals/keys/events, stale and future signed time, overlapping planned windows, review-manifest mismatch, wrong intervention and control linkage, incomplete receipts, unknown channels, independent control contradictions, out-of-bound controls, bounded search exhaustion, caller ledger replay, and the explicitly authorized-deception counterexample. All six methods passed.

Run:

    python -m scripts.genesis22_evidence_lab
    python -m unittest discover -s tests -p test_genesis22_evidence.py -v

### Independent qualification after overlapping-block guard

On 32 valid held signed-fixture panels the gate returned all 32 complete conditional sets. It rejected all 448 held adversarial admission controls, including forged MAC, stale and replayed evidence, overlapping enrolled block times, cross-tenant/role scope, changed payloads, repeated IDs, incomplete panels, independently bound review mismatch and signed-but-inconsistent event linkage. All 32 deliberately deceptive worlds with internally consistent authorized control and review signatures remained model-conditional. There were zero causal certifications, because this interface never emits one; certified precision is therefore not a measured 100%. The remaining physical trust problem cannot be solved by cryptographic authenticity alone.
