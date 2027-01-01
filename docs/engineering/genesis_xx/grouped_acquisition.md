# Grouped evidence acquisition: bounded exact policy

## Scope
This is an offline, conditional finite model of direct resource exposure, not a detector or a claim about empirical victim labels. Existing `genesis23_spillover_worlds` enumerates compatible sparse resource strengths, topology alternatives, coupled shared demand, directed spillover upper bounds and independent feasible service intervals. The new planner consumes that same model without inventing measurements. A grouped action represents a caller-validated atomic bundle of exact readings at a single declared cost. No external measurement is executed. No arbitrary topology or measurement meaning is inferred.

## Correction
Earlier branch-local lexicographic optimization can choose a different origin/exposure tradeoff on a branch whose exposure ambiguity is already below another branch's worst case, then fail to minimize the coordinatewise maxima globally. A disclosed 84-world model with two topology alternatives, overlap, coupled nuisance and spillover yields prior two unit reads worst exposure/origin counts (3,3); exact global policy yields (3,2) at the same two-read cap. An abstract parity control verifies why horizon beyond two can be necessary. Neither is independent field evidence.

The algorithm uses monotonic feasibility recursion: for a candidate pair (E,O), every possible grouped observation outcome must admit a residual policy within cost/depth whose terminal worlds have at most E distinct exposure sets and O distinct origin sets. A binary search minimizes E, then O, then worst aggregate declared cost. By induction on finite remaining cost, this searches the complete policy space within the stated menu and model; deterministic memoization avoids duplicate subproblems. Impossible service values are excluded only after jointly conditioning on every observed reading. Repeated/no-information measurements do not consume policy cost. The policy does not assume a probability distribution over compatible worlds.

The same grouped actions/costs and initial worlds are supplied to a width-per-cost greedy baseline and an exact two-action receding-horizon baseline. Ambiguity objectives are worst-case counts, not estimated accuracy, and both coordinates must be respected globally. Effects on observed truth paths depend on which future observations are genuinely acquired.

## Limits
Maximum four integer cost units, 24 named actions, four distinct typed readings per action, 200,000 supplied compatible worlds, five million declared planning-work units. Search includes access to the actual supplied possible outcomes (not labels). All matched policies are withheld if budget is exceeded. A complete policy is conditional on the declared finite-world model's coverage, transport bounds, supplied measurement semantics, topology alternatives, and correctly accounted shared collection costs. Real physical measurement costs and model completeness require separate validation. More observed evidence is not passive victim detection.

No genuine new DeathStar layout-disjoint field population or verified matched topology source was available this cycle. Historical real deployment scores are unchanged.

## Independent matched control study
W6's independent 48-case controlled population used the same finite worlds, grouped acquisition menu and cost cap for all policies, and an exhaustive Pareto-frontier oracle. All 48 optimal global objectives agreed, and none of the actual truth-path observations excluded the underlying world.

| Policy | Exact exposure | Exact origins | Measured acquisition cost units |
|---|---:|---:|---:|
| No further reads | 9/48 | 11/48 | 0 |
| Width per cost | 40/48 | 40/48 | 105 |
| Strong exact two-action receding | 40/48 | 42/48 | 80 |
| Exact whole-horizon | 40/48 | 42/48 | 80 |

The whole-horizon candidate ties strongest matched comparator for actual exact resolution and acquisition cost, with a small improvement in sums of worst-case possible-set counts (exposure 76 to 75 and origins 58 to 57). This supports exact bounded planning and a modest worst-case assurance improvement, **not** an accuracy improvement against the strongest comparator. Compared only with width-per-cost, exact planning maintains exposure resolution, resolves two additional origin sets and spends 25 fewer declared cost units. The physical meaning/cost of measurements is supplied by the controlled scenario. No real enterprise deployment was tested. Raw private evaluator receipt SHA-256 `e6b662b22b6c88f43f12377efd665306065e2951780c3771deb767710df15b83`; no sealed layouts or answer keys are distributed.

Local disclosed unit suite: six methods passed.
