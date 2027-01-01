import hashlib,json,os,sys,time,resource
from pathlib import Path
import numpy as np
H=Path(__file__).parent
base=Path(os.environ.get("OPSBASE",os.getcwd()))
mod=sys.argv[1];src=Path(sys.argv[2]) if len(sys.argv)>2 else base
sys.path[:0]=[str(src),str(base)]
if mod=='innov':
 from scripts.genesis18_innovation import innovations as fn
elif mod=='prior':
 from scripts.genesis19_temporal import temporal_hypotheses as fn
elif mod=='causal':
 from scripts.genesis20_spectral_graph import infer as fn
elif mod=='newtemp':
 from scripts.genesis20_temporal import matched_hypotheses as fn
elif mod=='tempb':
 from scripts.genesis20_temporal_local import arbitrate as fn
elif mod=='fullvar':
 from scripts.genesis18_delay import full_var as fn
else:raise ValueError
archive=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
rows=[]
for id,digest in sorted(json.loads((H/'graph_manifest.json').read_text()).items()):
 p=H/(id+'.npz');assert archive(p)==digest;zz=np.load(p)
 a=zz['x'];t=zz['t'];target={tuple(map(int,e)) for e in zz['edges']};sts='hypotheses_only';err=None
 start=time.perf_counter();cpu=time.process_time()
 try:
  # Comparable gap-native inputs: methods lacking timestamps receive regular grid with missing rows;
  # an irregular method never receives timestamps as a privileged hidden-cause feature.
  if len(t) and mod not in ['prior','newtemp','tempb']:
   full=np.full((int(t[-1])+1,a.shape[1]),np.nan); full[t]=a;a=full
  answer=fn(a,6,timestamps=t if len(t) else None) if mod in ['prior','newtemp','tempb'] else fn(a,6)
  if hasattr(answer,'edge_lags'):sts=answer.status;answer=answer.edge_lags
  pred={tuple(map(int,e)) for e in answer}
 except Exception as e:pred=set();sts='exception';err=repr(e)
 dt=time.perf_counter()-start;cp=time.process_time()-cpu
 rows.append(dict(id=id,tp=len(pred&target),fp=len(pred-target),fn=len(target-pred),exact=(pred==target and err is None),pred=sorted(pred),truth=sorted(target),status=sts,exception=err,elapsed=dt,cpu=cp))
 (H/('graphs_'+mod+'.json')).write_text(json.dumps(dict(source=archive(sys.modules[fn.__module__].__file__),rows=rows,peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
print(mod,len(rows),sum(r['exact'] for r in rows),flush=True)
