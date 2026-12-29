"""Offline service attribution. Source projection is custody-only; scoring uses masked blocks."""
from __future__ import annotations

import hashlib
import io
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median

import numpy as np

WIDTH = 10
HISTORY = 180
QUERY = 60
MAX_ROWS = 500_000
MAX_FEATURES = 65_536
PHASES = ("normal", "abnormal")
FILES = tuple(f"{p}_{m}.parquet" for p in PHASES for m in ("metrics", "logs", "traces"))
ARMS = ("candidate", "raw_max", "gauge", "duration", "count", "trace_context", "logs", "no_peer")
FAMILY = {"gauge": "gauge", "errorlog": "log", "op": "trace", "border": "trace", "status": "trace"}
LOG_LEVEL = frozenset(("TRACE", "DEBUG", "INFO", "WARN", "WARNING", "ERROR", "FATAL", "CRITICAL"))


def token_for(case, value):
    return hashlib.sha256((case + "/" + str(value)).encode()).hexdigest()


def http_code(value):
    if value is None or isinstance(value, bool):
        return None
    word = str(value)
    return int(word) if len(word) == 3 and word.isascii() and word.isdigit() and 100 <= int(word) <= 599 else None


def typed_status(http, span, kind=None):
    """Distinguish known HTTP response class from application-level span outcome."""
    code = http_code(http)
    explicit = {"OK": False, "ERROR": True}.get(str(span).upper())
    side = str(kind).upper()
    if explicit is not None:
        # Explicit application/transport errors can accompany HTTP success.
        # A contradictory explicit OK on a server failure is ambiguous.
        return None if explicit is False and code is not None and code >= 500 else explicit
    if code is None or code < 200:  # informational response is not a final outcome
        return None
    if 400 <= code < 500:
        # A server receiving 404 is not proof the service failed; unset is
        # not a positive success receipt either. A verified client saw failure.
        return True if side in ("CLIENT", "SPAN_KIND_CLIENT") else None
    return code >= 500


@dataclass
class Panels:
    # All service, operation, metric and dimension identities are one-way masks.
    rows: dict
    original_gauges: dict
    ids: tuple
    legacy_spans: dict


def _as_columns(raw, wanted, required):
    import pyarrow.parquet as pq

    if not isinstance(raw, bytes) or len(raw) > 64_000_000:
        raise ValueError("source file exceeds bound")
    f = pq.ParquetFile(io.BytesIO(raw))
    if f.metadata.num_rows > MAX_ROWS or not set(required) <= set(f.schema_arrow.names):
        raise ValueError("source schema or row bound")
    return f.read(columns=[q for q in wanted if q in f.schema_arrow.names], use_threads=False)


