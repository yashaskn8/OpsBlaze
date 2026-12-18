from zipfile import ZipFile

from scripts.audit_rca_network_schema import audit


def test_schema_audit_reports_shape_without_publishing_case_or_service(tmp_path):
    path = tmp_path / "test.zip"
    with ZipFile(path, "w") as file:
        file.writestr("private-case-name/simple_data.csv", "time,shop_latency\n1,100\n")
        file.writestr(
            "private-case-name/data.csv",
            "time,shop_container_network_receive_packets_dropped_total,other_net_drop,bad_cpu\n"
            "1,0,0,2\n16,0.25,0,2\n31,0,0,2\n",
        )
    report = audit(path)
    assert report["cases"] == 1
    assert report["median_positive_time_step_by_case"] == {"15.0": 1}
    family = report["families"]["container_network_receive_packets_dropped_total"]
    assert family["fractional_samples"] == family["rises"] == family["falls"] == 1
    assert report["families"]["unmapped:net_drop"]["columns"] == 1
    assert all(value not in str(report) for value in ("shop", "private-case-name", "other", "bad_cpu"))
