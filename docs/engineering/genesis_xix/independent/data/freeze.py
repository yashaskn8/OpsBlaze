"""W6-only pre-implementation generative panel; blinded labels. Natural phenomena are not implied."""
import numpy as np, json, hashlib, os, random, sys
from pathlib import Path
root=Path(__file__).resolve().parent
seedfile=root/"seeds.json"
if __name__=="__main__" and not seedfile.exists():
    import secrets
    seedfile.write_text(json.dumps({k:secrets.randbits(48) for k in ("temporal","acq","witness")}))
seed=json.loads(seedfile.read_text())
def temporal():
    rng=np.random.default_rng(seed['temporal'])
    for fam in ('fork','chain','filtered','service_memory','latent_fork','mixed','overlap_missing'):
      for rep in range(16):
        n,d=560,5; burn=65; N=n+burn
        x=np.zeros((N,d)); noise=rng.normal(size=(N,d))
        if rep%4==0: noise=rng.standard_t(5,size=(N,d))*.78
        latent=np.zeros(N); h2=np.zeros(N)
        for t in range(1,N):
          latent[t]=.58*latent[t-1]+rng.normal()
          h2[t]=-.31*h2[t-1]+rng.normal()
        edges=[(0,1,2),(0,2,1),(2,4,1)] if fam=='fork' else [(0,1,2),(1,2,1),(2,4,2)]
        if fam=='latent_fork': edges=[(0,1,2),(2,4,2)]
        if rep%2: edges +=[(3,4,3)]
        weights=[rng.uniform(.47,.96)*rng.choice([-1,1]) for e in edges]
        for t in range(4,N):
          x[t]=noise[t]
          if fam=='service_memory': x[t,2]+=.58*x[t-1,2]
          if fam in ('latent_fork','mixed','overlap_missing'):
            x[t,1]+=.86*latent[t-2]
            x[t,2]+=(.75 if rep%3 else -.75)*latent[t-3]
          if fam=='overlap_missing':
            x[t,2]+=.87*h2[t-2]; x[t,3]+=.72*h2[t-1]
          for (u,v,k),a in zip(edges,weights): x[t,v]+=a*x[t-k,u]
        if fam=='filtered':
          for t in range(4,N): x[t,2]=.52*x[t-1,2]+.48*x[t,2]
        if fam=='overlap_missing':
          x[::11,1]=np.nan; x[::19,4]=np.nan
        p=rng.permutation(d); ix={int(j):i for i,j in enumerate(p)}
        yield fam,rep,x[burn:,p].copy(),[(ix[u],ix[v],k) for u,v,k in edges]
def acq():
    rng=random.Random(seed['acq'])
    for i in range(120):
       n=rng.randint(3,8); m=rng.randint(2,6); classes=rng.randint(2, min(4,n))
       labels=[f'D{(j%classes)}' for j in range(n)]; rng.shuffle(labels)
       probes=[]
       for k in range(m):
         obs=rng.randint(2,3)
         masks=[]
         for j in range(n):
           s={str(rng.randrange(obs))}
           if i%4==1: s.add(str(rng.randrange(obs)))
           if i%5==2 and j==n-1: s=set(masks[-1])
           masks.append(sorted(s))
         if i%6==0 and k==m-1: masks=[['1']]*n
         probes.append([f'p{k}',rng.randint(1,3),masks])
       yield [labels,probes,rng.randint(1,5),rng.randint(1,min(4,m))]
def witnessed():
    rng=np.random.default_rng(seed['witness'])
    for fam in ('direct','shared','mixed','none','equivalence'):
      for rep in range(20):
        n=512; e=rng.normal(size=(n+4,7)); z,h,j,u,w,r,v=e.T
        # z is randomized perturbation only if explicitly authenticated; h is a calibrated source only if authenticated
        x=.85*z+.75*h+.45*u
        b=0. if fam in ('shared','none') else (.64 if rep%2 else -.64)
        c=.8 if fam in ('shared','mixed') else 0.
        y=b*np.roll(x,1)+c*np.roll(h,1)+.5*w
        # In equivalence guard, identical copies of observations admit hidden vs direct mechanisms; no exposure/proxy
        if fam=='equivalence':
          x=.8*h+.6*u; y=np.roll(.6*h,1)+.8*w
        yield fam,rep,np.c_[x,y,z,h][4:,:],b,c
if __name__=='__main__':
 H=lambda s:hashlib.sha256(s).hexdigest();J=lambda a:json.dumps(a,separators=(',',':'),sort_keys=True).encode()
 dt=hashlib.sha256();dg=hashlib.sha256();dw=hashlib.sha256();dgw=hashlib.sha256()
 for f,i,x,g in temporal():dt.update(x.tobytes());dg.update(J([f,i,g]))
 for f,i,x,b,c in witnessed():dw.update(x.tobytes());dgw.update(J([f,i,b,c]))
 print(json.dumps({'base':'089b70b7f22f976e984bafcd33697d25130aa318','qualification':'internally_procedurally_separated_not_external','temporal_n':112,'temporal_x':dt.hexdigest(),'temporal_gold':dg.hexdigest(),'causal_n':100,'causal_x':dw.hexdigest(),'causal_gold':dgw.hexdigest(),'acq_n':120,'acq_worlds':H(J(list(acq()))),'seed_sha256':H(seedfile.read_bytes()),'program_sha256':H(Path(__file__).read_bytes())},indent=2))

