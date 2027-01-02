"""Research-only forward-survival mechanisms, not an active runtime forecast.

The actual frozen May comparison rejected this candidate. This module exposes
the tested numerical mechanism without private model bytes, device identities,
source manifests, or checkpoint locations. The dated forward split guard and
original survival source are separate prerequisites.
"""
from __future__ import annotations
import numpy as np
import sklearn
from scripts import genesis23_survival as surv
from scripts import genesis29_enriched_survival as rich

STAGES=(16,32,64,120)
N_EXTRA=len(rich.EXTRA)
MIN_VALID=512
MIN_NONZERO=64
SCALE_Q=.75
H=3

def trajectory_view(extra):
    """Three causal trajectory values + exact observation masks per channel."""
    z=np.asarray(extra)
    if z.ndim!=2 or z.shape[1]!=N_EXTRA*8 or not np.isfinite(z).all():
        raise ValueError("bad extra feature layout")
    a=z.reshape(len(z),N_EXTRA,8)
    values=a[:,:,[2,4,6]]
    valid=np.stack((a[:,:,3]>0,a[:,:,5]>0,(a[:,:,1]==0)&(a[:,:,7]>0)),axis=2)
    return values.reshape(len(z),N_EXTRA*3),valid.reshape(len(z),N_EXTRA*3)

def learn_scale(full,indices,model_codes,uid,count_models):
    """Per-model robust scale for actual observed nonzero changes.

    No labels, absolute measurements or pooled vendor identity. Deduplicate
    overlapping hazard origins before estimating support. Missing and
    unsupported trajectory additions contribute zero, not evidence of health.
    """
    _,i=np.unique(uid[indices],return_index=True); ix=indices[np.sort(i)]
    scale=np.zeros((count_models,N_EXTRA*3),np.float32)
    for md in np.unique(model_codes[ix]):
        group=ix[model_codes[ix]==md]
        if len(group)<MIN_VALID:continue
        z=np.empty((len(group),N_EXTRA*3),np.float32);ok=np.empty(z.shape,bool)
        for start in range(0,len(group),32768):
            end=min(len(group),start+32768)
            z[start:end],ok[start:end]=trajectory_view(full[group[start:end],79:])
        for k in range(z.shape[1]):
            use=ok[:,k]; nz=np.abs(z[use,k]); nz=nz[nz>0]
            if use.sum()>=MIN_VALID and len(nz)>=MIN_NONZERO:
                scale[md,k]=max(float(np.quantile(nz,SCALE_Q)),1e-6)
    return scale

def transform(extra,md,scale):
    values,valid=trajectory_view(extra)
    md=np.asarray(md)
    if md.ndim!=1 or len(md)!=len(values) or md.dtype.kind not in 'iu':raise ValueError("model code alignment")
    scale=np.asarray(scale,dtype=np.float32)
    if scale.ndim!=2 or scale.shape[1]!=values.shape[1] or not np.isfinite(scale).all() or np.any(scale<0):raise ValueError("scale shape")
    present=(md>=0)&(md<len(scale))
    s=np.zeros_like(values,dtype=np.float32)
    s[present]=scale[md[present]]
    okay=(s>0)&valid
    ratio=np.divide(values,s,out=np.zeros_like(s),where=okay)
    return np.clip(ratio,-8,8)

def _require_qualified_sklearn(scope):
    """The historical optimization uses private APIs qualified on exactly 1.8.0."""
    if sklearn.__version__ != "1.8.0":
        raise ValueError(
            f"{scope}: requires scikit-learn==1.8.0; installed {sklearn.__version__}. "
            "Use requirements-genesis34-sklearn18.txt in an isolated environment."
        )

def stage_hazards(model,z,stages=STAGES):
    """One exact sklearn1.8 numerical tree pass; preserve raw addition order."""
    _require_qualified_sklearn("stage optimizer scope")
    if model.n_trees_per_iteration_ != 1 or model.is_categorical_ is not None:
        raise ValueError("stage optimizer scope")
    stages=tuple(stages)
    if tuple(sorted(set(stages)))!=stages or not stages or stages[-1]>len(model._predictors) or stages[0]<1:
        raise ValueError("invalid stages")
    x=z.copy();x[:,78]=1
    a=model._preprocess_X(x,reset=False)
    if not np.all(a[:,78]==1):raise ValueError("horizon preprocess")
    arr=[a]
    for h in (2,3):
        b=a.copy();b[:,78]=h;arr.append(b)
    bits,fmap=model._bin_mapper.make_known_categories_bitsets()
    raw=[np.zeros((len(z),1),dtype=model._baseline_prediction.dtype,order='F')+model._baseline_prediction for _ in range(H)]
    results={}
    for i,treerow in enumerate(model._predictors,1):
        t=treerow[0]
        dep=np.any((t.nodes['is_leaf']==0)&(t.nodes['feature_idx']==78))
        if dep:
            for k in range(H):raw[k][:,0]+=t.predict(arr[k],bits,fmap,1)
        else:
            p=t.predict(a,bits,fmap,1)
            for k in range(H):raw[k][:,0]+=p
        if i in stages:results[i]=np.column_stack([model._loss.predict_proba(v)[:,1] for v in raw])
        if i==stages[-1]:break
    return results

def qualify_stages(model,z,stages):
    fast=stage_hazards(model,z,stages)
    native={n:np.empty((len(z),H)) for n in stages}
    for h in range(H):
        x=z.copy();x[:,78]=h+1
        for i,p in enumerate(model.staged_predict_proba(x),1):
            if i in native:native[i][:,h]=p[:,1]
    if any(not np.array_equal(fast[n],native[n]) for n in stages):
        raise ValueError("stage exactness mismatch")
    return {'stages':list(stages),'rows':len(z),'native_hazards_bitwise_equal':True,'float32_risks_bitwise_equal':all(np.array_equal(surv.corrected_cumulative(fast[n]).astype(np.float32),surv.corrected_cumulative(native[n]).astype(np.float32)) for n in stages)}

def exact_threaded_hazards(model,z,n_threads):
    """Three independent row partitions; original per-tree floating summation order."""
    _require_qualified_sklearn("threaded scope")
    if model.n_trees_per_iteration_!=1 or model.is_categorical_ is not None or n_threads not in (1,3):
        raise ValueError("threaded scope")
    a=z.copy();a[:,78]=1;data=model._preprocess_X(a,reset=False)
    if not np.all(data[:,78]==1):raise ValueError("horizon preprocess")
    variants=[data]
    for k in (2,3):
        v=data.copy();v[:,78]=k;variants.append(v)
    bits,fmap=model._bin_mapper.make_known_categories_bitsets()
    raw=[np.zeros((len(z),1),dtype=model._baseline_prediction.dtype,order="F")+model._baseline_prediction for _ in range(H)]
    for tree_row in model._predictors:
        t=tree_row[0]
        dep=np.any((t.nodes["is_leaf"]==0)&(t.nodes["feature_idx"]==78))
        if dep:
            for k in range(H):raw[k][:,0]+=t.predict(variants[k],bits,fmap,n_threads)
        else:
            p=t.predict(data,bits,fmap,n_threads)
            for k in range(H):raw[k][:,0]+=p
    return np.column_stack([model._loss.predict_proba(r)[:,1] for r in raw])
