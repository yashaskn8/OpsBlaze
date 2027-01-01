# Partial identification with explicitly calibrated correlated affine errors

**Optional conditional research, neither raw passive graph discovery nor a production causal certificate.** Previous exact interval refinements and scalar acquisition selectors offered limited independently measured gains. One unresolved weakness is treating correlated calibration errors as independent coordinate budgets after they are projected into a box. This follow-on investigates an explicitly supplied, independently justified low-dimensional correlated error structure, not a guessed calibration model.

Let the true Gram and RHS be

    G(t) = S + sum_k D_k t_k
    q(t) = r + sum_k V_k t_k
    G(t) beta = q(t).

Each D_k is symmetric. The unknown shared nuisance t is in an explicitly bounded box. Additional *actual* calibrated scalar observations constrain `L <= A t <= U`, when available. They are not direct known coefficient values. The true G is positive semidefinite (the explicit ambiguity witnesses use positive-definite examples). The same map and observation constraints must be independently justified, covering measurement correlation, sampling, omitted-driver/model uncertainty and the declared coefficient/lag basis. No affine structure is inferred from raw telemetry. The numeric functions are only conditional mathematical consequences; the scope wrapper requires declared map/moment provenance, unique basis/nuisance identities, actual observation references and costs and budget, and stated calibration/model coverage. It withholds incomplete declarations rather than silently confirm hidden causes. Declarations are unauthenticated and cannot alone justify operational assumptions.

## Exact rational representation, matched comparators

The calibration polytope is bounded, here limited to one to three nuisance coordinates and no more than four observed scalar constraints. Enumerate all combinations of active constraints using exact rational solves. Retain only exact feasible vertices. The extrema of every affine Gram/RHS entry occur at these vertices, including a degenerate lower-dimensional polytope. Exact infeasible regions have no vertices. Project to coordinate moment bounds with outward floating conversion.

- **Projected orthant reference:** use the previous verified componentwise/orthant model on the exact full-polytope coordinate projection.
- **Stronger same-information joint affine reference:** use existing verified finite Gram/product McCormick relaxation and PSD projections, adding explicit shared t variables and exact affine constraints linking *every* Gram error and RHS equation to these same t values and the actual calibration observations. Retain old bounds when the auxiliary verified box cannot be established. Numeric LP certificates use the previous rational dual residual verifier.
- **Finite subdivision candidate:** exhaustively split the same feasible nuisance polytope along a selected finite coordinate at its midpoint, both branches. Compute exact feasible vertices and coordinate projection for each leaf. A verified componentwise coefficient box encloses each leaf; union all, intersect the stronger prior joint reference. At most 16 leaves, retaining unresolved/unbounded leaf contributions and never choosing a branch based on true outcomes. Exact empty calibration leaves are discarded by bounded-polytope vertex theorem. Contradictory whole domains yield undetermined output, not vacuous certainty.

These are conditional enclosing sets, not sharp identified sets for arbitrary software or unknown unmeasured confounders. No certificate of actual calibration, causal graph, sensor truth, intervention safety or production action. Size constraints and conservative fallback are deliberate. Frozen source SHA-256 `e8909aa561f9f68411bdf6289d2762598974ab509270a96578e8b75ad34f9442` from exact main `3680012e607af6571e8db02f2be938c84b2a7d67`. Scope-wrapper SHA-256 `66237ff60414595ad7e40f03a6c8db6d8b8930e5742745f0aa4698221599d398`.

## Matched disclosed controlled data

32 disclosed synthetic affine-calibration systems, three coefficient coordinates each. The true calibrated affine map is given identically to all methods. The **passive within supplied map** arm has no extra scalar calibration measurements. The two-read arm receives the same two actual simulated independently calibrated scalar nuisance readings per system, before computation, with bounded errors and identical cost of two one-unit observations. Actual hidden coefficients and nuisance values are withheld. This is **not** improvement in the raw historical supported passive causal coverage 69/576 (11.98%) or evidence of known real operational calibration.

