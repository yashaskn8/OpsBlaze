# Preregistered OpenStack distinct-signature study (passive, offline)

[Publisher](https://github.com/dessertlab/Failure-Dataset-OpenStack/tree/df5824e0433848436c390aa8c4c57099ec2ae0a2);
[Cotroneo et al., JSS 2021](https://doi.org/10.1016/j.jss.2021.111043).
Use only SEQ.tsv matrices of recorded event counts, not publisher-derived
anomaly flags, LCS outputs, scripts, APIs, or excluded outcome labels. Every row
is one inventoried laboratory experiment. Labels describe workload impact;
they are not natural incident prevalence, identity compromise, or VM-level
delay. No time per row or event order is supplied by this representation.

For each DEPL, NET, STO matrix parse nonnegative integer counts. Canonical
group digest = SHA256(UTF8("opsblaze-os-events-v1") || NUL || UTF8(workload) ||
NUL || full row serialized as contiguous little-endian signed 64-bit integers).
First eight digest bytes, interpreted unsigned big-endian, modulo five:
0,1,2 = fit, 3 = calibration, 4 = reserved evaluation. All identical event
vectors must stay together; store generation-independent row offset plus
digest for audit. Fit separate models because feature vocabularies differ.
Signature grouping is stricter than random rows, not a guarantee against shared
fault or experiment families. Do not resplit an inconvenient population.

An independent reviewer imports only aligned development labels after group
membership is pinned. No-failure classes: 6 for DEPL, 4 for NET and STO
(publisher dictionary); other documented classes are failures. Keep evaluation
labels separate until predictions are sealed. Each training signature has equal
total sample weight; balance the two classes using weighted fit masses. Both
arms use the same log1p full count matrix standardized by weighted training
statistics (unit variance floor handled by StandardScaler). The comparator is
L2 logistic regression (C=1, max_iter=500). Competing nonlinear model is fixed
histogram gradient boosting (80 iterations, 15 leaves, min_leaf=5, learning
rate .07, L2=1, no early stopping, seed 42). Maintained implementation:
[scikit-learn ensembles](https://scikit-learn.org/stable/modules/ensemble.html).
Hypothesis: meaningful combinations of missing/excess events produce interactions
that a linear log-frequency model cannot separate. The comparator is not the
incompatible old VM-instance timing detector or a frozen incumbent on this corpus.

Both select maximizing point F1 on calibration subject to point FPR <=5%, ties
prefer higher cutoff (no feasible positive result = abstain). Unseen cases
must all be included; insufficient fit/validation classes is explicitly
unqualified, not reason to select another fold. Request micro and per-workload
confusion, P/R/F1/FPR, macro AP/ROC-AUC, signature-clustered uncertainty,
and CPU/RSS costs. No timed latency, field precision, production substitution,
or actual failure interventions can be inferred from aggregated count rows.
