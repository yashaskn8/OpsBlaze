# Blind defensive stress test: sparse-history risk on the next archive shard

**Question.** Does the previously frozen sparse-history queue recover more
provider-labelled takeover attempts than the warm-history capped comparator,
at reasonable false-review cost, on the next previously unscored shard? The
0005 result (one of 13, with additional false reviews) is development context,
not evidence for 0006. Re-discovering operational anomalies does not answer this.

**Admission.** Wiefling et al., [dataset and ethics](https://github.com/das-group/rba-dataset),
[study](https://doi.org/10.1145/3546069), [deposit](https://doi.org/10.5281/zenodo.6782156),
CC BY 4.0. HF converted mirror `ersindemirel94/rba-dataset`, revision
`1a695b2438c77898b31010b3d42808d9a5bd5098`, file `default/partial-train/0006.parquet`.
90,414,280 bytes, SHA-256 `0b565ad3135648b1505d887872cfd6a174d561459db4ba3312b2b561db142638`,
1,690,000 rows from Parquet footer. Included without reading outcome columns:
the immediate chronological shard after exposed 0005; earlier repo studies
used 0000/0005/0009. This is **same-provider, previously unscored archive
transfer**, not a new environment, independent custody, or external validation.
There may be users and contexts shared across partitions; the replay starts cold.

**Prediction contract.** `python -m scripts.genesis_login_transfer ARCHIVE OUT`.
Run once on all 1,690,000 ordered rows. Reuse the same baseline threshold and
two closed-hour budgeting algorithms, feature fields, time-ordered histories,
and original fixed tie policy; no training, selection, or tuning on this shard.
Both queues abstain on first/last possibly incomplete hour. Retain every row
including non-referrals/abstentions. Bits 0/1/2 in each ordinal byte respectively
encode uncapped prior warm threshold, capped warm-only queue, capped warm/cold
queue. No user IDs, IPs, raw text, or timestamps in predictions. Account takeover
and attack-IP columns are not requested by prediction code. This is delayed
retrospective analyst referral, **not** real-time login detection or a response.

**Independent scoring.** Freeze source + decision-byte SHA before score access.
A different worker reads only `Is Account Takeover`, ordinal, and the shared
timestamp/success metadata needed for burden stratification. Reject missing
rows, invalid flag bytes, invalid/null truth, nonmonotonic chronology, or
wrong length/pin. Report each arm's 2x2 matrix, precision/recall with intervals,
referrals/1000, FP/1000 negatives, paired wins/losses, false referral cost and
maximum hourly excess over floor(total rows/1000). Distinguish no review from
a claim that an account was safe; these metrics describe referral choices.
For uniform-null comparison use the expected count in a random sample of
successful logins with **the same per-hour referral count** as each capped arm.
No operationally meaningful recall claim from very few positive days or broad
intervals. Where possible report paired day-block uncertainty and number of
positive days; repeated outcomes by account remain a limitation.

**Frozen decision rule.** No claim of superiority unless hybrid has more true
referrals, no worse false referrals per 1,000 negatives, and lower interval bound
on paired day-bootstrap recall difference above zero. Also report trade-offs
and simple matched-budget reference even when this joint rule fails. No promotion
for a single same-provider, privacy-synthesized archive under any outcome.
Publisher-synthesized feature values are not independent forensics; observations
are neither live authentication evidence nor intervention instructions.

**Resource boundary.** Offline, one CPU, bounded existing hour/minute/history
buffers. Record wall/CPU seconds and maximum RSS. One raw file stays private and
is shared by local reference, never committed. Algorithms remain research-only;
no incident, compromise, external acceptance, or effect authority is inferred.
