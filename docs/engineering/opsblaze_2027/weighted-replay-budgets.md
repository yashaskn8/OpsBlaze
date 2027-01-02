# Can the remaining budget settle this local replay?

A complete explanation and one useful repair are different deliverables. A local
comparison can also cost more than its neighbor. Given fixed positive additive
prices for every bounded comparison, the read-only
`backend.evaluation.costed_replay.assess_costed_replay` reports the attainable
minimum and optimal guaranteed cost for each deliverable. It does not change
which comparison OpsBlaze selects, authorize a repair, or convert conditional
evidence into a physical-cause claim.

For example, suppose single repair A failed, while AB and CD each restored all
postconditions. Testing C or D costs 1; all other comparisons cost 5. With four
candidate inputs and maximum width two, the additional cost bounds are **1–2
for a new verified minimal repair**, but **7–27 to resolve every alternative**.
A successful C gives a new witness in one unit. If C and D both fail, the
already observed CD becomes a verified minimal repair in two. This does not
assume any untested combination succeeds.

These bounds require the previously matched replay context, a measured failed
baseline, fixed additive pricing and definitive future observations. A prior
indeterminate observation is not silently retried. `None` for the minimum means
impossible; `None` for the guaranteed bound means some compatible outcome can
preclude the goal. An existing certificate never counts as a new one. No model
supplies probabilities for unobserved repairs.

## Why the bounds are sharp

To complete the full explanation, every inclusion-minimal unattempted possible
row must be measured. Having every such row succeed excludes their proper
supersets, while an all-negative continuation can require all remaining possible
rows. Summing their prices gives the weighted counterparts of the existing
completion bounds. An unresolvable previously indeterminate comparison retains
its original impossibility condition.

For a new certificate, a possible candidate must have all its missing strict
subsets tested, and its own result if not already successful. Let those missing
subsets fail and the candidate succeed: the least such price is attainable. A
guarantee must also work if every future comparison fails. On that path some
already measured success must have its full subset debt settled. Conversely,
test the missing subsets of the cheapest such success in ascending width: the
first successful subset is minimal, or they all fail and the measured success
is minimal. Previously indeterminate strict subsets block the proof. The bounds
are conditional facts about a finite replay table, not an execution plan.

## Retained negative result

We rejected a scheduling heuristic that prioritizes affordable proof closures.
The development population applied one matched budget cap to each trajectory;
unspent budgets were not treated as successful investigations. It found at
least one certified repair in 65/240 cases versus 59/240 and 70 versus 67
certified alternatives, but both explained only 1/240 cases completely. In the
logged-success family it found 35 rather than 38 alternatives. An independent
80-case evaluation also rejected it: 57 versus 60 complete true repair sets,
73 versus 76 verified cuts, and 908 versus 970 cost units consumed. The saved
cost did not justify the lost explanations. There is **no investigation accuracy
improvement claim**. The incumbent selector is untouched.

Run the offline development comparison from the repository root:

    python -m scripts.qualify_costed_replay

The independent bound check compared 256 exact bound pairs (512 endpoints)
with full Boolean completion and adaptive decision-tree enumeration across
128 controlled partial states. This is exact conditional budget validation,
not accuracy on production incidents or measured wall-clock savings.
