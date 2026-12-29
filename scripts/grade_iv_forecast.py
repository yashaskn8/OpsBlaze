"""Chronological full-roster forecasts. Run python -m scripts.grade_iv_forecast."""

from zipfile import ZipFile

import numpy as np
from threadpoolctl import threadpool_limits

from scripts import genesis3_window, genesis3_window_grade as old, genesis4_forecast
from scripts.grade_iv import Timer, check, data, digest, encoded, memory, save


def workload(name):
    if name == "network":
        pins = check()["data"]
        return old.prepare(data("traffic1.csv"), data("g3-bounded.hours.csv"),
                           dict(measurement_sha256=pins["traffic1.csv"], clock_sha256=pins["g3-bounded.hours.csv"]))
    with ZipFile(data("demand.zip")) as z:
        raw = z.read("elecdemand_dataset.tsf").split(b"@data")[1].split(b":")[-1]
    values = np.asarray(raw.strip().split(b","), dtype=float).reshape(8760, 2)
    if np.any(values < 0) or not np.isfinite(values).all():
        raise ValueError("invalid demand history")
    return values.mean(axis=1).tolist()


def issue(name, past):
    if name == "bounded":
        return old.request("candidate", past, genesis3_window.forecast)
    return old.request(name, past, genesis4_forecast.forecast)


def study(name, values):
    names = (*old.METHODS, "bounded")
    timers = {k: Timer() for k in names}
    panels = {k: [] for k in names}
    grid = old.origins(len(values)).ravel()
    for i, step in enumerate(grid):
        for k in names[i % len(names):] + names[:i % len(names)]:
            panels[k].append(timers[k].run(issue, k, values[step - 500:step]))
    pin = digest(encoded(panels))
    # Reuse the untouched judge twice, replacing just one control to get
    # exactly the same paired draws for the extra bounded comparison.
    extra = panels.pop("bounded")
    report = old.grade(values, panels)
    more = old.grade(values, dict(panels, incumbent=extra))
    report["methods"]["bounded"] = more["methods"]["incumbent"]
    report["paired_95"]["bounded"] = more["paired_95"]["incumbent"]
    report["joint_superiority"] &= more["joint_superiority"]
    report.pop("week_means_mae_winkler90_coverage")
    initial = values[grid[0]-500:grid[0]]
    shift = np.array([abs(np.mean(values[t-24:t]) - np.mean(values[t-500:t-24])) for t in grid])
    shifted = shift >= np.quantile(shift, .75)
    for k, row in report["methods"].items():
        row["cost"] = dict(**timers[k].report(), peak_traced_bytes=memory(issue, k, initial))
        row["worst_horizon_mae"] = max(m["mae"] for m in row["by_horizon"].values())
        points = np.asarray(extra if k == "bounded" else panels[k])[..., 0]
        err = abs(points - np.asarray(values)[grid[:, None] + np.asarray(old.HORIZONS) - 1])
        row["first_mae"] = err[0].mean()
        row["high_prior_level_shift_mae"] = err[shifted].mean()
    report["shifted_origins"] = shifted.sum()
    report["cost_screen"] = (report["methods"]["candidate"]["cost"]["p95_ms"]
                             <= report["methods"]["incumbent"]["cost"]["p95_ms"])
    save(name, __file__, pin, report)


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        for domain in ("network", "demand"):
            study(domain, workload(domain))
