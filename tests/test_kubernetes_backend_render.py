import pytest

from scripts.render_kubernetes_backend import ROLES, render


IMAGE = "registry.example/opsblaze@sha256:" + "a" * 64


def test_backend_roles_and_credential_boundaries():
    items = render("opsblaze", IMAGE)["items"]
    deployments = {row["metadata"]["labels"]["app.kubernetes.io/component"]: row
                   for row in items if row["kind"] == "Deployment"}
    assert set(deployments) == set(ROLES)
    for role, row in deployments.items():
        pod = row["spec"]["template"]["spec"]
        container = pod["containers"][0]
        assert pod["automountServiceAccountToken"] is False
        assert pod["securityContext"]["runAsNonRoot"] is True
        assert container["image"] == IMAGE
        assert container["envFrom"][0]["secretRef"]["name"] == (
            "opsblaze-projector-env" if role == "projector" else "opsblaze-app-env")
        env = {item["name"]: item.get("value") for item in container["env"]}
        assert env["OPSBLAZE_EFFECT_ADAPTER"] == "simulator"
        assert env["OPSBLAZE_LIVE_POLICY_PROMOTION"] == "false"
        if role in ("dispatcher", "worker"):
            assert row["spec"]["replicas"] == 2
            assert "affinity" in pod
    assert items[-1]["spec"]["type"] == "ClusterIP"


@pytest.mark.parametrize("namespace,image", [("../bad", IMAGE), ("valid", "opsblaze:latest"),
    ("valid", "registry.example/opsblaze@sha256:bad")])
def test_rejects_invalid_inputs(namespace, image):
    with pytest.raises(ValueError):
        render(namespace, image)
