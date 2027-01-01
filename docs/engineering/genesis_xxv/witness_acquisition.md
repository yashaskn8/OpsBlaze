# Actual calibrated moment acquisition with feasible-world guidance

**Optional controlled research; no production change, live measurement, causal certificate or new historical graph score.** Earlier qualification found many unresolved coefficient classes have explicit mutually incompatible feasible symmetric PSD worlds. This wave asks whether one extra *actually returned* calibrated scalar observation can settle a class, and whether witness-guided selection improves on a stronger same-information robust selector.

The declared uncertainty relation remains `(S+D) beta=r+v`, componentwise `|D|<=E`, `|v|<=e`. All error, sampling, proxy calibration/overlap, omitted-cause and model uncertainty need independent justification. A declared calibration reference is not authenticated. Every result is conditional, with `certified=False`; no autonomous investigation or remediation is wired in.

## Coordinate observation planner

Each menu item names a single predeclared scalar Gram entry or RHS moment, absolute calibration radius and cost. A valid independent reading y implies the actual moment lies in [y-radius,y+radius]; intersect that exact rational interval with the original budget. Recenter with explicit outward radius compensation for floating rounding. Contradictory actual readings yield unresolved output, not a manufactured sign. Post-observation assessment uses the previous exact-checked orthant method for *all* planner choices and intersects its result with the prior verified coefficient enclosure.

The planner cannot read future values. For each probe, a pair of exact feasible contradictory worlds predicts two possible reading intervals. If their predicted means differ by more than twice the radius they cannot both explain any single measurement return. The allowed measurement output range is covered by four exact uniform bins; the witness method adds at most eight interval endpoints from opposing worlds. Each bin includes all outputs within it, so its hypothetical update uses the union of compatible calibrated true values. Choose smallest worst-case unresolved count, largest guaranteed number of separated witness pairs, smallest worst width, then cost and stable ID. A comparison uses exactly the same menus, costs, final verifier and all possible observation bins, but the strong fixed-grid minimax has no witness-refined boundaries or witness tie-break. Both are finite conservative prospective rankings, not a proof of future information or optimal policy over continuous outcomes.

Calibrated choices require existing declaration fields and immutable named provenance references. Up to four coefficient coordinates and eight menu items are supported, one actual measurement. Unbounded and contradictory outcomes remain unresolved. All menus are predeclared (not selected using benchmark truth).

Frozen source SHA-256 `cef3fb3c8b9ea1f21df254f46339babb5b0b5fa5de5d13418a74b93cf33bc430`.

### Actual equal-cost simulated observations

These are genuine *simulator-produced withheld readings*, not hypothetical reductions in uncertainty centered at the old value. Each true population moment and bounded error was independently generated before the planner made its choice; the selected option alone supplies its actual value. The different strategies see the same menu and each option's same held-back value. No actual operational sensor/data acquisition or measured calibration cost saving is established.

On 24 disclosed panels containing 48 target coefficients:
- Passive: 21 correct decisive.
- Largest radius reduction: 26.
- Static midpoint projection: 27.
- Same-information complete fixed-grid minimax: 28.
- Witness-guided grid: **28**, identical selected option IDs on all 24 panels.
- Every active method uses 20 one-unit readings (four already decisive cases skip acquisition); zero wrong practical decisions and zero actual coefficient exclusions.
- Fixed-grid CPU 32.73 s; witness CPU 48.30 s. With identical selected options, their measured post-read widths also tie.

The independent evaluator ran 28 new panels/66 target coefficients: passive18, radius-mass21, strongest fixed-grid25 and witness25 decisive correct, zero wrong/exclusions. Both strongest grid and witness used 25 actual single-scalar observations; mass used 28. Fixed-grid CPU28.66 s versus witness41.70 s. **Reject witness refinement as an improvement over the stronger grid procedure.** The additional calibrated read itself helps within the controlled measurement model, not a new same-input passive accuracy claim. [Compact authored coordinate replay](witness_acquisition_dev.json).

## Distinct scalar-contrast measurement

