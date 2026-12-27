from scripts.qualify_omega_xiii_recovery_attribution import probe


def test_real_sandbox_transitions_require_independent_current_operation_and_incident():
    rows = probe()
    assert len({r["name"] for r in rows}) == len(rows) == 15
    assert all(r["correct"] for r in rows), [r for r in rows if not r["correct"]]
    assert sum(r["kind"] == "typed state control" for r in rows) == 3
