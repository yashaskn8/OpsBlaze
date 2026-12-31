"""Lawfully fetch UNTOUCHED chronological holdout window W2 (2025-11-18..2025-11-25)
for the EXACT 32-probe RIPE Atlas roster:
- Measurement 1001 (ping: loss, rtt_avg, rtt_max, rtt_jitter, ttl, timeout_any)
- Measurement 10001 (DNS query rtt / failure rate)
- Measurement 5051 (traceroute: dst_responded, hop_count, last_rtt)
- Probe metadata (`asn_v4`, `country_code`)
- RIPE RIS BGP update counts aligned to each probe's unique origin `asn_v4` (strictly point-in-time!)
Strictly read-only public archive GET requests.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np

CACHE = Path(".venv/g12")
G7_CACHE = Path(".venv/g7")
START = int(datetime(2025, 11, 18, tzinfo=UTC).timestamp())
SLOTS = 7 * 288  # 7 untouched UTC days (2025-11-18..2025-11-24)
# Channels:
# 0=loss, 1=rtt_avg, 2=rtt_max, 3=rtt_jitter, 4=ttl, 5=timeout_any,
# 6=dns_fail_frac, 7=dns_rtt_ms, 8=tr_fail_frac, 9=tr_hops, 10=bgp_updates_per_5m
N_CH = 11


def _get_json(url: str, *, max_bytes: int = 64_000_000, timeout: int = 45) -> tuple[object, str]:
    req = Request(url, headers={"User-Agent": "OpsBlaze-Research/1.0", "Accept-Encoding": "gzip"})
    last: Exception | None = None
    for attempt in range(4):
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read(max_bytes + 1)
                enc = (resp.headers.get("Content-Encoding") or "").lower()
            if len(raw) > max_bytes:
                raise ValueError(f"response exceeded {max_bytes} bytes")
            if enc == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return json.loads(raw), hashlib.sha256(raw).hexdigest()
        except Exception as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    assert last is not None
    raise last


def fetch_w2() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    roster = json.loads((G7_CACHE / "roster.local").read_text(encoding="utf-8"))
    probes: list[int] = roster[0]
    stop = START + 300 * SLOTS

    # 1. Fetch probe metadata (origin ASNs for RIS BGP alignment).
    meta_p = CACHE / "probe_meta.json"
    if not meta_p.exists():
        pmeta: dict[str, dict[str, object]] = {}
        for pid in probes:
            try:
                obj, _ = _get_json(f"https://atlas.ripe.net/api/v2/probes/{pid}/", max_bytes=200_000, timeout=30)
                if isinstance(obj, dict):
                    pmeta[str(pid)] = {"asn_v4": obj.get("asn_v4"), "country_code": obj.get("country_code")}
            except Exception:
                pmeta[str(pid)] = {"asn_v4": None, "country_code": None}
        meta_p.write_text(json.dumps(pmeta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    pmeta = json.loads(meta_p.read_text(encoding="utf-8"))
    unique_asns = sorted({int(v["asn_v4"]) for v in pmeta.values() if isinstance(v.get("asn_v4"), int)})
    print(f"Resolved {len(pmeta)} probes across {len(unique_asns)} unique origin ASNs", flush=True)

    # 2. Fetch RIPE RIS BGP announcement activity counts per unique origin ASN
    # using pre-aggregated `bgp-update-activity` (1 fast request per ASN, strictly
    # point-in-time: bucket [starttime, starttime + period) written ONLY at bucket_end!).
    bgp_p = CACHE / "ris_bgp_w2.json"
    if not bgp_p.exists():
        s_iso = datetime.fromtimestamp(START, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        e_iso = datetime.fromtimestamp(stop, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        bgp_counts: dict[str, dict[str, int]] = {}
        bgp_ok = 0
        for asn in unique_asns:
            url = (
                f"https://stat.ripe.net/data/bgp-update-activity/data.json"
                f"?resource=AS{asn}&starttime={s_iso}&endtime={e_iso}&max_samples=168&min_sampling_period=3600"
            )
            try:
                req = Request(url, headers={"User-Agent": "OpsBlaze-Research/1.0"})
                with urlopen(req, timeout=15) as resp:
                    obj = json.loads(resp.read(4_000_000))
                d_blk = obj.get("data", {}) if isinstance(obj, dict) else {}
                period = float(d_blk.get("sampling_period") or 3600.0)
                updates = d_blk.get("updates", [])
                buckets: dict[str, int] = {}
                for upd in updates:
                    ts_s = upd.get("starttime")
                    ann = upd.get("announcements")
                    if not isinstance(ts_s, str) or not isinstance(ann, (int, float)):
                        continue
                    try:
                        dt = datetime.fromisoformat(ts_s if ts_s.endswith("Z") or "+" in ts_s else ts_s + "Z")
                        b_end = dt.timestamp() + period
                        sl_avail = int((b_end - START) // 300)
                    except Exception:
                        continue
                    if 0 <= sl_avail < SLOTS:
                        k = str(sl_avail)
                        buckets[k] = buckets.get(k, 0) + int(ann)
                bgp_counts[str(asn)] = buckets
                bgp_ok += 1
                print(f"  RIS AS{asn} ok buckets={len(buckets)} period={int(period)}s", flush=True)
            except Exception as exc:
                print(f"  RIS AS{asn} skipped: {type(exc).__name__}", flush=True)
        bgp_p.write_text(json.dumps(bgp_counts, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Fetched RIPE RIS BGP activity for {bgp_ok}/{len(unique_asns)} ASNs", flush=True)
    bgp_counts = json.loads(bgp_p.read_text(encoding="utf-8"))

    # 3. Fetch Atlas W2 measurements (1001 ping, 10001 DNS, 5051 traceroute) in 8x4-probe chunks.
    manifest: dict[str, object] = {
        "roster_sha256": roster[1],
        "start_utc": "2025-11-18T00:00:00Z",
        "stop_utc": datetime.fromtimestamp(stop, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "slots": SLOTS,
        "unique_asns": len(unique_asns),
    }
    for part in range(8):
        dst = CACHE / f"atlas12_w2_{part}.npy"
        if dst.exists():
            print(f"w2 part {part} cached", flush=True)
            continue
        subset = probes[4 * part : 4 * part + 4]
        p_csv = ",".join(map(str, subset))
        arr = np.full((4, SLOTS, N_CH), np.nan, dtype=float)
        # Initialize BGP update channel from RIS (0.0 when ASN was queried cleanly!).
        for i, pid in enumerate(subset):
            asn = pmeta.get(str(pid), {}).get("asn_v4")
            if isinstance(asn, int) and str(asn) in bgp_counts:
                arr[i, :, 10] = 0.0
                for sl_s, cnt in bgp_counts[str(asn)].items():
                    arr[i, int(sl_s), 10] = float(cnt)

        # Ping 1001 fetched 2 probes x 1 day (~16 KB gzipped, ~3s each!) for 100% reliability.
        ping_rows_total = 0
        sha_h = hashlib.sha256()
        for pair in (subset[:2], subset[2:]):
            pair_csv = ",".join(map(str, pair))
            for day in range(7):
                ds = START + day * 86400
                de = ds + 86400
                rows_p, sha_d0 = _get_json(
                    f"https://atlas.ripe.net/api/v2/measurements/1001/results/?start={ds}&stop={de}&probe_ids={pair_csv}",
                    timeout=35,
                )
                assert isinstance(rows_p, list)
                sha_h.update(sha_d0.encode("ascii"))
                ping_rows_total += len(rows_p)
                for r in rows_p:
                    t = (r["timestamp"] - START) // 300
                    sent, recv = r.get("sent"), r.get("rcvd")
                    if r.get("msm_id") != 1001 or not 0 <= t < SLOTS or r.get("prb_id") not in subset:
                        continue
                    if type(sent) is not int or type(recv) is not int or not 0 <= recv <= sent or sent <= 0:
                        continue
                    i = subset.index(r["prb_id"])
                    arr[i, t, 0] = np.fmax(arr[i, t, 0], (sent - recv) / sent)
                    arr[i, t, 5] = np.fmax(arr[i, t, 5], 1.0 if recv < sent else 0.0)
                    av, mx, mn, tv = r.get("avg"), r.get("max"), r.get("min"), r.get("ttl")
                    if isinstance(av, (int, float)) and np.isfinite(av) and av >= 0:
                        arr[i, t, 1] = np.fmax(arr[i, t, 1], float(av))
                    if isinstance(mx, (int, float)) and np.isfinite(mx) and mx >= 0:
                        arr[i, t, 2] = np.fmax(arr[i, t, 2], float(mx))
                    if isinstance(mx, (int, float)) and isinstance(mn, (int, float)) and np.isfinite(mx) and np.isfinite(mn) and mx >= mn >= 0:
                        arr[i, t, 3] = np.fmax(arr[i, t, 3], float(mx - mn))
                    if isinstance(tv, (int, float)) and np.isfinite(tv) and tv > 0:
                        arr[i, t, 4] = float(tv)
        sha_p = sha_h.hexdigest()

        # DNS 10001 day-by-day (optional best-effort)
        sha_dh = hashlib.sha256()
        dns_ok = 0
        for day in range(7):
            ds = START + day * 86400
            de = ds + 86400
            try:
                rows_d, sd0 = _get_json(
                    f"https://atlas.ripe.net/api/v2/measurements/10001/results/?start={ds}&stop={de}&probe_ids={p_csv}",
                    max_bytes=16_000_000, timeout=25,
                )
                if isinstance(rows_d, list):
                    sha_dh.update(sd0.encode("ascii"))
                    dns_ok += len(rows_d)
                    for r in rows_d:
                        t = (r["timestamp"] - START) // 300
                        if not 0 <= t < SLOTS or r.get("prb_id") not in subset:
                            continue
                        i = subset.index(r["prb_id"])
                        res = r.get("result") or {}
                        failed = 1.0 if ("error" in r or not isinstance(res, dict) or res.get("rt") is None) else 0.0
                        arr[i, t, 6] = np.fmax(arr[i, t, 6], failed)
                        rt = res.get("rt") if isinstance(res, dict) else None
                        if isinstance(rt, (int, float)) and np.isfinite(rt) and rt >= 0:
                            arr[i, t, 7] = np.fmax(arr[i, t, 7], float(rt))
            except Exception:
                pass
        sha_d = sha_dh.hexdigest() if dns_ok else "unavailable"

        # Traceroute 5051 day-by-day (optional best-effort; hop count + destination_ip_responded)
        sha_th = hashlib.sha256()
        tr_ok = 0
        for day in range(7):
            ds = START + day * 86400
            de = ds + 86400
            try:
                rows_tr, st0 = _get_json(
                    f"https://atlas.ripe.net/api/v2/measurements/5051/results/?start={ds}&stop={de}&probe_ids={p_csv}",
                    max_bytes=24_000_000, timeout=25,
                )
                if isinstance(rows_tr, list):
                    sha_th.update(st0.encode("ascii"))
                    tr_ok += len(rows_tr)
                    for r in rows_tr:
                        t = (r["timestamp"] - START) // 300
                        if not 0 <= t < SLOTS or r.get("prb_id") not in subset:
                            continue
                        i = subset.index(r["prb_id"])
                        ok_dst = r.get("destination_ip_responded")
                        arr[i, t, 8] = np.fmax(arr[i, t, 8], 0.0 if ok_dst is True else 1.0)
                        hops = r.get("result")
                        if isinstance(hops, list):
                            arr[i, t, 9] = np.fmax(arr[i, t, 9], float(len(hops)))
            except Exception:
                pass
        sha_tr = sha_th.hexdigest() if tr_ok else "unavailable"

        np.save(dst, arr, allow_pickle=False)
        manifest[f"part_{part}"] = {"ping_sha": sha_p[:16], "dns_sha": sha_d[:16], "tr_sha": sha_tr[:16], "ping_rows": ping_rows_total, "dns_rows": dns_ok, "tr_rows": tr_ok}
        print(f"w2 part {part} done ping={ping_rows_total} dns={dns_ok} tr={tr_ok}", flush=True)

    (CACHE / "atlas12_w2_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("DONE atlas12 W2 multimodal + DNS + TR + RIS BGP", flush=True)


if __name__ == "__main__":
    fetch_w2()
