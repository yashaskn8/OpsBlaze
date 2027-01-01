# Held-out chronological drive forecasting: independent verdict

**No production promotion.** At the prespecified primary alert threshold, adding 29 rolling state features to the 51-feature boosted model did not warn about any additional failures in aggregate. Both warned about 19 of 134. Four failures were gained and four lost (paired device/event bootstrap 95% interval for change in unconditional recall: −4.48 to +4.48 percentage points). The new model generated 38 more verified false alert episodes.

This was a new public Backblaze fleet time window, not a new provider. November 17–30, 2025 was designated before testing. January 1–20 trained the models, March 18–31 was development, and May 1–14 froze all numerical cutoffs. August was previously exposed, not qualification. A separate evaluator acquired November only after confirming SHA-256 `2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6` of the candidate and policy receipt. A clean January fit exactly matched fitted-estimator digest `882c0ba1e9e0cdbbdb8a2413802d979df80ec892253c09e9a081bec213d7dd8e` before final model evaluation; no model was unpickled from an external file. Independent procedural custody within one team, not a third-party study.

## Population and workload

4,719,894 daily records; 338,013 drives; 3,708,529 eligible forecast origins. An independently implemented calendar oracle reproduced all 254 positive, 3,703,479 verified negative and 4,796 unresolved/censored origin labels. An additional 1,011,231 at-risk rows at the end of the window were administratively censored. The three-day task retains all **134** first failures in unconditional recall, including the 26 with no eligible preceding origin. Distinct first failures hit by an actual issued alert episode, not individual high-score days, are counted.

| Frozen alert policy | Failures warned / 134 | Known false episodes | Unresolved episodes | Verified-negative alerts / 1,000 negative rows | Lower episode precision | AP (not event recall) |
|---|---:|---:|---:|---:|---:|---:|
| SMART growth | 9 | 1,131 | 44 | 1.392 | 0.760% | 0.00764 |
| Logistic | 11 | 1,202 | 33 | 1.818 | 0.883% | 0.00670 |
| Existing boosted model | 19 | 2,207 | 42 | 1.850 | 0.838% | 0.00972 |
| State-feature boosted candidate | 19 | 2,245 | 46 | 1.755 | 0.823% | 0.01319 |

All four exceeded their May nominal budget of one false alert per thousand verified negative rows; the realized November rates were not equalized by tuning to test outcomes. At nominal 0.1 and 5.0 budgets the comparison against the existing boosted model was respectively **6 vs 7** and **23 vs 23** warned failures, with **357 vs 348** and **6,659 vs 6,401** known false episodes. Median lead was two days for both boosted models at the primary threshold. The candidate's updated score ordering improved average precision and reduced false *rows*, while issuing more false *episodes*. Its May-calibrated Brier skill was −0.0161 (incumbent −0.0157). None of these secondary measurements imply a gain in delivered incident warnings or a guaranteed future alert budget.

Of 37 eligible failures without a recorded positive error indicator in the relevant readings, the new policy warned about 2 vs 1; 19 of the 37 had incomplete SMART readings. Absence of a recorded flag is not confirmed absence of a precursor. In 23,896 devices not seen in any earlier split, the comparison was 2/10 vs 1/10 with 52 vs 46 false episodes. In three new drive-model categories it was 0/1 vs 0/1. These denominators cannot establish cross-model generalization.

## Audit and replay

The independent calendar/episode checker compared each eligible origin and label and all four primary row/episode ledgers, including nonconsecutive dates, model-epoch boundaries, censoring and alarm cooldowns. It uses the same frozen model scores as the reference evaluator; agreement does not independently validate Backblaze's observed failure labels as a physically exhaustive failure registry. The 14 final member manifests contain date, source and digests, not raw private device IDs. Each released evaluation is now exposed for regression use only.

With the earlier fitting/calibration procedure completed and the 14 selected November days acquired as documented by the forecast worker, run:

```sh
python docs/engineering/genesis_xix/independent/forecast_recheck.py --repo . --cache PRIVATE_CACHE --receipts PRIVATE_RECEIPTS --freeze 2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6 --output independent_forecast_check.json
```

Use a matching numerical environment and one BLAS/OpenMP thread as in the primary recipe. Original aggregate result SHA-256: `ac6403cc44a0ec9db20447de746013ddad47bdc20ae28898a6b1bb4ff1d45ee2`. Independent aggregate cross-check: `6deca248c06a4be644038239491d548de4eaaeaf91d0006941439469ec642f5d`. These digests identify the records; they do not substitute for the substantive checks above.
