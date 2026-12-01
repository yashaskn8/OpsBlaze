"""Render a review-only Community backend topology; never contact a cluster."""
import argparse
import json
import re

ROLES = {
    "api": (["python", "-m", "uvicorn", "backend.api:app", "--host", "0.0.0.0",
             "--port", "8000", "--no-proxy-headers"], 2),
    "dispatcher": (["python", "-m", "backend.workers.dispatcher"], 2),
    "worker": (["python", "-m", "backend.workers.incident_worker"], 2),
    "projector": (["python", "-m", "backend.workers.experience_projector"], 1),
    "state-age": (["python", "-m", "backend.workers.state_age"], 1),
}


def render(namespace: str, image: str) -> dict:
    if (not isinstance(namespace, str) or len(namespace) > 63
            or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", namespace)):
        raise ValueError("invalid namespace")
    if (not isinstance(image, str) or len(image) > 512
            or not re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}", image)
            or "/" not in image):
        raise ValueError("an explicit digest-pinned OCI image is required")
    items = []
    for role, (command, replicas) in ROLES.items():
        name = "opsblaze-" + role
        labels = {"app.kubernetes.io/name": "opsblaze", "app.kubernetes.io/component": role}
        env = [{"name": key, "value": value} for key, value in {
            "OPSBLAZE_ENVIRONMENT": "production", "OPSBLAZE_RELEASE_PROFILE": "community",
            "OPSBLAZE_EFFECT_ADAPTER": "simulator", "OPSBLAZE_LIVE_POLICY_PROMOTION": "false",
            "OPSBLAZE_AI_ADVISORY_ENABLED": "false", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }.items()]
        if role in ("dispatcher", "worker"):
            env.append({"name": "OPSBLAZE_WORKER_HOST_ID", "valueFrom": {"fieldRef": {"fieldPath": "metadata.uid"}}})
        container = {"name": role, "image": image, "imagePullPolicy": "IfNotPresent", "command": command,
                     "env": env, "envFrom": [{"secretRef": {"name": "opsblaze-projector-env" if role == "projector" else "opsblaze-app-env"}}],
                     "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                         "capabilities": {"drop": ["ALL"]}},
                     "resources": {"requests": {"cpu": "100m", "memory": "256Mi"},
                                   "limits": {"cpu": "1", "memory": "1Gi"}},
                     "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}]}
        if role == "api":
            container["ports"] = [{"name": "http", "containerPort": 8000}]
            container["readinessProbe"] = {"httpGet": {"path": "/v1/health/ready", "port": "http"},
                                           "periodSeconds": 10, "timeoutSeconds": 8}
        pod = {"automountServiceAccountToken": False, "terminationGracePeriodSeconds": 60,
               "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                                   "seccompProfile": {"type": "RuntimeDefault"}},
               "containers": [container], "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "128Mi"}}]}
        if replicas > 1:
            pod["affinity"] = {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [
                {"labelSelector": {"matchLabels": labels}, "topologyKey": "kubernetes.io/hostname"}]}}
        items.append({"apiVersion": "apps/v1", "kind": "Deployment",
                      "metadata": {"name": name, "namespace": namespace, "labels": labels},
                      "spec": {"replicas": replicas, "selector": {"matchLabels": labels},
                               "template": {"metadata": {"labels": labels}, "spec": pod}}})
    items.append({"apiVersion": "v1", "kind": "Service",
                  "metadata": {"name": "opsblaze-api", "namespace": namespace},
                  "spec": {"type": "ClusterIP", "selector": {"app.kubernetes.io/name": "opsblaze",
                           "app.kubernetes.io/component": "api"}, "ports": [{"port": 8000, "targetPort": "http"}]}})
    return {"apiVersion": "v1", "kind": "List", "items": items}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(render(args.namespace, args.image), indent=2))


if __name__ == "__main__":
    main()
