from backend.evaluation.context_log_guard import (
    fit_context_certificates,
    guarded_decision,
)


def test_supported_anomaly_is_recovered_but_unknown_context_cannot_clear_an_alarm():
    rows = [
        {"id": d * 288, "templates": [("positive", 100), ("healthy", 100)]}
        for d in (1, 2)
    ]
    evidence = fit_context_certificates(
        [["positive", 1, 200], ["healthy", 0, 200]], rows
    )
    rule = {"days": 2, "margin": 0.95, "allow_clear": True}
    assert guarded_decision(False, ["positive", "healthy"], evidence, **rule)
    assert not guarded_decision(True, ["healthy"], evidence, **rule)
    assert guarded_decision(True, ["healthy", "never seen"], evidence, **rule)
    assert not guarded_decision(False, ["never seen"], evidence, **rule)


def test_repeats_on_one_utc_day_do_not_create_multiday_support():
    known = fit_context_certificates(
        [["event", 1, 5000]],
        [{"id": k, "templates": [("event", 100)]} for k in (1, 2, 3)],
    )
    assert not guarded_decision(
        False, ["event"], known, days=2, margin=0.80, allow_clear=False
    )
