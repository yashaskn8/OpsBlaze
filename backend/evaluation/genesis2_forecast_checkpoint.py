"""Research-only typed numerical snapshots of the frozen standalone forecast arm.

This codec has no database, pickle, executable payloads, global stream registry,
tenant/source identity, external I/O, or authentication. A trusted caller must
bind bytes to the correct stream, cadence, authorization and monotonic revision.
The explicit expected clock and configuration prevent accidental restore at the
wrong slot, not substitution of a malicious but structurally valid checkpoint.
"""
from __future__ import annotations

from collections import deque
import json
import math

from backend.evaluation.genesis_adaptive_forecast import HORIZONS, WINDOW
from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw

VERSION = "genesis2-online-raw-v1"
MAX_CHECKPOINT_BYTES = 96 * 1024
MAX_SLOT = 2**53 - 8
MAX_OBSERVATION = 1e100
MAX_DERIVED = 1e102


def _keys(value, names):
    if type(value) is not dict or value.keys() != set(names):
        raise ValueError("unexpected checkpoint fields")


def _number(value, low, high):
    if type(value) not in (int,float) or not low<=value<=high or not math.isfinite(value):
        raise ValueError("invalid bounded checkpoint number")
    return value


def _float(value, low, high):
    if type(value) is not float:
        raise ValueError("expected checkpoint float")
    return _number(value,low,high)


def _integer(value, low, high):
    if type(value) is not int or not low<=value<=high:
        raise ValueError("invalid checkpoint integer")
    return value


def _list(value, max_len, *, exact=None):
    if type(value) is not list or len(value)>max_len or (exact is not None and len(value)!=exact):
        raise ValueError("invalid checkpoint array length")
    return value


def _unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("duplicate checkpoint field")
        result[key]=value
    return result


def _invalid_constant(_):
    raise ValueError("invalid checkpoint numeric constant")


def _snapshot(model):
    if type(model) is not StandaloneOnlineRaw or any(s.seasonal_naive for s in model.states.values()):
        raise ValueError("checkpoint restricted to frozen online_raw arm")
    return {"version":VERSION,"period":model.period,"lower":model.lower,"n":model.n,
            "values":list(model.values),"history":list(model.history),"last":model.last,
            "last_slot":model.last_slot,
            "horizons":[{"horizon":h,"weights":list(model.states[h].online),
                         "residuals":list(model.states[h].residuals.chronological),
                         "pending":[[target,list(experts),scale,point]
                                    for target,experts,scale,point in model.states[h].pending]}
                        for h in HORIZONS]}


