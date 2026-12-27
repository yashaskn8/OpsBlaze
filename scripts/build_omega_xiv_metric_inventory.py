"""Discover metric identifiers and link them to explicitly scoped qualification evidence.

An inventory is not a passing gate: unknown definitions, missing baselines, and
unmeasured objectives remain explicit. No evaluation labels are read.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
from pathlib import Path
import re
import subprocess

METRIC = re.compile(r"(?:^|_)(?:accuracy|precision|recall|f1|fpr|fnr|tp|fp|tn|fn|auc|ap|vus|top_?[135]|mrr|mae|rmse|mase|winkler|brier|ece|calibration|abstention|abstained|coverage|latency|throughput|p(?:50|95|99)|duration|elapsed|memory|rss|cpu|pressure|complexity|advisories|vulnerabilities|false_alerts|false_starts|hits|misses|pass_rate|passed|failed|skipped|overlap_events|new_start_events|carried_in|interval_width|mean_width|error_rate|recovery|rollback|contribution|verified|unauthorized|authorization|retry|retries|timeout|timeouts|backlog|dropped|blocked)(?:_|$)", re.I)


def paths(root: Path) -> list[Path]:
    tracked = subprocess.check_output(["git","-C",str(root),"ls-files","-z"]).decode().split("\0")
    return [root / value for value in tracked if value]


def discover(root: Path) -> dict[str, dict]:
    result: dict[str, dict] = collections.defaultdict(lambda: {"artifact_occurrences": 0, "source_occurrences": 0, "example_artifact_paths": [], "example_source_refs": []})
    for p in paths(root):
        rel=p.relative_to(root).as_posix()
        if rel.endswith("METRIC_INVENTORY.json") or rel.endswith("build_omega_xiv_metric_inventory.py"):
            continue
        if p.suffix == ".json" and (rel.startswith("docs/") or "/" not in rel):
            try:
                doc=json.loads(p.read_text(encoding="utf-8"))
            except (OSError,UnicodeError,ValueError):
                continue
            def visit(x: object, loc: str="", rel: str=rel) -> None:
                if isinstance(x,dict):
                    for name,val in x.items():
                        here=f"{loc}/{name}"
                        if METRIC.search(name) and isinstance(val,(int,float,list,dict)) and not isinstance(val,bool):
                            record=result[name]
                            record["artifact_occurrences"] += 1
                            if len(record["example_artifact_paths"]) < 3:
                                pointer={"file":rel,"json_path":here}
                                if isinstance(val,(int,float)):
                                    pointer["observed_value"]=val
                                record["example_artifact_paths"].append(pointer)
                        visit(val,here)
                elif isinstance(x,list):
                    for i,item in enumerate(x):visit(item,f"{loc}/{i}")
            visit(doc)
        elif p.suffix==".py" and rel.startswith(("backend/","scripts/")):
            try: tree=ast.parse(p.read_text(encoding="utf-8"))
            except (SyntaxError,OSError,UnicodeError): continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value,str):
                    name=node.value
                    if len(name)>80 or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",name) or not METRIC.search(name):
                        continue
                    record=result[name]
                    record["source_occurrences"]+=1
                    if len(record["example_source_refs"])<3:
                        record["example_source_refs"].append(f"{rel}:{node.lineno}")
    return dict(sorted(result.items()))



def instruments(root: Path) -> list[dict]:
    """Extract actual statically named OTel instruments, including dotted IDs."""
    found: list[dict] = []
    for p in paths(root):
        rel=p.relative_to(root).as_posix()
        if p.suffix != ".py" or not rel.startswith("backend/"):
            continue
        try:
            tree=ast.parse(p.read_text(encoding="utf-8"))
        except (SyntaxError,OSError,UnicodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node,ast.Call) or not isinstance(node.func,ast.Attribute) or node.func.attr!="add":
                continue
            inner=node.func.value
            if not isinstance(inner,ast.Call) or not isinstance(inner.func,ast.Name) or inner.func.id!="_counter":
                continue
            if len(inner.args)<2 or not all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in inner.args[:2]):
                continue
            labels=[]
            if len(node.args)>1 and isinstance(node.args[1],ast.Dict):
                labels=[k.value for k in node.args[1].keys if isinstance(k,ast.Constant) and isinstance(k.value,str)]
            found.append({"instrument_id":inner.args[0].value,"description":inner.args[1].value,"kind":"monotonic diagnostic count","increment":node.args[0].value if node.args and isinstance(node.args[0],ast.Constant) else None,"label_keys":labels,"source":f"{rel}:{node.lineno}","direction":"not an optimization score without denominator and outcome strata","assigned_worker":"W5/W6","existing_baseline":None,"candidate":None,"qualification":"INSTRUMENT_INVENTORIED_NOT_MEASURED"})
    return sorted(found,key=lambda x:x["instrument_id"])


def canonical(root: Path) -> list[dict]:
    def get(name: str) -> object:
        p=root/"docs/engineering"/name
        return json.loads(p.read_text()) if p.exists() else {}
    sk=get("OMEGA_XIV_SKAB_PAIRED_RESULTS.json")
    ett=get("OMEGA_XIV_ETTH2_PAIRED_RESULTS.json")
    bg=get("TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json")
    nb=get("TITAN_OMEGA_XIII_NAB_INCIDENT_POLICY.json")
    skp=sk["pooled"]; et=ett["results"]["complete"]["primary_channel_scaled"]
    eg=ett["results"]["gap_stress"]["primary_channel_scaled"]
    b=bg["incumbent"]["test"]; c=bg["candidate"]["test"]
    def row(name,definition,direction,worker,source,target=None,baseline=None,candidate=None,scope=None,ci=None,negative=None,disposition="UNMEASURED"):
        return dict(metric=name,definition=definition,direction=direction,assigned_worker=worker,current_implementation_or_receipt=source,research_target=target,existing_baseline=baseline,actual_measured_candidate=candidate,population_scope=scope,confidence_interval=ci,known_weakness_or_negative_transfer=negative,final_disposition=disposition)
    skscope="Same 14 reserved SKAB public runs, 14,929 timestamp-aligned points and 15 events; independent scoring"
    skfile="docs/engineering/OMEGA_XIV_SKAB_PAIRED_RESULTS.json"
    etfile="docs/engineering/OMEGA_XIV_ETTH2_PAIRED_RESULTS.json"
    etscope="Held ETTh2 station; 26 origins × 7 channels × 3 horizons; complete and deterministic gap-stress distinct"
    nbcase=nb["profiles"]["preserve_90pct"]["candidate"]
    out=[]
    for name,definition,direction,key,target in [
        ("detection_precision","TP/(TP+FP)","higher","precision","BGL >=.98; NAB >=.85"),
        ("detection_recall","TP/(TP+FN)","higher","recall","BGL >=.95; NAB >=.80; OpenStack >=.80 on adequate cohort"),
        ("detection_f1","2TP/(2TP+FP+FN)","higher","f1","SKAB >=.85 with controlled FP; Hadoop >=.90"),
        ("detection_fpr","FP/(FP+TN)","lower","fpr","BGL <=.002; NAB <=.05; control SKAB FP"),
        ("false_positive_count","Count of actual negative points predicted positive","lower","fp","reduce at matched recall"),
        ("false_negative_count","Count of actual positive points predicted negative","lower","fn","reduce without excessive false alerts"),
        ("false_alert_starts","Starts outside labeled event windows (distinct pages)","lower","false_starts","reduce at matched event recall"),
        ("event_new_start_hits","Events with a new predicted alert start inside the labeled window","higher","new_start_events","retain/improve"),
        ("detection_latency_seconds","Median seconds from onset to first overlapping alarm; misses separately","lower","median_seconds_to_overlap","reduce at matched event recall"),
    ]:
        out.append(row(name,definition,direction,"W1",skfile,target,skp["incumbent"][key],skp["candidate"][key],skscope,sk.get("run_resampled_micro_f1_delta_percentile_95") if key=="f1" else None,"FPR and false pages regress; no serving promotion","RESEARCH_TRADEOFF_REJECTED"))
    out += [
      row("detection_accuracy","(TP+TN)/(TP+TN+FP+FN)","higher","W1",skfile,"balanced with recall/precision",(1118+8709)/14929,(4294+6125)/14929,skscope,None,"Accuracy alone masks false-alarm burden","RESEARCH_TRADEOFF_REJECTED"),
      row("detection_fnr","FN/(TP+FN)","lower","W1",skfile,"reduce at matched FP",1-skp["incumbent"]["recall"],1-skp["candidate"]["recall"],skscope,None,"False-positive rate increased","RESEARCH_TRADEOFF_REJECTED"),
      row("BGL_precision_recall_fpr","Matched window confusion ratios","joint","W1/W5","docs/engineering/TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json","P>=.98; R>=.95; FPR<=.002",b,c,"4,349 expanded archive windows; not original 1,790",None,"Precision and F1 regressed despite recall gain; original frozen population unavailable","HISTORICAL_EXPOSED_REJECTED"),
      row("NAB_streaming_point_and_event","Unadjusted point confusion, event windows, distinct page starts and latency separately","joint","W1","docs/engineering/TITAN_OMEGA_XIII_NAB_INCIDENT_POLICY.json",{"p":.85,"r":.8,"fpr":.05},{"tp":445,"fp":3179,"tn":226816,"fn":24474,"event_windows":48,"total_events":66,"false_starts":2610},{k:nbcase[k] for k in ("tp","fp","tn","fn","p","r","f1","fpr")},"24 exposed streams / 254,914 points; not 161 segments",None,"Single-state FPR 22.18%; legacy prefix and page-count corrections require new benchmark receipt","HISTORICAL_EXPOSED_REJECTED"),
      row("PR_AUC","Area under precision-recall curve / average precision; use precise artifact implementation","higher","W1/W5","backend/evaluation/ml_quality.py, backend/timeseries_intelligence.py","improve without FP burden",None,None,None,None,"No new comparable final PR-AUC result asserted","UNMEASURED_CURRENT"),
      row("ROC_AUC","Rank-based area under ROC, only when both classes exist","higher","W1/W4","backend/evaluation/ml_quality.py",None,None,None,None,None,"Class imbalance makes PR-AUC more informative","UNMEASURED_CURRENT"),
      row("VUS_PR","Volume under buffered range precision-recall surface; distinguish proxy from original VUS","higher","W1","docs/engineering/TITAN_OMEGA_XII_NAB_RECALL_RECOVERY.json","substantial improvement",None,None,None,None,"Proxy not interchangeable with official metric","UNMEASURED_CURRENT"),
      row("false_alerts_per_asset_day","Distinct false alert starts divided by actual monitored asset-days","lower","W1","backend/timeseries_intelligence.py","reduce"),
      row("RCA_top1","Correct first ranked root / all cases; separate actionable when abstentions count zero","higher","W2","docs/engineering/TITAN_OMEGA_XIII_CAUSAL_INTELLIGENCE.json",{"bank":.75,"telecom":.6,"combined":.7},15/43,18/43,"Historical worker-reported full-modal exposed guarded comparison; original per-case final proof lost",None,"No protected validation; later 3 Telecom missed all","HISTORICAL_REPORTED_NOT_REQUALIFIED"),
      row("RCA_top3","True root in ranked first three / all cases; separately actionable","higher","W2","docs/engineering/TITAN_OMEGA_XIII_CAUSAL_INTELLIGENCE.json",.85,25/43,25/43,"Historical worker-reported exposed full-modal",None,"No improvement","HISTORICAL_REPORTED_NOT_REQUALIFIED"),
      row("RCA_top5","Matching root within first five / all cases","higher","W2","backend/evaluation/causal_rca_engine.py","improve"),
      row("RCA_MRR","Mean 1/rank; missing roots zero; actionable separately","higher","W2","docs/engineering/TITAN_OMEGA_XIII_RECOVERY_STATUS.md","improve",.49603,.53866,"Historical worker-reported exposed full-modal guarded comparison",None,"Original receipt unavailable; no promotion","HISTORICAL_REPORTED_NOT_REQUALIFIED"),
      row("RCA_prediction_coverage","Answered cases / all cases; report abstention separately","higher subject to precision","W2","docs/engineering/TITAN_OMEGA_XIII_RECOVERY_STATUS.md","hold coverage without unsupported certainty",28/43,28/43,"Historical exposed full-modal reported",None,None,"HISTORICAL_REPORTED_NOT_REQUALIFIED"),
      row("RCA_actionable_top1","Correct first choice with non-abstained answer / all cases","higher","W2","docs/engineering/TITAN_OMEGA_XIII_RECOVERY_STATUS.md","improve",11/43,13/43,"Historical exposed full-modal reported",None,"Original receipt lost; no promotion","HISTORICAL_REPORTED_NOT_REQUALIFIED"),
      row("forecast_relative_MAE","Channel-scaled mean absolute error relative to persistence (not raw-unit MAE)","lower","W3/W4",etfile,"improve on matched horizons and gaps",{"complete":et["incumbent"]["relative_mae"],"gap_stress":eg["incumbent"]["relative_mae"]},{"complete":et["candidate"]["relative_mae"],"gap_stress":eg["candidate"]["relative_mae"]},etscope,None,"Clean 3h MAE regressed","MEASURED_RESEARCH_TRADEOFF"),
      row("forecast_interval_coverage","Fraction of actual truths inside 90% prediction intervals","toward nominal .90","W3/W4",etfile,"calibrate",{"complete":et["incumbent"]["coverage"],"gap_stress":eg["incumbent"]["coverage"]},{"complete":et["candidate"]["coverage"],"gap_stress":eg["candidate"]["coverage"]},etscope,None,"Coverage above nominal is not always better","MEASURED_RESEARCH_TRADEOFF"),
      row("forecast_interval_width","Mean prediction interval upper minus lower, channel-scaled here","lower at maintained coverage","W3/W4",etfile,"improve sharpness",{"complete":et["incumbent"]["scaled_mean_width"],"gap_stress":eg["incumbent"]["scaled_mean_width"]},{"complete":et["candidate"]["scaled_mean_width"],"gap_stress":eg["candidate"]["scaled_mean_width"]},etscope,None,"Clean intervals widened","MEASURED_RESEARCH_TRADEOFF"),
      row("forecast_Winkler","Width plus 2/alpha miss penalty beyond interval, channel-scaled here","lower","W3/W4",etfile,"improve",{"complete":et["incumbent"]["scaled_winkler_90"],"gap_stress":eg["incumbent"]["scaled_winkler_90"]},{"complete":et["candidate"]["scaled_winkler_90"],"gap_stress":eg["candidate"]["scaled_winkler_90"]},etscope,None,"Gap 1h Winkler worsened","MEASURED_RESEARCH_TRADEOFF"),
      row("forecast_MAE","Mean absolute forecast error in measured channel units; aggregate only with proper scale","lower","W3/W4",etfile,"improve",None,None,etscope,None,"Per-channel detail in artifact; do not average incompatible units","MEASURED_PER_CHANNEL_SEE_RECEIPT"),
      row("forecast_RMSE","Square root of mean squared forecast error; here normalized to persistence","lower","W3/W4",etfile,"improve",{"complete":.97991,"gap_stress":1.00508},{"complete":.98031,"gap_stress":.98439},etscope,"Both paired week-origin confidence intervals include zero","Clean RMSE regressed; no population-level gain","MEASURED_RESEARCH_TRADEOFF"),
      row("forecast_MASE","MAE scaled by in-sample naive forecast error, denominator nonzero","lower","W3/W4",etfile,"improve",{"complete":1.40023,"gap_stress":1.41529},{"complete":1.39283,"gap_stress":1.38835},etscope,{"complete_delta_95":[-.02932,.00712],"gap_delta_95":[-.07039,.00691]},"Both intervals include zero","MEASURED_RESEARCH_TRADEOFF"),
      row("calibration_error","Expected/empirical calibration deviation by documented bins/coverage","lower","W1/W2/W3/W4","backend/evaluation/stats.py","improve"),
      row("Brier_score","Mean squared probability error against binary truth; not arbitrary rank scores","lower","W1/W2/W4","backend/evaluation/stats.py","improve"),
      row("abstention","Non-answers / all eligible cases including failed or missing evidence separately","controlled","W2/W3/W4","backend/collaborative_intelligence.py","reduce unnecessary abstention without unsupported acceptance"),
      row("agent_independent_and_joint_contribution","Paired per-case decision change under individual/joint role ablation","higher positive net","W3","docs/engineering/TITAN_OMEGA_XIII_AGENT_ABLATION.json","representative all roles","322 fixed investigations with 19 isolated role failures",None,"14 exposed fixtures; no 20/20 independent-usefulness proof",None,"Some roles abstained/no measured change","PARTIAL_HISTORICAL"),
      row("evidence_verification","Correctly supported recommendations retained, unsupported rejected, counts separately","higher","W3","docs/engineering/TITAN_OMEGA_XIII_EXPANDED_RECOMMENDATION_QUALIFICATION.json","all legitimate retained and unsupported rejected",{"valid_accepted":120,"unsupported_rejected":0},{"valid_accepted":120,"unsupported_rejected":135},"120 pre-existing controlled cases; 135 wrong-target controls",None,"15 other recommendations not independently adjudicated","MEASURED_CONTROLLED_HISTORICAL"),
      row("vulnerability_applicability","Exact affected ecosystem/version and evidence provenance match, TP/FP/FN/TN over defined fixtures","higher","W4/W3","backend/vulnerability_intelligence.py","zero unsupported compromise claims"),
      row("authorization_correctness","Allowed and denied contract cases with no unauthorized effects","higher","W5/W6","tests/test_api_authorization_matrix.py","all relevant tests pass"),
      row("simulator_recovery","Verified successful correct-operation outcome / controlled recovery cases","higher","W3/W5","docs/engineering/TITAN_OMEGA_XIII_AGENT_RESOURCE_RECOVERY.json","preserve and improve",6/15,15/15,"Local simulator control cases only",None,"Not actual infrastructure recovery","MEASURED_CONTROLLED_HISTORICAL"),
      row("rollback_correctness","Restore only exact operation-owned prior state; count legitimate and stale denies","higher","W3/W5","tests/test_omega_xiii_recovery_attribution.py","all controlled tests pass"),
      row("throughput","Completed representative operations per measured second","higher at matched resource use","W5","backend/benchmarks/local_capacity.py","improve"),
      row("latency_p50_p95_p99","Quantiles of measured end-to-end latency on defined representative workload","lower","W5","backend/benchmarks/scale_profile.py","reduce without throughput/correctness loss"),
      row("memory_consumption","Measured RSS or defined heap bytes at stated load","lower bounded","W1/W5","backend/benchmarks/scale_profile.py","bounded predictable resource use"),
      row("cpu_consumption","Process CPU time or normalized utilization on matched workload","lower at matched correctness","W5","docs/engineering/TITAN_OMEGA_XIII_VALIDATION_FRONTIER_PERFORMANCE.json","improve"),
      row("database_pressure","Connection/transaction/lock/load measurements as separately defined","lower at matched throughput","W5/W6","backend/benchmarks/paired_simulator.py","reduce"),
      row("test_coverage","Statement/line coverage from configured tool, not pass rate","higher meaningful","W6","pyproject.toml","measure exact final revision"),
      row("branch_coverage","Executed branches / total instrumented branches","higher meaningful","W6","pyproject.toml","measure exact final revision"),
      row("complexity","Function-level cyclomatic complexity / algorithmic order, not arbitrary LOC score","lower where justified","W5","backend/telemetry_intelligence.py","measure real algorithm savings"),
      row("dependency_security","Known advisory count within pinned audited graph and date/scope","lower","W5/W6","docs/engineering/TITAN_OMEGA_XIII_INTEGRATED_DEFENSIVE_RESCAN.json","zero qualifying unresolved findings"),
      row("regression_pass_rate","Passed unique test nodes / selected test nodes; setup errors/fails/skips separate","higher","W6","docs/engineering/TITAN_OMEGA_XIII_RECOVERY_STATUS.md","zero unexplained failures",2454/2456,None,"Previous exact-source historical worker-reported count, 1 native fail and 1 setup error later passed",None,"New cumulative exact source pending","CURRENT_UNMEASURED"),
    ]
    return out


def main() -> None:
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,default=Path.cwd())
    ap.add_argument("--output",type=Path,required=True)
    a=ap.parse_args(); root=a.root.resolve()
    keys=discover(root)
    rows=canonical(root)
    result={"schema":"omega-xiv-metric-inventory-v1","source_revision":subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip(),"scope":"Canonical requested metrics and discovery index of metric-like numeric keys across tracked JSON reports and Python literals. Includes heterogeneous populations, proxies and aliases. Discovery is not proof of semantic equivalence or complete instrumentation. Missing current baseline/candidate/CI is not measured or passed, no cross-population comparisons.", "canonical_count":len(rows),"discovered_key_count":len(keys),"canonical_metrics":rows,"discovered_metric_keys":keys,"runtime_instruments":instruments(root)}
    a.output.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n")
    print(f"{len(rows)} canonical entries, {len(keys)} discovered metric-like keys")
if __name__=="__main__":main()
