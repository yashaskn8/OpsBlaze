import csv, json, sys
from datetime import datetime,timezone
from pathlib import Path
from backend.timeseries_intelligence import run_nab_streaming_tsbad_evaluation
ROOT=Path(sys.argv[1])
WINDOWS={"realTraffic/TravelTime_451.csv":[["2015-08-09 17:57:00.000000","2015-08-12 20:01:00.000000"]],"realTraffic/occupancy_t4013.csv":[["2015-09-16 00:59:00.000000","2015-09-16 13:19:00.000000"],["2015-09-17 00:20:00.000000","2015-09-17 13:10:00.000000"]],"realTraffic/speed_6005.csv":[["2015-09-16 18:40:00.000000","2015-09-17 16:24:00.000000"]]}
def load(name):
    p='realTraffic/'+name+'.csv'
    rows=list(csv.DictReader(open(ROOT/'data'/p)))
    ts=[datetime.fromisoformat(r['timestamp']).replace(tzinfo=timezone.utc) for r in rows]
    vals=[float(r['value']) for r in rows]
    pairs=[]
    for a,b in WINDOWS[p]:
        a,b=[datetime.fromisoformat(x).replace(tzinfo=timezone.utc) for x in (a,b)]
        positions=[i for i,t in enumerate(ts) if a<=t<=b]
        pairs.append((positions[0],positions[-1]))
    return {"series_id":name,"values":vals,"anomaly_windows_idx":pairs}
v,h,s=map(load,("TravelTime_451","occupancy_t4013","speed_6005"))
print("Input points/windows",[(x["series_id"],len(x["values"]),x["anomaly_windows_idx"]) for x in [v,h,s]])
def no_truth(x):
    return {k:v for k,v in x.items() if k!="anomaly_windows_idx"}
for name,cal,test in [("valid",[v],[h]),("missing_eval",[v],[no_truth(h)]),("both_cal",[v,s],[h]),("missing_cal",[v,no_truth(s)],[h])]:
    try:
        res=run_nab_streaming_tsbad_evaluation(cal,test)
        print(json.dumps({"scenario":name,"threshold":res["val_selected_threshold"],"point":res["unadjusted_point_metrics"],"event":res["event_level_metrics"],"pr_streams":res["pr_auc_eligible_streams"]},sort_keys=True))
    except ValueError as exc: print(json.dumps({"scenario":name,"rejected":str(exc)}))
