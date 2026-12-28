"""Research-only horizon/target-phase calibration using matured proper scores.

The Genesis I point mixture and raw interval are unchanged. Extra interval
experts represent raw scale, local scale, phase-specific absolute residuals and
phase-specific signed residuals. The selector uses *prior* observed proper
interval loss only. An unavailable phase statistic falls back to the raw arm.
No distribution-free guarantee, no serving change.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass,field
import math

from backend.evaluation.genesis_adaptive_forecast import (
    ALPHA,HORIZONS,WINDOW,AdaptiveForecaster,_clip,_quantile,
)
from backend.evaluation.genesis2_online_raw import StandaloneHorizon

ARMS=("online_raw","phase_normalized","phase_raw","phase_signed")
NEW_ARMS=ARMS[1:]+("interval_selector",)


@dataclass
class PhaseHorizon(StandaloneHorizon):
    period:int=24
    normalized:deque=field(default_factory=lambda:deque(maxlen=WINDOW))
    phases:list=field(default_factory=lambda:[deque(maxlen=WINDOW) for _ in range(4)])
    risk:list=field(default_factory=lambda:[1.0]*len(ARMS))
    interval_pending:dict=field(default_factory=dict)

    def phase(self,target):
        return min(3,4*(target%self.period)//self.period)

    def mature(self,slot,y):
        super().mature(slot,y)
        info=self.interval_pending.pop(slot,None)
        if info is None or y is None:
            return
        point,scale,phase,options=info
        error=y-point
        self.normalized.append(abs(error)/scale)
        self.phases[phase].append(error)
        for i,(lo,hi) in enumerate(options):
            if lo is None:
                continue
            loss=(hi-lo+20*max(0.,lo-y,y-hi))/scale
            self.risk[i]=0.97*self.risk[i]+0.03*min(100.,loss)

    def forecast(self,origin,experts,scale,lower):
        old=super().forecast(origin,experts,scale,lower)
        point,lo,hi=old["online_raw"]
        target=origin+self.horizon-1
        phase=self.phase(target)
        options=[(lo,hi)]*len(ARMS)
        if len(self.normalized)>=24:
            radius=_quantile(self.normalized,ALPHA)*scale
            options[1]=(_clip(point-radius,lower),point+radius)
        history=self.phases[phase]
        if len(history)>=24:
            radius=_quantile([abs(r) for r in history],ALPHA)
            options[2]=(_clip(point-radius,lower),point+radius)
            # Separate tails handle asymmetric phase-specific errors. Include
            # the point in the set; empirical finite ranks, no coverage claim.
            signed=sorted(history)
            n=len(signed)
            lo_i=max(0,math.floor(ALPHA/2*(n+1))-1)
            hi_i=min(n-1,math.ceil((1-ALPHA/2)*(n+1))-1)
            options[3]=(_clip(point+min(0.,signed[lo_i]),lower),
                        point+max(0.,signed[hi_i]))
        selected=min(range(len(ARMS)),key=self.risk.__getitem__)
        self.interval_pending[target]=(point,scale,phase,tuple(options))
        rows={n:(point,*pair) for n,pair in zip(ARMS,options,strict=True)}
        rows["interval_selector"]=(point,*options[selected])
        return rows


class PhaseIntervalForecaster(AdaptiveForecaster):
    def __init__(self,*,period=24,freeze_at,lower=0.0):
        super().__init__(period=period,freeze_at=freeze_at,lower=lower)
        self.states={h:PhaseHorizon(h,period=period) for h in HORIZONS}
