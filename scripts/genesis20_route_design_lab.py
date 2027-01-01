"""Development-only new sensor menu experiment. All offered reads are simulated; no on-demand infrastructure."""
import json
import random
from collections import Counter
from .genesis19_route_acquisition import PathRead
from .genesis19_route_lab import cases
from .genesis20_route_replay import rollout
from .genesis20_route_design import design_path


def augmented(seed):
    """Replicate the published generator to add independently drawn potential readings.
    Cross-check the entire old tuple at every case; never alter its RNG stream.
    """
    rng=random.Random(seed)
    independent=random.Random(f"ring-telemetry-v1:{seed}")
    for reference in cases(seed):
        n=rng.randint(3,5)
        origin=tuple(sorted(rng.sample(range(n),rng.choice((0,1,1,2)))))
        strength={i:rng.randint(1,3) for i in origin}
        drift=rng.randint(0,2)
        err=rng.choice((0,0,1))
        def draw(n=n):
            return tuple(rng.randint(0,1) for _ in range(n))
        def true_read(path, drift=drift, strength=strength, origin=origin):
            return drift + sum(strength[i]*path[i] for i in origin)
        past=tuple(draw() for _ in range(3))
        observation=[true_read(p)+rng.randint(-err,err) for p in past]
        lo,hi=tuple(y-err for y in observation),tuple(y+err for y in observation)
        cuts=(0,1,2,3,4,6)
        menu=tuple(PathRead(str(i),rng.randint(1,3),draw(),cuts) for i in range(5))
        recorded={p.key:true_read(p.path)+rng.randint(-err,err) for p in menu}
        fails=rng.choice(menu).key
        if (origin,err,past,lo,hi,menu,recorded,fails)!=reference:
            raise AssertionError("original population not preserved")
        allowed=[]
        for j in range(n):
            for size in (1,2):
                path=tuple(int((i-j)%n < size) for i in range(n))
                allowed.append(PathRead(f"ring-{j}-{size}",2,path,cuts))
        bank={p.key:true_read(p.path)+independent.randint(-err,err) for p in allowed}
        yield reference, tuple(allowed), bank


def evaluate(seed):
    out=Counter()
    for c,allowed,bank in augmented(seed):
        origin,err,past,lo,hi,menu,recorded,failed=c
        opts=dict(minimum_effect=1,maximum_effect=3,max_faults=2,intercept_limit=2,
                  hypothesis_budget=64,measurement_error=err,basis="sim/fixed/ticks",menu_basis="sim/fixed/ticks")
        p=design_path(past,lo,hi,allowed,**opts)
        states={}
        for tag,item in (("native",None),("fixed",allowed[0]),("designed",p)):
            choice=(*menu,item) if item else menu
            readings={**recorded,item.key:bank[item.key]} if item else recorded
            state=origin,err,past,lo,hi,choice,readings,failed
            count,keep,reads,cost=rollout(state,"joint")
            states[tag]=count==1 and keep
            out[tag+"_exact"]+=states[tag]
            out[tag+"_incorrect"]+=count==1 and not keep
            out[tag+"_lost_origin"]+=not keep
            out[tag+"_cost"]+=cost
            out[tag+"_reads"]+=reads
            if reads>2 or cost>4:
                raise AssertionError("read budget exceeded")
        for key in ('native','fixed'):
            out[key+'_to_designed_wins']+=not states[key] and states['designed']
            out[key+'_to_designed_losses']+=states[key] and not states['designed']
        out["n"]+=1
    return dict(out)

if __name__=="__main__":
    print(json.dumps({s:evaluate(s) for s in (191304,20770101,20770102,20770103)},sort_keys=True))