def _validate(data, *, expected_next_slot, period, lower):
    _keys(data,{"version","period","lower","n","values","history","last","last_slot","horizons"})
    if data["version"] != VERSION:
        raise ValueError("unsupported checkpoint version")
    p=_integer(data["period"],2,168)
    n=_integer(data["n"],0,MAX_SLOT)
    _integer(expected_next_slot,0,MAX_SLOT)
    _integer(period,2,168)
    bound=data["lower"]
    if bound is not None:
        _number(bound,-MAX_OBSERVATION,MAX_OBSERVATION)
    if lower is not None:
        _number(lower,-MAX_OBSERVATION,MAX_OBSERVATION)
    if n!=expected_next_slot or p!=period or bound!=lower:
        raise ValueError("checkpoint clock or configuration mismatch")

    grid=_list(data["values"],p*7+8,exact=min(n,p*7+8))
    for value in grid:
        if value is not None:
            _number(value,-MAX_OBSERVATION,MAX_OBSERVATION)
    history=_list(data["history"],min(24,max(0,n-1)))
    for value in history:
        _float(value,0,MAX_DERIVED)
    observed=[(i,v) for i,v in enumerate(grid) if v is not None]
    ring_slopes=[abs(b-float(a))/(j-i) for (i,a),(j,b) in zip(observed,observed[1:])][-24:]
    if (len(grid)==n or len(ring_slopes)==24) and history!=ring_slopes:
        raise ValueError("retained scale history does not match observations")
    if ring_slopes and history[-len(ring_slopes):]!=ring_slopes:
        raise ValueError("retained scale history suffix inconsistent")
    ring_start=n-len(grid)
    latest_in_ring=next((ring_start+i for i in range(len(grid)-1,-1,-1)
                         if grid[i] is not None),None)
    last,last_slot=data["last"],data["last_slot"]
    if last is None:
        if last_slot is not None or latest_in_ring is not None or history:
            raise ValueError("inconsistent absent latest observation")
    else:
        _float(last,-MAX_OBSERVATION,MAX_OBSERVATION)
        _integer(last_slot,0,n-1)
        if latest_in_ring is None:
            if last_slot>=ring_start:
                raise ValueError("latest slot absent from retained ring")
        elif latest_in_ring!=last_slot or float(grid[last_slot-ring_start])!=last:
            raise ValueError("latest observation differs from retained grid")

    horizons=_list(data["horizons"],len(HORIZONS),exact=len(HORIZONS))
    for h,state in zip(HORIZONS,horizons,strict=True):
        _keys(state,{"horizon","weights","residuals","pending"})
        if _integer(state["horizon"],1,max(HORIZONS))!=h:
            raise ValueError("invalid horizon ordering")
        for weight in _list(state["weights"],5,exact=5):
            _float(weight,0,20.000000001)
        residuals=_list(state["residuals"],min(WINDOW,n))
        for error in residuals:
            _float(error,0,MAX_DERIVED)
        pending=_list(state["pending"],h)
        previous=n-1
        for issued in pending:
            target,experts,scale,point=_list(issued,4,exact=4)
            _integer(target,n,n+h-1)
            if target<=previous:
                raise ValueError("duplicate or unordered future target slot")
            previous=target
            for expert in _list(experts,5,exact=5):
                _number(expert,-MAX_DERIVED,MAX_DERIVED)
                if bound is not None and expert<bound:
                    raise ValueError("pending expert outside declared domain")
            _float(scale,1e-6,MAX_DERIVED)
            _float(point,-MAX_DERIVED,MAX_DERIVED)
        # At a saved next-slot n, at most h prior origins can have unsettled
        # targets. Each origin issued a prediction iff its most recent observed
        # slot was within the preceding seven positions. All such positions are
        # in the retained ring (h <= 6, shortest ring >= 22). Reconstruct the
        # complete target roster; a merely well-typed forged or dropped promise
        # must not silently become additional or missing learning feedback.
        expected_targets=[]
        for origin in range(max(1,n-h+1),n+1):
            lo=max(0,origin-7-ring_start)
            hi=origin-ring_start
            if any(v is not None for v in grid[lo:hi]):
                expected_targets.append(origin+h-1)
        if [issued[0] for issued in pending]!=expected_targets:
            raise ValueError("checkpoint pending target roster inconsistent with retained observations")
        if last is None and (residuals or pending or state["weights"]!=[1.0]*5):
            raise ValueError("model state without any observed input")


def dump_checkpoint(model):
    """Produce bounded canonical UTF-8 JSON bytes from a compatible live state."""
    data=_snapshot(model)
    _validate(data,expected_next_slot=model.n,period=model.period,lower=model.lower)
    blob=json.dumps(data,allow_nan=False,sort_keys=True,separators=(",",":")).encode("utf-8")
    if len(blob)>MAX_CHECKPOINT_BYTES:
        raise ValueError("checkpoint byte ceiling exceeded")
    return blob


def load_checkpoint(blob, *, expected_next_slot, period, lower):
    """Validate entirely before creating independent mutable state."""
    if type(blob) is not bytes or not 1<=len(blob)<=MAX_CHECKPOINT_BYTES:
        raise ValueError("invalid checkpoint byte length")
    try:
        data=json.loads(blob.decode("utf-8"),object_pairs_hook=_unique_object,
                        parse_constant=_invalid_constant)
    except (UnicodeError,ValueError,RecursionError) as exc:
        raise ValueError("malformed checkpoint encoding") from exc
    _validate(data,expected_next_slot=expected_next_slot,period=period,lower=lower)

    model=StandaloneOnlineRaw(period=period,freeze_at=24,lower=data["lower"])
    model.n=data["n"]
    model.values=deque(data["values"],maxlen=period*7+8)
    model.history=deque(data["history"],maxlen=24)
    model.last,model.last_slot=data["last"],data["last_slot"]
    for h,saved in zip(HORIZONS,data["horizons"],strict=True):
        state=model.states[h]
        state.online=list(saved["weights"])
        state.residuals.chronological=deque(saved["residuals"])
        state.residuals.ordered=sorted(saved["residuals"])
        state.pending=deque((target,list(experts),scale,point)
                            for target,experts,scale,point in saved["pending"])
    return model