def project(token, env, read):
    """Custodian calls with four allowed clocks and an immutable, six-name reader.

    Returns masked numeric tables for RCA and bounded counts for W3; raw names never
    leave here. Stack columns: log rows, explicit error/critical, span rows, HTTP
    5xx, known severity rows, known HTTP rows. Missing typed fields stay unknown.
    """
    from scripts.genesis2_ops_lite_projection import timestamp_ns

    if not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("invalid case token")
    if set(env) != {p.upper() + "_" + k for p in PHASES for k in ("START", "END")}:
        raise ValueError("non-clock metadata forbidden")
    clocks = {k: int(v) for k, v in env.items()}
    if (clocks["NORMAL_END"] > clocks["ABNORMAL_START"] or
            clocks["NORMAL_END"] - clocks["NORMAL_START"] < HISTORY or
            clocks["ABNORMAL_END"] - clocks["ABNORMAL_START"] < QUERY):
        raise ValueError("invalid observation windows")
    cells = defaultdict(lambda: defaultdict(list))
    seen = set()
    nslots = (HISTORY + QUERY) // WIDTH
    stack = np.zeros((HISTORY + QUERY, 6), dtype=float)
    capture = defaultdict(set)
    row_counts = Counter()
    masks = {}
    legacy_spans = defaultdict(lambda: [[] for _ in range(46)])
    has_legacy_clock = clocks["NORMAL_END"] - clocks["NORMAL_START"] >= 216

    def mask(value):
        if value not in masks:
            masks[value] = token_for(token, value)
        return masks[value]

    def sample(key, k, value):
        if key not in cells and len(cells) >= MAX_FEATURES:
            raise ValueError("feature budget exceeded; no selective truncation")
        cells[key][k].append(float(value))

    for phase in PHASES:
        offset, anchor, length = ((0, clocks["NORMAL_END"] - HISTORY, HISTORY) if phase == "normal"
                                  else (HISTORY, clocks["ABNORMAL_START"], QUERY))
        for kind in ("metrics", "logs", "traces"):
            raw = read(f"{phase}_{kind}.parquet")
            if raw is None:  # custodian distinguishes confirmed absent from fetch failure.
                if kind in ("logs", "traces"):
                    missing = (0, 1, 4) if kind == "logs" else (2, 3, 5)
                    stack[offset:offset+length, list(missing)] = np.nan
                continue
            basic = ["time", "service_name"]
            extra = {"metrics": ["metric", "value", "attr.state", "attr.device", "attr.direction",
                                 "attr.cpu", "attr.type", "attr.mode", "unit"],
                     "logs": ["level"],
                     "traces": ["trace_id", "span_id", "parent_span_id", "span_name", "duration",
                                "attr.status_code", "attr.http.response.status_code", "attr.span_kind"]}[kind]
            table = _as_columns(raw, basic + extra, basic)
            ticks = timestamp_ns(table["time"]).to_pylist()
            fields = {k: table[k].to_pylist() for k in table.column_names if k != "time"}
            nulls = [None] * len(ticks)
            cols = {k: fields.get(k, nulls) for k in basic[1:] + extra}
            dims = [k for k in extra if k not in ("metric", "value")] if kind == "metrics" else []
            spans = []
            for i, tick in enumerate(ticks):
                if tick is None:
                    continue
                rel = int(tick) // 1_000_000_000 - anchor
                if kind == "traces" and has_legacy_clock:
                    idx = rel + (36 if phase == "normal" else 216)
                    if ((phase == "normal" and 0 <= idx < 216) or
                            (phase == "abnormal" and 216 <= idx < 276)):
                        sval, duration = cols["service_name"][i], cols["duration"][i]
                        if isinstance(sval, str) and sval:
                            legacy_spans[mask(sval)][idx // 6].append(
                                float(duration) if type(duration) in (int, float) and math.isfinite(duration) else np.nan)
                if not 0 <= rel < length:
                    continue
                sec = offset + rel
                k = sec // WIDTH
                s = cols["service_name"][i]
                entity = mask(s) if isinstance(s, str) and s else None
                if entity:
                    seen.add(entity)
                if kind == "metrics":
                    v, m = cols["value"][i], cols["metric"][i]
                    if entity and isinstance(m, str) and m and type(v) in (int, float) and math.isfinite(v) and abs(v) <= 1e100:
                        dimension = tuple((c, str(cols[c][i])) for c in dims if cols[c][i] is not None)
                        sample((entity, "gauge", mask(repr((m, dimension)))), k, v)
                elif kind == "logs":
                    stack[sec, 0] += 1
                    lev = str(cols["level"][i]).upper()
                    if lev in LOG_LEVEL:
                        stack[sec, 1] += lev in ("ERROR", "CRITICAL")
                        stack[sec, 4] += 1
                        if entity:
                            sample((entity, "errorlog", ""), k, lev in ("ERROR", "FATAL", "CRITICAL"))
                else:
                    stack[sec, 2] += 1
                    code = cols["attr.http.response.status_code"][i]
                    parsed_http = http_code(code)
                    if parsed_http is not None:
                        stack[sec, 3] += parsed_http >= 500
                        stack[sec, 5] += 1
                    if not entity:
                        continue
                    capture[kind].add(k)
                    row_counts[entity, k] += 1
                    status = typed_status(code, cols["attr.status_code"][i], cols["attr.span_kind"][i])
                    if status is not None:
                        sample((entity, "status", ""), k, status)
                    d, op = cols["duration"][i], cols["span_name"][i]
                    if type(d) in (int, float) and math.isfinite(d) and 0 <= d <= 1e100:
                        sample((entity, "duration", ""), k, d)
                        if op is not None and str(op):
                            sample((entity, "op", mask(str(op))), k, d)
                    tid, sid, parent = (cols[c][i] for c in ("trace_id", "span_id", "parent_span_id"))
                    if tid and sid:
                        spans.append((tid, sid, parent, entity, status, sec))
            if kind == "traces":
                # Only witnessed cross-service, same-trace direct edges. A child's
                # explicit error while its parent explicitly succeeded is evidence
                # of an observed boundary, not proof the child initiated the error.
                index = {(r[0], r[1]): r for r in spans}
                occurrence = Counter((r[0], r[1]) for r in spans)
                for tid, sid, pid, child, status, sec in spans:
                    parent = index.get((tid, pid))
                    if (not parent or occurrence[tid, sid] != 1 or occurrence[tid, pid] != 1 or
                            parent[3] == child or status is None or parent[4] is None or
                            parent[5] > sec or parent[5] // WIDTH != sec // WIDTH):
                        continue
                    sample((child, "border", ""), sec // WIDTH, bool(status and not parent[4]))
    if len(seen) > 512:
        raise ValueError("service budget exceeded")
    rows = {}
    for key, buckets in cells.items():
        family = key[1]
        arr = np.full(nslots, np.nan)
        for k, vals in buckets.items():
            if family in ("op", "duration"):
                arr[k] = np.quantile(vals, .9)
            elif family in ("border", "status", "errorlog"):
                arr[k] = sum(vals) / len(vals)
            else:
                arr[k] = median(vals)
        rows[key] = arr
    for service in seen:
        arr = np.full(nslots, np.nan)
        for k in capture["traces"]:
            arr[k] = row_counts[service, k]
        rows[service, "count", ""] = arr
    for k in range(nslots):
        sl = slice(k * WIDTH, (k + 1) * WIDTH)
        for num, den in ((1, 4), (3, 5)):
            if not stack[sl, den].sum():
                stack[sl, num] = np.nan
    return Panels(rows, {key: arr for key, arr in rows.items() if key[1] == "gauge"}, tuple(sorted(seen)), dict(legacy_spans)), stack


def effect(a, b, positive=False):
    """Signed block probability-of-superiority and effect size; not iid p-values."""
    x, y = a[np.isfinite(a)], b[np.isfinite(b)]
    if len(x) < 3 or len(y) < 2:
        return None
    s = np.sort(x)
    signed = float(np.mean(np.searchsorted(s, y) + np.searchsorted(s, y, side="right")) / len(s) - 1.)
    if positive and signed <= 0:
        return 0.
    center = float(np.median(x))
    scale = max(float(np.median(np.abs(x - center))) * 1.4826,
                float(np.subtract(*np.percentile(x, [75, 25]))) / 1.349)
    shift = abs(float(np.median(y)) - center)
    # Stable around constant references; a change in instrument unit does not
    # turn equal physical histories into evidence.
    magnitude = shift / (scale + shift) if scale + shift > 0 else 0.
    return abs(signed) * magnitude * min(1., len(x) / 6.) * min(1., len(y) / 3.)


def _rank(scores, cut, gap):
    ordered = sorted((k for k in scores if scores[k] > 0), key=lambda s: (-scores[s], s))
    # Ties are disclosed and must never be interpreted as a confident position.
    if not ordered:
        return dict(ranking=[], selected=[], tied_top=0, strength=None)
    best = scores[ordered[0]]
    selected = [s for s in ordered if scores[s] >= cut and best - scores[s] <= gap]
    return dict(ranking=ordered, selected=selected,
                tied_top=sum(abs(scores[s] - best) <= 1e-12 for s in ordered), strength=best)


def diagnose(rows, ref=slice(0, 12), query=slice(12, 18)):
    """Phase-neutral scorer. Identical windows everywhere; no clocks/keys/graph allowed."""
    heads = defaultdict(dict)
    signs = {}
    peer = defaultdict(list)
    for (s, view, feature), v in rows.items():
        score = effect(v[ref], v[query], view in ("op", "duration", "errorlog", "border", "status"))
        if score is not None:
            heads[s][view, feature] = score
            direction = int(np.sign(np.nanmedian(v[query]) - np.nanmedian(v[ref]))) if score else 0
            signs[s, view, feature] = direction
            peer[view, feature].append((s, score, direction))
    arms = {k: {} for k in ARMS}
    for s, signals in heads.items():
        by_family, raw = defaultdict(list), defaultdict(list)
        for key, score in signals.items():
            view = key[0]
            raw[view].append(score)
            if view not in FAMILY:
                continue
            sign = signs[s, *key]
            others = [z if d == sign else 0. for k, z, d in peer[key] if k != s]
            common = median(others) if len(others) >= 3 else 0.
            by_family[FAMILY[view]].append(max(0., score - .75 * common))
        # Service multiplicity: two changes corroborate, one highly specific
        # change still has a route to selection. No count of agreeing roles.
        def vote(families):
            top = sorted((max(v) for v in families.values() if v), reverse=True)
            return (top[0] if top else 0.) + (.30 * top[1] if len(top) > 1 else 0.)

        nopeer = defaultdict(list)
        for view, vals in raw.items():
            if view in FAMILY:
                nopeer[FAMILY[view]].extend(vals)
        arms["candidate"][s] = vote(by_family)
        arms["no_peer"][s] = vote(nopeer)
        arms["raw_max"][s] = max((max(v) for v in raw.values()), default=0.)
        for arm, views in (("gauge", ("gauge",)), ("count", ("count",)), ("duration", ("duration",)),
                           ("logs", ("errorlog",)), ("trace_context", ("op", "border", "status"))):
            arms[arm][s] = max((max(raw[v]) for v in views if raw[v]), default=0.)
    return {k: _rank(v, .62, .08) for k, v in arms.items()}


def legacy_panels(panels):
    """IV peer code unchanged; ranking extension uses original p-values/tie order."""
    from scipy.stats import mannwhitneyu
    from scripts.grade_iv_peer import VIEWS, features, scores

    ids = sorted(k for k, stream in panels.legacy_spans.items() if any(stream[:16]))
    block = features([panels.legacy_spans[k] for k in ids])
    ref, neg, pos = np.split(block, 3, axis=1)
    out = {}
    for phase, new in (("normal", neg), ("incident", pos)):
        old = scores(np.concatenate((ref, new), axis=1))
        ps = np.ones((len(ids), 3))
        valid = np.zeros_like(ps, dtype=bool)
        for i in range(len(ids)):
            for j in range(3):
                a, b = ref[i, :, j], new[i, :, j]
                a, b = a[np.isfinite(a)], b[np.isfinite(b)]
                if min(len(a), len(b)) >= 2:
                    valid[i, j] = True
                    if np.ptp(np.concatenate((a, b))) > 0:
                        ps[i, j] = mannwhitneyu(a, b, alternative="two-sided", method="asymptotic").pvalue
        out[phase] = {}
        for name, idx in VIEWS.items():
            # Matched ordering extension for Top3; verify Top1 against original.
            stats = ps[:, idx].min(axis=1) * len(idx)
            ranked = sorted((i for i in range(len(ids)) if valid[i, idx].any()), key=lambda i: (stats[i], i))
            row = old[name]
            if row["leader"] != (ranked[0] if ranked else None):
                raise ValueError("prior rank differs from reconstruction")
            out[phase]["iv_" + name] = dict(ranking=[ids[i] for i in ranked],
                                              selected=[ids[i] for i in row["selected"]],
                                              tied_top=sum(stats[i] == stats[ranked[0]] for i in ranked),
                                              strength=row["strength"])
    return out


def score_panels(panels):
    from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case

    legacy = legacy_panels(panels)
    result = {}
    for name, window in (("normal", slice(12, 18)), ("incident", slice(18, 24))):
        out = diagnose(panels.rows, query=window)
        out.update(legacy[name])
        data = {s + "_" + g: (arr[:12][np.isfinite(arr[:12])].tolist(),
                               arr[window][np.isfinite(arr[window])].tolist())
                for (s, _, g), arr in panels.original_gauges.items()
                if np.isfinite(arr[:12]).any() or np.isfinite(arr[window]).any()}
        # No future roster: include only entities actually present by this capture,
        # not zero-count extrapolations to incident-only entities.
        present = sorted({s for (s, fam, _), arr in panels.rows.items()
                          if (np.isfinite(np.concatenate((arr[:12], arr[window]))).any()
                              if fam != "count" else np.nansum(arr[:12]) + np.nansum(arr[window]) > 0)})
        for model, cfg in (("native_default", CausalEngineConfig()), ("native_v4", CausalEngineConfig.omega_xi_v4())):
            reply = rank_causal_case(candidates=present, series_by_column=data, config=cfg)
            rank = list(reply["ranking"])
            hyp = reply["hypotheses"]
            out[model] = dict(ranking=rank, selected=[] if reply["abstain"] else rank[:1],
                              tied_top=sum(v["score"] == hyp[0]["score"] for v in hyp) if hyp else 0,
                              strength=float(reply["confidence"]) if rank else None)
        result[name] = out
    return result


def predict(token, env, read):
    p, _ = project(token, env, read)
    return score_panels(p)
