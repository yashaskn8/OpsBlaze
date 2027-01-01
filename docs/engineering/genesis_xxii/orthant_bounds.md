# Exact-checked orthant outer bounds and prospective evidence choice

**Optional conditional research. No runtime/default changes.** The earlier verified componentwise contraction bound safely retains every coefficient compatible with a declared matrix and right-hand-side uncertainty budget. Its axis-aligned box can be much wider than the set of simultaneously compatible coefficients. This follow-on tries to tighten that box using joint constraints rather than forcing another point estimate.

The uncertainty contract is unchanged:

    (S + D) beta = r + v, abs(D) <= E, abs(v) <= e.

Every solution necessarily satisfies `abs(S beta - r) <= e + E abs(beta)`. For a fixed coefficient sign vector s, `abs(beta)=diag(s) beta`; hence these inequalities and the orthant signs form a linear polytope. The polytope relaxes cross-row/symmetry constraints on the unknown perturbation, so its union across orthants may over-enclose the actual symmetric moment problem. It never establishes a sharp identified set merely by solving a relaxed LP. Optionally supplied linear structural inequalities are accepted only as mathematical assumptions that must be independently justified, not guessed from observed correlations.

Start with the earlier exact-checked componentwise outer box. Enumerate sign patterns consistent with it, at most eight coordinates/128 orthants. Per relevant coefficient and orthant, SciPy HiGHS proposes a linear-programming optimum. Its numerical dual is **only a proposal**. With multiplier y >= 0 for A beta <= b, the exact residual d = c - A' y implies

    c' beta <= b' y + max(d' beta over the previous verified box).

The tightener calculates this with exact rational arithmetic on the submitted numerical values. When there is no finite prior endpoint to bound a residual, it can reconstruct an exact nonnegative dual from the proposed support; otherwise the old unbounded endpoint remains. An infeasible LP status does not discard an orthant without an exact-checked Farkas-style negative upper bound on zero. Unresolved or oversized problems retain the previous envelope, and an inconsistent declared region returns all-real uncertainty rather than vacuous causal truth. Take the coordinatewise outer hull across all retained orthants. Outward rounding preserves bounds. Corrupt numerical LP multipliers were tested and cannot exclude actual feasible coefficients merely by claiming an optimum.

This assumes complete externally justified componentwise uncertainty budgets, including sampling, proxy correlation/systematic calibration, residual omitted common cause and model error, and a consistent coefficient/lag basis. Independently provided structural claims must really hold. The mathematics checks **conditional** consequences only; it does not authenticate provenance, prove true sensor independence or establish causal identification. `within_margin` does not prove exact edge absence. Every response has certified=false. There is no live evidence collection, operational action, new UI or change to existing defaults.

## Same-information developer comparison

Reuse the exact disclosed 640 population-moment systems from the fourth wave, now scoring all four coefficients in every case (2,560 total) at practical margin 0.10. Uniform, componentwise and orthant methods see the exact same supplied budgets. No structural inequalities are added to this comparison. No true parameter enters estimation.

| Stratum (320 coefficients each) | Uniform useful | Componentwise useful | Orthant useful |
|---|---:|---:|---:|
| Direct | 312 | 316 | 319 |
| Common only | 240 | 241 | 242 |
| Cancellation | 262 | 269 | 275 |
| Overlapping | 102 | 190 | 288 |
| Weak proxy | 0 | 0 | 0 |
| Bounded omitted-confounding | 20 | 43 | 81 |
| Large correlated error | 0 | 0 | 0 |
| Tight calibration | 320 | 320 | 320 |
| **Total** | **1,256** | **1,379** | **1,525** |

All three have zero wrong practical classifications and zero exclusions of the actual coefficients. The orthant enclosure increases correct useful outcomes by **146** over the strongest componentwise envelope (10.59% relative; 5.70 percentage points of the full denominator). It still abstains on 1,035/2,560. All 640 weak-proxy/large-correlated-error coefficients remain unresolved. For the first/direct coordinate alone: 199 → 246 → 279 useful decisions of 640. On the 479 cases where both entire componentwise and orthant boxes are finite, mean per-case summed width ratio is 0.822886 (17.71% smaller); no matched finite summed width increases. These are disclosed model-based coefficient outcomes, **not exact graph recovery or actual sensor calibration.**

[Aggregate metrics and full-record digest](orthant_dev.json). The deterministic seeded generator and scorer reconstruct full arrays; the original full development record was privately preserved. Source freeze: orthant bounder SHA-256 `2d49cc8ad46080c8e07146a4438a738fee4f594d760c85108dac783b9aa62c6c`.

Computational cost increases considerably. On 32 sampled cases (four from each stratum), local Linux CPU median wall time was 0.129 ms uniform, 1.521 ms componentwise, and 44.447 ms orthants; maximum orthant 431.873 ms. Total scoped CPU 0.006, 0.045 and 3.762 seconds respectively. No claim of constant runtime, Windows qualification or free operational assessment. [Timing receipt](orthant_timing.json). Use the slower conditional refinement only as opt-in research; retain the existing conservative domain boundary.

## Independent qualification

The separate evaluator reported **87 → 106 useful correct outcomes across 316 coefficient coordinates** against the earlier componentwise bound, with no wrong decisions and no excluded true coefficients. This is genuinely fresh, independently evaluated conditional moment reasoning, not historical graph recovery. Details are preserved by the independent evaluator.

## Prospective acquisition planner

`genesis22_evidence_plan.plan` accepts named prospective packages only with explicit declared calibration references, bounded cost and componentwise smaller moment-error budgets at the **same fixed moment center and coordinates**. It enumerates budget-eligible alternatives and ranks projected target unresolved count, undecided count, worst target width then cost. No automatic combination or execution. The result is conditional on future measurement actually satisfying the assumed budget; no claim of independently observed accuracy or cost saving from acquiring a sensor. If no checked improvement, there is no selected package. Missing declared calibration, structural provenance or invalid/over-budget packages are not adopted. Unbounded projected widths are reported as unavailable, not nonstandard infinite JSON.

A deterministic test demonstrates that an option reducing the relevant RHS uncertainty is selected rather than a much larger reduction in an unrelated nuisance error. Coefficient uncertainty closes the practical sign gap in that declared hypothetical, while any missing provenance remains unresolved. Source SHA-256 `3aaff43ae0a6f311b7e78e58c1608ef38660f274685a23eee260e325b643d5c3`. The prospective menu comparison remains a separate authored mock calibration experiment; it does not measure actual acquired evidence or human effort.

## Reproduction

    python -m scripts.genesis22_orthant_eval
    python -m scripts.genesis22_evidence_eval
    python -m pytest -q tests/test_genesis22_orthant_bounds.py tests/test_genesis21_moment_bounds.py tests/test_genesis20_regime_graph.py tests/test_genesis20_multiview_graph.py tests/test_genesis20_spectral_graph.py tests/test_genesis18_hidden.py tests/test_genesis18_delay.py tests/test_genesis19_instrument.py

40 selected tests passed, including exact rational containment over 243 symmetric perturbation combinations (two coefficients), conditional structural bounds for weak information, inconsistent declaration refusal, corrupt numerical LP multipliers, unrelated acquisition options and all selected previous controls. Test counts are not accuracy.

The 64 authored same-center prospective menu panels have now completed. Each hypothetical package retains the true population moment budget by construction; each method sees identical package IDs, error arrays and cost. We compare a uniform-bound selector, componentwise selector, largest aggregate budget-reduction selector and orthant selector by evaluating the finally selected hypothetical package with the *same orthant enclosure*. All four make 22 correct direct-coordinate practical classifications, 0 wrong, retain every actual coefficient, and leave 42 undetermined; all have 47 finite intervals. The orthant chooser has three smaller and zero larger target widths than the componentwise and aggregate-budget selectors among the 47 jointly finite cases. Mean paired width ratio is 0.98975 against componentwise and 0.99740 against aggregate budget reduction. This is a small prospective width advantage, **no decision-count improvement**, and no empirical data-acquisition benefit. Seventeen plans select no package rather than spend blindly. [Aggregate prospective score record and full-record digest](evidence_plan_dev.json).
