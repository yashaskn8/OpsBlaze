"""Research prototype separating event-time samples from their receipt time.

Frozen online_raw experts, weights, residual rank and horizon semantics.
An observation can mature a prior issued forecast only when actually delivered.
A bounded late-arrival window keeps old targets from retaining unbounded state.
No API or production integration.
"""
from __future__ import annotations

from bisect import insort
import math
from statistics import median

from backend.evaluation.genesis_adaptive_forecast import HORIZONS, _clip
from backend.evaluation.genesis2_online_raw import StandaloneHorizon


class ReceiptHorizon(StandaloneHorizon):
    def admit_receipt(self, target, y, *, learn=True):
        for i,item in enumerate(self.pending):
            slot,experts,scale,point=item
            if slot==target:
                del self.pending[i]
                if learn:
                    for j,x in enumerate(experts):
                        e=abs(y-x)/scale
                        self.online[j]=0.97*self.online[j]+0.03*min(20.0,e)
                    self.residuals.observe(abs(y-point))
                return
            if slot>target:
                return

    def expire(self, oldest):
        while self.pending and self.pending[0][0]<oldest:
            self.pending.popleft()


class DelayedOnlineRaw:
    """One clock step at a time; input is only receipts available at that step.

    A receipt is (source event slot, observed value). Multiple arrivals are
    processed in event-slot order within the same delivery batch. State learns
    on receipts in arrival order; already issued predictions are immutable.
    """

    def __init__(self, *, period=24, lower=0.0, max_delay=6, learn_late=True):
        if type(period) is not int or not 2<=period<=168:
            raise ValueError("invalid bounded period")
        if type(max_delay) is not int or not 0<=max_delay<=24:
            raise ValueError("invalid lateness bound")
        if lower is not None and (not math.isfinite(lower) or abs(lower)>1e100):
            raise ValueError("invalid lower bound")
        self.period=period
        self.lower=lower
        self.max_delay=max_delay
        self.learn_late=learn_late
        self.n=0
        self.grid={}
        self.latest=[]
        self.seen=set()
        self.states={h:ReceiptHorizon(h) for h in HORIZONS}

    def step(self, receipts):
        slot=self.n
        oldest=slot-self.max_delay
        # Validate the entire batch before mutating. Missing values are absent
        # receipts, not fabricated zero labels or late samples at current time.
        if type(receipts) not in (list,tuple) or len(receipts)>self.max_delay+1:
            raise ValueError("bounded list/tuple of receipts required")
        # Snapshot validated scalar pairs before applying them. In particular,
        # never unpack a caller-defined iterable a second time: it could yield
        # a different (even future) event after passing the clock checks.
        incoming=tuple(receipts)
        if len(incoming)>self.max_delay+1:
            raise ValueError("bounded list/tuple of receipts required")
        batch=[]
        claimed=set()
        for receipt in incoming:
            if type(receipt) not in (list,tuple) or len(receipt)!=2:
                raise ValueError("receipt must be a two-field list/tuple")
            t,y=receipt
            if type(t) is not int or not max(0,oldest)<=t<=slot or t in claimed or t in self.seen:
                raise ValueError("future, stale or duplicate event slot")
            if type(y) not in (int,float) or not -1e100<=y<=1e100:
                raise ValueError("invalid observation")
            claimed.add(t)
            batch.append((t,y))
        # Mixed JSON-style lists and Python tuples have the same canonical
        # event-slot ordering. Only the checked, immutable pairs reach state.
        for t,y in sorted(batch,key=lambda pair:pair[0]):
            self.grid[t]=y
            self.seen.add(t)
            insort(self.latest,(t,float(y)))
            if len(self.latest)>25:
                self.latest.pop(0)
            for state in self.states.values():
                state.admit_receipt(t,y,learn=self.learn_late or t==slot)
        # Expiry frees old state and never turns missing labels into training.
        self.seen={t for t in self.seen if t>=oldest}
        for state in self.states.values():
            state.expire(oldest)
        self.n+=1
        cutoff=self.n-(self.period*7+8)
        self.grid={t:y for t,y in self.grid.items() if t>=cutoff}
        if not self.latest:
            return {}
        last_slot,last=self.latest[-1]
        if self.n-last_slot>7:
            return {}
        slopes=[abs(b-a)/(j-i) for (i,a),(j,b) in zip(self.latest,self.latest[1:])]
        scale=max(median(slopes) if slopes else 0.0,abs(last)*0.05,1e-6)
        output={}
        for h,state in self.states.items():
            target=self.n+h-1
            daily=self.grid.get(target-self.period) if target-self.period<self.n else None
            weekly=self.grid.get(target-7*self.period) if target-7*self.period<self.n else None
            yesterday_now=self.grid.get(self.n-1-self.period)
            correction=0.0 if yesterday_now is None else (last-yesterday_now)/(1.0+h/3.0)
            d=last if daily is None else daily
            w=d if weekly is None else weekly
            adjusted=d if daily is None else d+max(-4*scale,min(4*scale,correction))
            previous=self.grid.get(self.n-4)
            trend=0.0 if previous is None else (last-previous)/3.0
            tr=last+max(-4*scale,min(4*scale,trend*h/(1+h/3)))
            experts=[_clip(v,self.lower) for v in (last,d,w,adjusted,tr)]
            output[h]=state.forecast(self.n,experts,scale,self.lower)
        return output
