from scripts.genesis_confidence_score import report


def test_calibration_prior_never_learns_from_holdout_correctness():
    rows=[
        {"id":"c", "phase":"cal", "correct":True,"confidence":0.8,"answered":True},
        {"id":"h", "phase":"held", "correct":False,"confidence":0.9,"answered":True},
        {"id":"m", "phase":"held", "correct":True,"confidence":0.9,"answered":False},
    ]
    result=report(rows)
    assert result["calibration_beta11_prior"]==2/3
    assert result["native_answer_coverage"] == 0.5
    native=result["mode_results"]["native"]
    assert native["forced_top1"]["n"]==2
    assert native["answered_only"]["n"]==1
    assert native["selective"][-1]["risk"]==1.0
    rows[1]["correct"]=True
    assert report(rows)["calibration_beta11_prior"]==2/3
