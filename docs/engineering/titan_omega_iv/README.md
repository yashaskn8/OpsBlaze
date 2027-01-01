# TrainTicket execution path diagnosis

**Research only.** The strongest retained comparison is an offline known-onset replay. No UI, default ranking, permissions, tenant persistence, external inference or execution behavior changed. The fresh local gain is large but does not transfer uniformly. No production promotion.

## Why 0/13 happened

The [pinned Nezha data](https://github.com/IntelligentDDS/Nezha/tree/d8140101fdb4e7dfb60d3ef9f64706f382b68470/rca_data) supplies span identities and a logger location in a subset of the log headers. Omega III's minute reader collapsed each log to a service, second and severity class. It kept counts of calls with any children but discarded which checkpoints ran inside a particular call. A request can still do downstream work, finish quickly and lose a normally executed branch. In the prior audit only 2/13 affected services showed exception markers, while 12/13 cases had markers elsewhere. Changing the weights on the old error totals could not recover that missing distinction.

The adapter extracts a location from the header without reading the message for evidence. It joins observations on trace, span and normalized service. It uses observed timestamps because minute file names do not describe exact time boundaries. It removes traces spanning onset, groups by operation and local enclosing operation and counts each site at most once per route per trace. Prior calls within the same day supply the reference. Earlier windows can contain other faults. The legacy fallback retains its reference limitations, including 96 first-minute fallbacks. No target, fault type, published answer map or service-specific rule selects a strategy.

The new scorer compares site occupancy given traffic, using conditional hypergeometric means and variances across routes. It checks for another live site and discounts redundant caller losses on shared, observed ancestor paths. This is a ranking heuristic. Correlated sites, reused paths and selective log suppression violate independence or identifiability. The score is not a probability. Missing sites are provisional evidence. A logger filter, deployment or sampling change can look identical. Use only a single tenant, source and instrumentation version per comparison.

## Exposed diagnostic

[Replay receipt](exposed.json) with top-1 credit across all 101 previously evaluated cases. The earlier strongest comparison removed the redundant self-time veto. Its exact prediction digest was checked before grading.

| Strategy | TrainTicket exception | Return | TrainTicket all | All network delays | Online Boutique | All |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original adaptive | 0/13 | 3/11 | 18/45 | 23/30 | 49/56 | 67/101 |
| Previous no-veto | 0/13 | 8/11 | 29/45 | 30/30 | 51/56 | 80/101 |
| Path first | 12/13 | 9/11 | 41/45 | 29/30 | 51/56 | 92/101 |
| Existing latency first, then service site loss | 10/13 | 8/11 | 36/45 | 30/30 | 51/56 | 87/101 |
| Existing latency first, then operation site loss | 9/13 | 10/11 | 37/45 | 30/30 | 51/56 | 88/101 |
| Existing latency first, then path | 9/13 | 9/11 | 39/45 | 30/30 | 51/56 | 90/101 |

The first combined proposal failed the [frozen protocol](protocol.md) by losing one delay. The latency-first comparisons are post hoc. They reuse the existing latency selector unchanged. The path variant gained ten hits and lost none against the no-veto comparison, with top-3 moving from 83 to 93 and MRR from 0.8145 to 0.9100. Its 9/13 has a descriptive 95% Wilson interval of 42.4–87.3%. Using only the immediately preceding partial window dropped this to 4/13. A simple service-level site drop alone found **13/13** exceptions, but only 23/45 overall. This is evidence for preserving site identity, not proof that complex synthesis is necessary. Online Boutique lacked matching headers and retained the old fallback. The path-only referral count was 21/45 on TrainTicket.

### Timing and counterexamples

On the 13 exception cases, the path channel itself abstained once (basic). On three other cases the existing latency decision displaced a correct path ranking (travel2, route and price). Disabling the latency decision across the board would lose a genuine network-delay hit. A changed logging location does not prove the service caused the failure.

For a retrospective [pre-onset check](pre_onset.json), compare each TrainTicket pre-onset subset to the accumulated earlier subsets that day **before** adding it to the reference. Two first events had no prior reference. The path rule referred 19/43 comparable windows, simple service loss 43/43 and the exploratory two-sided rule 4/43. The latter produced no exception referrals on the 13 post-onset cases. It cannot replace the loss channel here.

Comparing the published text time parsed as UTC against the numeric injection epoch gives disagreements for 24/28 events on January 29 and 4/17 on January 30. Some are eight hours apart and others differ by a minute. We kept the same text clock as the historical evaluation. Earlier referrals cannot be interpreted as confirmed false positives or as advance warnings. The historical metric fallback can also consume later observations, so these combined rankings are retrospective only.

## Fresh evidence and limits

[Executed SQLite workload](fresh.json) used 256 distinct seeded interventions and 128 controls with no development runs on those seeds. The code executed actual check constraint and missing-table exceptions in memory. The calling tree, workload, logs and failure placement were generated locally. Count abstentions as misses and give tied simple rankings fractional credit. Positive error change found 38/256, service site loss 180/256, operation loss 162/256 and guarded path loss **254/256**. Against the strongest of those three, the gain was 28.9 percentage points with a stratified paired 95% bootstrap interval of 23.8–34.4 points. There were 255 decisions, one wrong and one abstention. Both misses were under request mix shift. No false referral occurred in 64 traffic controls or 64 complete collector outages. Simple rankings have no referral gate. Their control burdens are not matched at equal coverage.

On the Windows host the two joins plus repeated ranking took 4.27 ms median and 6.90 ms p95 per case excluding generation. Process CPU was 7.86 s and peak working set 51,855,360 bytes for the comparison run including baselines. These are single-run observations under concurrent regression load. The measurement used Python 3.12.10. The first receipt records earlier adapter hashes before the exploratory latency-first changes. The workload, scorer, protocol and backend ranking hashes stayed fixed.

[Separate parser challenge](transfer.json) used Python line observations from unmodified gzip, JSON, TOML and INI parsers on new local inputs. The ranker found 30/64 against 40/64 for simple site loss. It abstained on the remaining 34. There were 0/32 stable false referrals and **32/32 false referrals** with a single common site filtered. Those failures disqualify general use. Line events are a different measurement channel from application logs.

[Second, disjoint parser challenge](holdout.json) tested a stricter offline hypothesis after that failure. Require both a rising and a falling site on the same operation. On IPv4, Python syntax, WAV and XML processing it recovered 16/64, all in WAV, against 15/64 for guarded loss and 16/64 for simple loss. It made 0/32 selective-loss and 0/32 stable false referrals. A pure disappearance cannot pass this test. A pure appearance also cannot pass. Some native parser failures leave identical Python line sets. The method needs independent instrumentation such as a reliable per-span outcome and log-delivery counters. No change to the deployed system is justified by this challenge.

Rechecking the sets of executed Python lines by parser and request on those 64 fault windows found the same distinct patterns before and after in all 16 AST and all 16 XML cases. IPv4 introduced new lines without losing the old ones. This distinguishes a limitation of the representation from a limitation of a rule requiring both directions. No holdout-specific correction was applied.

All new populations were executed locally by one operator. The SQLite and parser experiments do not establish accuracy on fresh external incidents. A bounded inspection of the [TrainTicketTrace archive](https://zenodo.org/records/17811972) did not establish compatible per-request logger and span joins or exercised service truth for those samples. No case was inferred from an archive name or scored from a guessed answer.

## Native validation

Importing either older Nezha adapter used to raise the interpreter's CSV field cap from 131,072 to 10,000,000. The first broad run exposed three failures in RCAEval oversized-field handling. The large-field override now runs only in standalone commands. The 108-test affected run passed after isolation and replaying all 101 cases reproduced all grades and prediction hashes. The adapter hashes in the parser receipts precede this command-line isolation.

The final Windows rerun passed 5,463 tests with 13 warnings. Two pre-existing POSIX-only trace-open checks were skipped. Separate native PostgreSQL and Temporal integrations passed 88/88, the historical scikit-learn 1.8.0 group passed 5/5, and the frontend build, 72 Node tests, packaged accessibility and dependency checks passed. All six import contracts held with zero cycles. The native Bandit scan returned zero medium or high findings and no scan errors after the sandboxed duplicate stalled. No hosted workflow was monitored.

## Reproduction

Run the following from the repository root with the existing Windows environment and project import path. Use an isolated shell without another Python tracer for the parser experiments.

- Run `python -m scripts.omega4_score` for the frozen SQLite workload and matched comparisons.
- Run `python -m scripts.titan_path_transfer` and `python -m scripts.titan_path_holdout` for the two parser studies. Python versions can change observed line identities.
- With the prior Omega III Nezha metrics, summaries, minute digests and edge caches present, run `python -m scripts.omega4_nezha`. The explicit `--fetch` flag can retrieve missing pinned public CSVs. The replay checks them against the previous minute hashes. Local files stay under ignored `.venv/o4`. No raw traces or logs are part of these receipts.
