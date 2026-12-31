"""Independent event accounting from frozen predictions, without the development scorer."""

import hashlib
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

from scripts.genesis13_predict import features, forecast, regime

ROOT = Path(".venv/g13")


def verify_ledger(loss, times, scores, cutoff, h, rate):
    # Process each alert as a single forward interval, and refund the token only
    # at the timestamp of a verified hit. Censor intervals interrupted by gaps.
    busy = np.zeros(len(loss), dtype=int)
    refunds = np.zeros(loss.shape[1], dtype=int)
    count = sent = seen = unknown = 0
    matched = {}
    ledger = hashlib.sha256()
    for t in range(575, loss.shape[1] - 1):
        count -= refunds[t]
        seen += np.isfinite(loss[:, t]).sum().item()
        room = int(seen * rate / 288) - count
        if room <= 0:
            continue
        valid = np.where((busy <= t) & (loss[:, t] < 0.1) & (scores[:, t] > 0))[0]
        for priority, i in enumerate(sorted(valid, key=lambda j: -scores[j, t])[:room]):
            if priority == room - 1 and scores[i, t] <= cutoff:
                continue
            sent += 1
            count += 1
            ledger.update(f"{i}/{t},".encode())
            for u in range(t + 1, t + h + 1):
                busy[i] = u
                if u >= loss.shape[1] or not np.isfinite(loss[i, u]):
                    unknown += 1
                    break
                if loss[i, u] >= 0.1:
                    lead = (u - t - 1) * 300 + times[i, u]
                    if lead > 0:
                        if (i, u) in matched or not loss[i, u - 1] < 0.1:
                            raise ValueError("invalid or duplicate event")
                        matched[i, u] = lead
                        refunds[u] += 1
                    break
    return matched, sent, unknown, ledger.hexdigest()


def verify():
    panel = np.load(ROOT / "w3.npy", allow_pickle=False)
    report = json.loads((ROOT / "predict.json").read_text())
    data = panel[:, :, :6].copy()
    loss = data[:, :, 0]
    event_mask = (loss[:, 575:-1] < 0.1) & (loss[:, 576:] >= 0.1)
    total = int(event_mask.sum())
    if (
        total != report["observed_onsets"]
        or hashlib.sha256(panel.tobytes()).hexdigest() != report["array_sha256"][2]
    ):
        raise ValueError("panel or denominator mismatch")
    x = features(data)
    regimes = regime(loss, report["horizons"]["5m"]["prior"])
    receipt = {
        "events": total,
        "onsets": hashlib.sha256(event_mask.tobytes()).hexdigest(),
        "models": {},
    }
    exposure = np.isfinite(loss[:, 575:-1]).sum() / 288
    for h in (1, 3, 6, 12):
        r = report["horizons"][f"{h * 5}m"]
        p = forecast(data, h, r["prior"], x=x)
        p["regime"] = regimes[h]
        valid = loss[:, 575:-h] < 0.1
        event = np.zeros_like(valid)
        for lag in range(1, h + 1):
            future = loss[:, 575 + lag : loss.shape[1] - h + lag]
            valid &= np.isfinite(future)
            event |= future >= 0.1
        for name, scores in p.items():
            ref = r["models"][name]
            y = event[valid]
            v = scores[:, 575:-h][valid]
            if not np.allclose(
                [average_precision_score(y, v), np.mean((v - y) ** 2)],
                [ref["pr_auc"], ref["brier"]],
                rtol=0,
                atol=1e-12,
            ):
                raise ValueError("probability metrics diverged")
            record = {
                "scores": hashlib.sha256(scores.tobytes()).hexdigest(),
                "ledgers": {},
            }
            for price, b in ref["budgets"].items():
                hits, sent, unknown, digest = verify_ledger(
                    loss, panel[:, :, 6], scores, b["threshold"], h, float(price)
                )
                if (
                    len(hits),
                    total - len(hits),
                    sent - len(hits) - unknown,
                    unknown,
                ) != (b["tp"], b["missed"], b["fp_confirmed"], b["unresolved"]):
                    raise ValueError("incorrect alert counts")
                if (sent - len(hits)) / exposure > float(price):
                    raise ValueError("false-alert budget exceeded")
                if (
                    hits
                    and abs(np.mean(list(hits.values())) - b["lead_seconds_mean"])
                    > 1e-8
                ):
                    raise ValueError("lead mismatch")
                record["ledgers"][price] = digest
            receipt["models"][f"{h * 5}m/{name}"] = record
    return receipt


if __name__ == "__main__":
    (ROOT / "ledger.json").write_text(json.dumps(verify(), indent=2) + "\n")