| Mode (96 coefficients each) | Exact projected orthant | Joint affine LP | Subdivision | Wrong/exclusions |
|---|---:|---:|---:|---:|
| Passive given same calibrated map | 7 | 8 | 53 | 0 for all |
| Two already-returned scalar calibration reads | 73 | 84 | 84 | 0 for all |

Passive-map correct useful practical classifications improve in the authored controls by 45 relative to the strongest joint reference. Bounded coefficients rise from90 to96. CPU7.53 →10.15s. After the two actual scalar readings, the joint baseline already recovers84/96 and subdivision ties; CPU4.20 →8.31s. These are all useful conditional categories (positive, negative, or within the prespecified margin), **not all signed graph edges**. Within-margin does not mean exact absence. [Compact aggregate counts and input/output fingerprints](affine_moment_dev.json). The generator reproduces the exact synthetic inputs and oracle without relying on external data.

Independent first qualification: 84 coefficient outcomes, projected orthant41 → stronger joint affine49 → subdivision49, zero wrong decisions and zero exclusions. The strongest same-information independent reference ties the candidate. **Do not promote subdivision as a demonstrated superior default** despite its substantial disclosed passive-map improvement. Known affine calibration supplies structured information absent from raw historical passive graph coverage. Independent per-mode outcomes are reported separately when available.

## Constructive ambiguity

A separate exact helper enumerates admissible vertices, centroid and bounded convex interior points of the *same* calibrated nuisance polytope. Check each exact symmetric positive-definite Gram world, allowed calibration constraints, and exact rational equation. Report a coordinate only if two actual admissible nuisance worlds yield different practical classes. This establishes genuine conditional non-identifiability under the stated model rather than interpreting an interval or parser refusal as proof. It does **not** count as decision coverage. Failure to find such worlds does not identify. Helper SHA-256 `9cc62853332416150dd9da6e7c1e18cdcc3fa2f5fe12f52a8d9cc5962f2724d5`.

Across the authored passive-map scenarios, 30 of the remaining43 subdivision-unresolved coordinates have constructive incompatible-class worlds. After two calibrated scalar readings, nine of the remaining12 have such ambiguity. Zero contradictions against a previously decisive result. The other coordinates remain unresolved, not proven intrinsically ambiguous. [Illustrative exact worlds, aggregate witness counts and complete-record digest](affine_ambiguity_dev.json).

## Exact tests

    python -m scripts.genesis26_affine_moment_eval
    python -m scripts.genesis26_affine_ambiguity_eval
    python -m pytest -q tests/test_genesis26_affine_moment_bounds.py tests/test_genesis25_contrast_acquisition.py tests/test_genesis25_witness_acquisition.py tests/test_genesis24_ambiguity_witness.py tests/test_genesis24_joint_moment_bounds.py tests/test_genesis24_symmetric_bounds.py tests/test_genesis22_orthant_bounds.py tests/test_genesis21_moment_bounds.py

42 selected exact proof, calibration and inherited tests passed, including rational lower-dimensional constraint equality, contradictory observed calibration with no vacuous claim, exact known correlated response recovered beyond the projected independent box, hundreds of rational grid membership/true solution checks, explicit admissible ambiguity worlds and declaration/budget rejection. Correctness lint passed. No source refitting on independent labels, no new runtime dependency, no production edits, no actions, no UI or branch/push.

### Signed conditional support, separately tallied

The same frozen disclosed panel has 81 genuine above-margin signed coefficients and 15 practical-null coefficients per mode. Hash-verified replay distinguishes useful sign support from correct practical-null classification. Passive given supplied map: projected orthant7 signed/0 null, joint affine8/0, subdivision52/1. After two actual scalar calibration readings: projected68/5, joint affine73/11 and subdivision73/11. All methods have zero wrong classifications. Thus the disclosed passive/map gain mainly concerns signs of genuine above-margin coefficients, not declaring unknowns absent. These are *coefficient* signs in the calibrated mathematical model, not unsigned/signed historical graph recovery. [Same-receipt signed-support breakdown](affine_signed_effect_dev.json). Initial secondary signed receipt serialization needed a retry converting NumPy count scalars to JSON integers; core estimators and matched inputs/output hashes remained unchanged.

    python -m scripts.genesis26_signed_effect_eval
