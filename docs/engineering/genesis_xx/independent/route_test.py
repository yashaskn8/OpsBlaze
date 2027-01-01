from pathlib import Path
import os,sys,time,resource,json,itertools,hashlib
from bisect import bisect_left
import numpy as np
H=Path(__file__).parent
sys.path.insert(0,sys.argv[1]);from scripts.genesis19_route_acquisition import PathRead,choose_path
from scripts.genesis20_joint_routes import choose_joint_path
from scripts.genesis19_enterprise_route import bounded_route_origins
def world(d):return [(v,b,tuple(i for i,q in enumerate(v) if q)) for v in itertools.product(range(4),repeat=d) if sum(q!=0 for q in v)<=2 for b in range(3)]
def value(w,p):return w[1]+sum(a*b for a,b in zip(w[0],p))
def filterw(ws,A,lo,hi):return [w for w in ws if all(l<=value(w,p)<=u for p,l,u in zip(A,lo,hi))]
def oracle(ws,menu,e,reads,budget):
 # Independent exhaustive minimax scalar only, not the implementation's bit-mask data structure.
 best=len({w[-1] for w in ws})
 if best<=1 or not reads:return best
 for c in menu:
  if c.cost>budget:continue
  buckets={}
  for w in ws:
   for idx in {bisect_left(c.cuts,value(w,c.path)+n) for n in range(-e,e+1)}:
    buckets.setdefault(idx,[]).append(w)
  nc=tuple(k for k in menu if k.key!=c.key)
  loss=max(oracle(ch,nc,e,reads-1,budget-c.cost) for ch in buckets.values())
  best=min(best,loss)
 return best
rows=[]
for j,z in enumerate(json.loads((H/'route.json').read_text())):
 menu=tuple(PathRead(k,c,tuple(p),tuple(cuts)) for k,c,p,cuts,y in z['menu']);scores={};options=dict(minimum_effect=1,maximum_effect=3,max_faults=2,intercept_limit=2,hypothesis_budget=128)
 outs={k:y for k,c,p,cuts,y in z['menu']};e=z['e'];allw=world(len(z['a'][0]));ws=filterw(allw,z['a'],z['lower'],z['upper']);ow=oracle(ws,menu,e,2,4)
 for name,fn in [('none',None),('xix',choose_path),('xx',choose_joint_path)]:
  cpu=time.process_time();start=time.perf_counter()
  A=list(z['a']);lo=list(z['lower']);hi=list(z['upper']);m=menu;h=[];cost=0;remaining=4;worst=None;err=None;supports=()
  try:
   for r in range(2):
    if not fn:break
    cb=fn(A,lo,hi,m,**options,measurement_error=e,reads=2-r,budget=remaining,basis='frozen-gen-xx',menu_basis='frozen-gen-xx')
    if name=='xix':key=cb.recommendation.next_probe if cb.recommendation else None
    else:key=cb.next_probe
    if r==0:worst=(cb.recommendation.worst_labels if cb.recommendation else len(cb.feasible)) if name=='xix' else cb.worst_labels
    if not key:break
    p=next(p for p in m if p.key==key);i=bisect_left(p.cuts,outs[key]);bounds=[-e-1,*p.cuts,8+e]
    A.append(p.path);lo.append(bounds[i]+1-e);hi.append(bounds[i+1]+e);h.append(key);cost+=p.cost;remaining-=p.cost;m=tuple(q for q in m if q.key!=key)
   orig=bounded_route_origins(A,lo,hi,**options);ref={w[-1] for w in filterw(allw,A,lo,hi)};supports=set(orig.possible_supports)
   if supports!=ref:raise AssertionError('oracle support mismatch')
  except Exception as ex:err=repr(ex)
  scores[name]=dict(correct_unique=len(supports)==1 and tuple(z['true']) in supports,wrong_unique=len(supports)==1 and tuple(z['true']) not in supports,lost_true=tuple(z['true']) not in supports,supports=sorted(supports),h=h,cost=cost,worst=worst,err=err,ms=1000*(time.perf_counter()-start),cpu=time.process_time()-cpu)
 rows.append(dict(id=j,true=z['true'],initial_oracle_minimax=ow,scores=scores))
 (H/'route_results.json').write_text(json.dumps(dict(rows=rows,peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
print({n:sum(r['scores'][n]['correct_unique'] for r in rows) for n in scores})