A fixed, externally admissible projection vector a with L1 norm <=1 can define **one** scalar observation:
- Cross-moment E[Y (a'X)] = a'(r+v).
- Variance E[(a'X)^2] = a'(S+D)a.

This is physically a single projected scalar moment computed from synchronized measured channels and response, not entitlement to obtain the individual constituent moments at zero cost. The actual ability to obtain a predeclared projection from an equal number of synchronized samples, and its external absolute calibration radius, must be independently established. Menus price one scalar summary as one unit in the controlled simulator; no such operational acquisition channel or price was independently verified.

The previously exact-checked shared symmetric PSD Gram + product McCormick outer relaxation accepts *one* additional observed scalar interval as linear inequalities in its joint variables. The measured RHS projection constrains the weighted sum of moment equations rather than any individual coordinate. The variance projection constrains the shared Gram perturbation. Exact dual residual verification (with finite auxiliary variable boxes) avoids treating numerical LP optima as proofs. Valid one-hot observations can also use the corresponding earlier calibrated coordinate intersection. An unbounded prior without a useful coordinate intersection conservatively retains unresolved status. For example, measuring (beta_1+beta_2)/2=0 in the identity-Gram control does not assert either individual coefficient is zero. Known contradiction returns unresolved. Every proof is conditional on the stated Gram and error model, not a causal certification.

Use the same full outcome-cover method to compare admissible projected measurements with equal one-scalar budgets. Fixed-grid controls choose from the whole projection menu with identical post-observation verification; a coordinate-only comparator is restricted to the declared one-hot menu. The latter is an additional-information comparison, not claiming no extra information.

Frozen contrast source SHA-256 `d24ef05ade5886c096e473ac370cd43761a39f2a151d68211b9adc1090fb0957`.

On 12 new disclosed synthetic panels/24 targets with precomputed withheld scalar observations:
- Passive11 → coordinate-only grid13 → full contrast menu grid13 → full contrast witness13.
- All three active methods take nine one-scalar readings; zero wrong and zero exclusions. Full-menu methods selected the same projected difference on one panel and identical choices on all 12. CPU 16.87 s coordinate grid, 20.32 s full menu grid, 30.97 s witness.
- **No demonstrated extra decisive gain from the contrast or witness tie-break in this authored comparison.** No default adoption. [Compact authored contrast replay](contrast_acquisition_dev.json). The separate independent evaluator controls new qualification.

## Tests and reproduction

    python -m scripts.genesis25_witness_acquisition_eval
    python -m scripts.genesis25_contrast_acquisition_eval
    python -m pytest -q tests/test_genesis25_witness_acquisition.py tests/test_genesis25_contrast_acquisition.py tests/test_genesis24_ambiguity_witness.py tests/test_genesis24_joint_moment_bounds.py tests/test_genesis24_symmetric_bounds.py tests/test_genesis22_orthant_bounds.py tests/test_genesis21_moment_bounds.py

36 focused tests passed, covering exact outward actual-read intersection, exhaustive finite output-bin coverage, actual rational true SPD moment worlds after single scalar readings, contradictions, budget/scope/provenance options, the zero-projection non-identification example, and earlier exact proof controls. Source bytes were frozen before independent scoring, no parameter changes after outcomes. Stronger models remain bounded optional research with measured CPU cost, and both earlier default and historical supported causal coverage remain unchanged.

Independently frozen new contrast menu: 12 panels/24 coefficients, passive5 → one-hot coordinate-grid10 → full contrast-menu fixed-grid11 → witness-refined11 correct decisive. All methods make ten actual one-unit scalar readings and zero wrong decisions/exclusions. CPU 5.39/7.44/13.17 seconds, respectively. Broader predeclared scalar observation access adds just one independent correct decision at equal controlled measurement cost, with no advantage of adaptive witness refinement over the strongest same-information full-grid selector. This is small conditional additional-information utility, not a new historical passive graph metric. Do not promote either witness policy as a default; preserve the matched negative comparisons.

## Menu limits, not another candidate

After the two authored panels were completely scored, revisit *all* already frozen actual observation-bank choices strictly as hindsight analysis. Verify the original input and hidden-bank hashes before examining any outcome. Each offered one-unit read uses the same final verifier as its original panel. Across the coordinate bank, the per-panel hindsight-best achievable **by this verifier** sums to 28/48 and the individual-option union is also 28; strong grid and witness already attain 28. There is no demonstrated remaining selector improvement on this disclosed single-read menu. This is not a proof of the sharp mathematical identified-set ceiling for every possible estimator.

Across the contrast bank, the one-read hindsight verifier ceiling is 15/24 (individual-option union16, not necessarily one-read simultaneous), versus 13 achieved by the selected plans without hindsight. This documents available selection headroom, not a deployable hindsight chooser.

For each initially undecided coordinate the finite witness search also checks whether its same explicit opposing feasible-world pair remains compatible with **every** actual one-read option in the offered menu. Neither authored bank yielded a surviving fixed pair across every offered actual measurement. Therefore this witness test provides **zero** proofs of unavoidable post-read ambiguity across *all* offered measurements. A failure to find a surviving pair does not establish post-read identifiability. It also does not support a claim that no other measurement could resolve remaining coordinates. [Complete diagnostic counts and per-panel records](menu_limits.json).

    python -m scripts.genesis25_menu_limits

No post-result parameter adjustment occurred, and no hindsight outcomes entered either planner.
