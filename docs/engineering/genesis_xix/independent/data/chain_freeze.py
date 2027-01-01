"""Independent follow-up phenotype for the stipulated measured S-M-D path only."""
import json,secrets,hashlib,numpy as np
from pathlib import Path
R=Path(__file__).resolve().parent;P=R/'seed_chain.json'
if __name__=='__main__' and not P.exists():P.write_text(json.dumps(secrets.randbits(48)))
def cases():
 rng=np.random.default_rng(json.loads(P.read_text()));n=930
 for f in ('state','filtered','white','weak_link','invalid_scope'):
  for rep in range(20):
   x=rng.standard_t(8,(n,4)); lag=int(rng.integers(1,4));lag2=int(rng.integers(1,4))
   a,b=rng.uniform(.47,1.15,2)*rng.choice([-1,1],2);mem=rng.choice([-1,1])*rng.uniform(.42,.79);ar=rng.uniform(-.38,.48)
   mode='state' if f=='weak_link' and rep%2 else ('filtered' if f=='weak_link' else f)
   if f=='weak_link':b=.05*rng.choice([-1,1])
   for t in range(5,n):
    x[t,0]+=ar*x[t-1,0]; x[t,1]+=a*x[t-lag,0]
    if mode=='state':x[t,1]+=mem*x[t-1,1]
    x[t,2]+=b*x[t-lag2,1]
    if f=='invalid_scope':x[t,2]+=.85*x[t-lag-lag2-1,0]
   if mode=='filtered':
    for t in range(5,n):x[t,1]+=mem*x[t-1,1]
   x=x[80:];dates=np.arange(len(x))
   if rep%3==0:x[rng.uniform(size=x.shape)<.04]=np.nan
   if rep%3==1:
    keep=dates%39!=11;x=x[keep];dates=dates[keep]
   perm=rng.permutation(4);idx=[int(np.where(perm==t)[0][0])for t in (0,1,2)]
   yield f,rep,x[:,perm],dates,idx,(lag,lag2),mode
if __name__=='__main__':
 dt=hashlib.sha256();dg=hashlib.sha256()
 for f,i,x,t,ix,lag,m in cases():
  dt.update(x.tobytes());dt.update(t.tobytes());dt.update(json.dumps([ix,lag]).encode());dg.update(json.dumps([f,i,m]).encode())
 print(json.dumps(dict(n=100,x=dt.hexdigest(),gold=dg.hexdigest(),seed=hashlib.sha256(P.read_bytes()).hexdigest(),code=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())))

