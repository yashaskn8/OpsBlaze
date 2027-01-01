# Which observations can actually identify an origin?

These are offline controlled experiments against Genesis XIX (61c4666), not production authority. No live systems, runtime agent or action path was changed.

## Why 95/128 is near the original information ceiling

The old two-read menu confuses different positive integer origin strengths and shared drift. Its planning step treats each probe's conditional outcomes separately; final attribution correctly refits all observed intervals together. The experimental joint planner carries the same unknown strengths and drift across every prospective read. It merges parameter assignments only if the origin label and the entire vector of admissible bins agree. Bounded per-read error is still allowed. Search is capped and incomplete search is not an attribution. This is minimax support-set planning, not a posterior probability estimate.

The 128 published synthetic cases and original observations were replayed. Even if a chooser sees **every prospective read before choosing**, then picks the best affordable subset, only **99/128** cases have a uniquely identifying subset with at most two reads and cost at most four. Thus at least 29 of the 33 original misses cannot be recovered by changing only the selection policy. This upper bound is not a deployable method.

| Controlled arm | Correct unique /128 | Wrong unique | Actual paid reads | Actual total cost |
| --- | ---: | ---: | ---: | ---: |
| Original marginal lookahead, original menu | 95 | 0 | 157 | 239 |
| Joint lookahead, original menu | 95 | 0 | 155 | 236 |
| Joint plus one fixed extra sensor | 97 | 0 | 160 | 242 |
| Joint plus one designed extra sensor | 101 | 0 | 161 | 242 |

The last two rows change the **supply of measurements**, not the incident population or the two-read/four-cost cap. One additional read specification is offered from a caller-supplied physically admissible menu. Every extra read costs two, uses the same noise and bins, and is optional. In this synthetic experiment only singletons and adjacent pairs on a ring are available; the function neither constructs a path in production nor invokes one. All hypothetical outcomes are drawn before selection; the original 128 case tuples (including all original read values) must match the stock generator. The new method compares worst-branch and mean-branch surviving support counts without seeing the true source or future readings. The fixed extra sensor is the first singleton in the same allowed menu. The code uses a parity check with the original case generator and a separately seeded noise stream for extra probes. No real trace is claimed.

Across three new **development** seeds of the same generator (20770101, 20770102, 20770103; 384 cases total), unique/correct counts were 261 original marginal, 264 joint, 267 fixed-extra and 271 designed-extra. Compared to joint/original-menu the designed arm won 12 and lost 5; it is not monotonic instance by instance. None of these four arms excluded truth or returned a wrong unique origin on these 384. Cases are not data from operating systems.

## Why class search alone didn't lift passive causal coverage

The published passive challenge answered 69/576 (all 69 correct), with 507 abstentions, 144 truncated graph searches and 430 correct shifted-site sets. A correctly localized shift is not the same as a supported causal attribution. The private historical seed was not reconstructed.

A new seed (20270101) using the stock eight-family simulator, unchanged fitting options and scorer, gave 51/576 supported, all 51 correct, and 415/576 exact shift sets. There were 406 latent-ambiguity abstentions, and 119 graph-ambiguity abstentions. In the latter group 87 included normal-confounded pairs, 70 included truncated graph search, 21 disagreed on shift sets, and 64 had an empty estimated shift set; **these counts overlap**. An optional broader covered-arrow reversal traversal of fitted ordinary DAGs, still vetoing latent and feedback flags and disagreeing shifts, **did not add a single supported result**. It is not promoted. A separate 576-case loop-order/family sensitivity run achieved only 60 correct of 62 baseline supported results; this is a separate exposed sensitivity run, not the formal historical panel. Do not generalize 69/69 to perfect causal certainty.

## A genuinely different observation: matched mechanism restoration

The paired estimator answers a narrower question: *which sites have a nonzero direct additive local change?* No passive point estimator can distinguish a disturbance applied at two nodes from the same vector of signals introduced by a shared driver if the observational laws coincide. We constructed 48 such triples: purely local, shared-only and mixed local/shared with the same incident observations. In a controlled simulator, restore each site's local mechanism in a pre-collected matched pair while holding incoming mechanisms, exogenous inputs and the shared drive fixed. A separate sham pair must not exceed the pre-established error bound. These are **not live actions**. The caller, not the function, must establish intervention fidelity, pairing and external validity; matching IDs or small sham differences do not prove that an intervention was valid.

In an acyclic structural model, the before-minus-after reading at that same site is its removed additive local shift, up to the stated measurement-difference error. Intersect these bounded intervals across every block and test whether zero and/or a shift above the declared minimum nonzero magnitude remain possible. A returned set excludes small effects only under this explicit separation assumption. All declared sites and at least two distinct blocks are required. Missing pairs, varied effects inconsistent with the envelope, out-of-bound shams or unverified conditions withhold a complete result. The method cannot establish absence of shared factors, infer arbitrary graph structure, authenticate a producer, or rule out undetected violations of exclusion restrictions.

2,160 restored pairs and 2,160 sham pairs yielded 81/144 complete correct local support sets (26/48 pure local; 28/48 common-only; 27/48 mixed); 63 partial sets; zero incorrect complete sets and zero interval-containment failures. All 144 passive twin rows have competing support explanations by construction. These measurements **must not be substituted for 69/576**. The added observations and different estimand are substantive changes, not free inference gains. Raw trusted paired evidence for the original challenge was not supplied.

## Reproduce

From the repository root, with Python 3.11+:

    python -m scripts.genesis20_route_replay 191304 20770101 20770102 20770103
    python -m scripts.genesis20_route_design_lab
    python -m scripts.genesis20_restoration_lab
    python -m unittest discover -s tests -p test_genesis20_coverage.py -v

The checks include 1,015 exhaustive bounded integer-noise combinations, plus a small independent exhaustive sequential probing oracle. Simulation results and unit checks are not operational deployment qualification.
