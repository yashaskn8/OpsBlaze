# Genesis VI accuracy replay

Based on main at `0da4b7923d3bc5f318e80d18c11d2abc8c9127fa`. All comparisons use the same input and answer rosters on both versions. The release changes affect observation and diagnosis. They do not approve effects or change the forecaster.

## Where accuracy changed

| Population | GitHub baseline | Candidate | Scope |
| --- | ---: | ---: | --- |
| Split network records, signal recall | 410/533 (76.92%) | 533/533 (100%) | Real readings in simulated layouts |
| Split network records, exact windows | 38,092/38,214 | 38,214/38,214 | Zero extra flags in either run |
| Packed network records, exact windows | 38,214/38,214 | 38,214/38,214 | Same readings |
| Exact service and fault sets | 528/864 (61.11%) | 816/864 (94.44%) | Targeted synthetic mechanisms |
| Exact small-fleet reviews, per profile | 16/44 | 44/44 | 0–236 failing assets |
| Exact large-fleet reviews, per profile | 0/32 | 32/32 | 263–1,985 failing assets |

### Missing fields

The [RIPE Atlas archive](https://atlas.ripe.net/measurements/1001/) supplied 48,062 rows from three five-minute UTC windows. The projection kept 47,836 in-window counter readings with valid counts, grouped by probe and date. The [Atlas format](https://ui-00.prod.atlas.ripe.net/docs/apis/measurement-result-format/version-1/) distinguishes packets sent, replies and maximum RTT. The 532 affected windows contain 529 loss signals and four high-latency signals. One contains both. In the split layout the baseline missed 119 loss and four latency signals in 122 windows. Signal F1 rose from 0.8696 to 1.0000. The three separate windows recovered 38, 47 and 38 signals. Four latency examples support only a narrow conclusion.

The existing analytics route calls `security_analytics.analyze`. One absent value used to remove a field from the exact aggregate, erasing a threshold crossing observed in another record. Known nonnegative sums and maxima can establish a lower bound. Only absolute one-sided rules consume that bound. Exact features, deviations, forecasts and shadow predictions still require complete measurements. A handler check returned both network signals with execution and promotion disabled and rejected a foreign tenant with HTTP 403.

The separate network role already retained these observations. On an additional replay of the split layout, each agent profile identified all 532 affected windows in both versions. This change closes a discrepancy between the analytics route and the network role. Ground truth is a measured threshold predicate, with no independent incident diagnoses. No new network probes ran.

### Diagnosis

The investigator previously added generic HTTP, log and latency evidence, even when one failed request could explain all three. With uncontested local measurements it now counts the strongest generic symptom and preserves all citations. Scores remain ordinal. The live workflow can stop before observing every source and still requires review. The analyzer replay supplies complete case inputs directly.

| Synthetic group, 144 cases each | Baseline exact | Candidate exact | Direct rule | Direct with generic fallback |
| --- | ---: | ---: | ---: | ---: |
| Healthy | 144 | 144 | 144 | 144 |
| Generic only | 144 | 144 | 0 | 144 |
| Stale witness | 96 | 96 | 0 | 144 |
| Single witnessed fault with symptoms | 0 | 144 | 144 | 144 |
| Local fault plus separate downstream timeout | 0 | 144 | 144 | 144 |
| Witness only | 144 | 144 | 144 | 144 |
| **Main panel** | **528** | **816** | **576** | **864** |
| Supplementary disputed witness | 144 | 144 | 0 | 0 |

Micro precision, recall and F1 for service–mechanism pairs changed from 78.57%, 61.11% and 0.6875 to 100%, 94.44% and 0.9714. All 48 remaining misses are mandatory abstentions for stale primary PostgreSQL observations. The simple fallback won on the main panel because it returned an application failure even there. It failed every disputed control. A genuine simultaneous application defect with only generic symptoms may be masked by an incidental direct measurement. These scenarios exercise resource pressure, contention and configuration mismatch. They cannot establish identifiability under hidden confounding or transfer to new enterprises.

### Fleet size and cost

`AgenticDefenseControlPlane.investigate` now passes the full ranked triage queue to the evidence graph and independent verifier. The earlier first-20 projection discarded known failures. With shuffled metric or log failures plus healthy and future records, the two profiles each recovered 732 → 3,256 of 3,256 small-fleet findings and 640 → 30,712 of 30,712 large-fleet findings. No extra operational referrals occurred. These are failures explicitly present in the inputs. A direct selection of eligible failure records also recovers them. The profiles share data and their results must not be added together. No superiority of a multi-agent detector is established.

Each expanded review requires primary bindings for all grouped subjects above 256 assets. A review can now cover up to 2,000 assets and 4,096 nodes. Only one node per distinct bound primary record is outside the 2,048-node analysis allowance. The 100 references per claim, 10,000 total references, deadlines, cancellation, and all-or-nothing response on overall overflow remain in effect. Existing evidence display limits still apply.

Additional boundary probes completed at 4,096 nodes and returned no partial findings at 4,097. Two aliases of a single measurement counted as one distinct primary. The first expansion accepted 1,800 records on 257 assets and rejected the same volume on 256. Separating primary records fixed this. Regressions exercise 255, 256 and 257, and a further 12 shuffled sizes from 228 to 1,983 assets per profile retained all 22,950 operational receipts across 8,025 assets. These are additional checks after review.

Indexing claims and challenges by asset, then observations by role and asset within each verification, removed two repeated full scans. The median of five local 2,000-failure investigations went from 891.50 ms with full unindexed review to 314.24 ms with the graph index and 273.58 ms with both indexes. These development timings preceded the last guard refinement. Against the original truncating baseline, the full larger-fleet replay used **more** CPU, 7.05 → 10.86 seconds for both profiles including generation. For split telemetry, 155 batches of at most 250 assets each ran three times through the analyzer directly. The 465 calls excluded HTTP handling and measured 3.50 → 3.96 ms median and 5.07 → 5.39 ms p95, with maximum per-call Python allocation peaks of 310,587 → 356,065 bytes. Timings are local observations subject to machine load.

A separate 2,000-asset comparison on the final source measured 15 calls after one warm-up per version. A separate call measured Python allocations with `tracemalloc`. Latency and memory increase as more findings reach the verifier.

| Core review at 2,000 metric failures | Baseline | Final |
| --- | ---: | ---: |
| Reviewed assets | 20 | 2,000 |
| Verified citations | 20 | 2,000 |
| Invalid citation entries | 1,980 | 0 |
| Median elapsed | 145.81 ms | 267.24 ms |
| p95 elapsed | 169.88 ms | 318.69 ms |
| Peak traced bytes | 12,464,693 | 18,432,007 |

The default 2,001-event request was refused. Input limits are independent of how many admitted assets the graph can review.

## Reproduction and limits

The three parallel reviewers covered collective reasoning, causal diagnosis and the simulator qualification boundary, followed by cross-checks of graph behavior and both score panels. The coordinator scored the pinned runtime modules. All used one Windows environment. This provides procedural separation only. See [the design and source hashes](design.json), [archive](atlas.json), [investigator](investigator.json), [disputed controls](disputed.json), [small fleets](collective.json) and [expanded fleets](fleet.json). Each receipt lists the baseline first. Hashes cover the projected inputs, expected sets, decisions, judge and design. The larger fleet panel used a separate seed after the expansion. All earlier panels were exposed regressions during the final reviews and reproduced identical decision hashes.

The paired intervals resample exact-match changes within each reported group 4,000 times. Their units are entire fleets, investigator cases within a scenario, or probe-windows within one date and layout. Probe dependence, repeated templates and shared groups preclude population-level interpretations. A zero-width interval means constant paired changes in that group. Neither the 98% coverage objective nor deployment readiness follows from these results.

The five score panels use deterministic receipt identifiers derived from service, source, age and fields. An initial full-envelope replay rejected the default randomized identifiers. Stable IDs made both envelopes identical and retained all earlier scored decisions. The separate handler, density, network-role and timing checks are local supplementary measurements outside this recipe.

Run the following in PowerShell with the repository environment on the path. Use an empty ignored `.venv/g6` for a fresh replay. Archive bytes may change, so check source and projection hashes before comparing. Only the pinned previous modules are read from Git. No new worktree is required.

```powershell
python -m scripts.genesis6_atlas
@'
from pathlib import Path
import json, runpy, subprocess, sys
import backend

root = Path(".venv/g6/previous")
spec = json.loads(Path("docs/engineering/genesis_vi/design.json").read_bytes())
for name in spec["source_pairs"]:
    dst = root / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(subprocess.check_output(["git", "show", spec["base"] + ":" + name]))
backend.__path__.insert(0, str(root / "backend"))
import backend.investigator
backend.investigator.__path__.insert(0, str(root / "backend/investigator"))
sys.argv = ["judge", "all", "0"]
runpy.run_module("scripts.genesis6_accuracy", run_name="__main__")
'@ | python -
python -m scripts.genesis6_accuracy all 1
python -m scripts.genesis6_accuracy compare
```

Local results are written under `.venv/g6/results`. The tracked receipts contain aggregate scores and digests only.


## Windows qualification

Tested on Windows 11 with Python 3.12.10, 16 logical processors, 15.78 GiB RAM and about 21 GiB of free storage. The full native run enabled the PostgreSQL and Temporal markers with an isolated database, migrations and local Temporal. Three disjoint groups matched the 4,483 collected case IDs by suite and test name. They returned 4,481 passes and two existing skips for POSIX trace-opening semantics. The final density correction then reran the 108 affected files and passed all 1,137 cases including the three new boundary cases. Across runs 4,484 unique cases passed and two POSIX cases skipped. No CI workflow results were used.

The last consistent whole-backend coverage measurement before capacity expansion was 34,717/36,939 statements (93.98%) and 12,204/13,966 branches (87.38%). A later full-run report had line-number drift during guard cleanup and cannot support a final whole-backend percentage. The final affected-file run covered 799/819 statements (97.56%) and 415/440 branches (94.32%) of the collaborative module. No coverage exclusions changed. The 98% goals remain open.

The simulator's read-only conformance check and digest helpers now live separately from the lab runner, removing the gateway import cycle. The old module reexports the public names. All six import contracts passed, with zero Python cycles. The migration check reported 64 migrations and one head. Compilation, required Ruff checks, Bandit at medium or higher severity, qualification alignment and the tracked-secret scan passed. All changed Python files passed Ruff. A broader optional scan still found nine loop-variable warnings in five unchanged Genesis V research scripts.

The frontend build, 72 Node tests, dependency boundaries, packaged accessibility checks and runtime npm audit passed. A locally built wheel installed offline without dependency resolution. With optional ML, external AI and MCP imports blocked, it verified 1,500 assets in the extended profile, detected both split network signals and returned the configuration mismatch without granting execution. A malformed flow fixture without a peer was rejected by the existing validator before the valid replay.

External production gates, real-world causal transfer and Linux-specific qualification remain open.
