import pytest

from backend.kubernetes_inventory import endpoint, normalize


def payload():
    return {
        "kind": "DeploymentList", "apiVersion": "apps/v1",
        "metadata": {"resourceVersion": "123"},
        "items": [{
            "metadata": {"name": "api", "namespace": "demo", "generation": 2,
                         "annotations": {"private": "redacted"}},
            "spec": {"replicas": 3, "template": {"private": "redacted"}},
            "status": {"availableReplicas": 1, "observedGeneration": 2},
        }],
    }


def test_inventory_is_redacted_and_reports_degradation():
    result = normalize(payload(), "demo")
    assert result["complete"] is True
    assert result["deployments"] == [{"name": "api", "desired": 3, "available": 1,
                                      "generation": 2, "observed_generation": 2, "state": "DEGRADED"}]
    assert "private" not in str(result)


def test_stale_generation_and_partial_page():
    data = payload()
    data["metadata"]["continue"] = "opaque"
    data["items"][0]["status"]["observedGeneration"] = 1
    result = normalize(data, "demo")
    assert result["complete"] is False
    assert result["deployments"][0]["state"] == "UNKNOWN"
    assert "opaque" not in str(result)


@pytest.mark.parametrize("change", ["namespace", "duplicates", "replicas", "kind"])
def test_bad_inventory(change):
    data = payload()
    if change == "namespace":
        data["items"][0]["metadata"]["namespace"] = "other"
    elif change == "duplicates":
        data["items"] *= 2
    elif change == "replicas":
        data["items"][0]["spec"]["replicas"] = True
    else:
        data["kind"] = "SecretList"
    with pytest.raises(ValueError):
        normalize(data, "demo")


@pytest.mark.parametrize("url,namespace", [
    ("http://cluster", "demo"), ("https://user:pass@cluster", "demo"),
    ("https://cluster/path", "demo"), ("https://cluster", "../other"),
    ("https://cluster?x=y", "demo"),
])
def test_invalid_scope(url, namespace):
    with pytest.raises(ValueError):
        endpoint(url, namespace)


def test_endpoint():
    assert endpoint("https://cluster", "demo") == "https://cluster/apis/apps/v1/namespaces/demo/deployments"
