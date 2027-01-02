#!/usr/bin/env bash
# Manually selected GitHub-hosted CI smoke. No real kubeconfig, registry push, or backend.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${GITHUB_EVENT_NAME:-}" = workflow_dispatch
test "${GITHUB_REF:-}" = refs/heads/main
test "$(uname -m)" = x86_64

base="${RUNNER_TEMP:?}/opsblaze-static-smoke"
artifact="$base/artifact"
kubeconfig="$base/isolated-kubeconfig"
tools="$base/tools"
kind="$tools/kind"
kubectl="$tools/kubectl"
[[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]]
cluster="opsblaze-static-ci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
context="kind-$cluster"
namespace=opsblaze-static-ci
image=opsblaze-static-ci:qualified-artifact
script_dir="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$tools" "$base/image" "$base/receipts"
test ! -e "$kubeconfig"
test -s "$artifact/index.html"
test -z "$(find "$artifact" -type l -print -quit)"

# Official kind v0.33.0 signed-release binary digest and supported node image digest.
curl -fLsS --connect-timeout 15 --max-time 120 \
  https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64 \
  -o "$kind"
printf '%s  %s\n' aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d "$kind" | sha256sum -c -
chmod 0755 "$kind"
# kubectl exactly matches the node version. Use the versioned official checksum endpoint.
url=https://dl.k8s.io/release/v1.36.4/bin/linux/amd64/kubectl
curl -fLsS --connect-timeout 15 --max-time 120 "$url" -o "$kubectl"
curl -fLsS --connect-timeout 15 --max-time 30 "$url.sha256" -o "$tools/kubectl.sha256"
checksum="$(tr -d '\r\n' < "$tools/kubectl.sha256")"
[[ "$checksum" =~ ^[0-9a-f]{64}$ ]]
printf '%s  %s\n' "$checksum" "$kubectl" | sha256sum -c -
chmod 0755 "$kubectl"

# Image build context contains only the already-qualified same-run static artifact.
cp -a "$artifact" "$base/image/dist"
cat > "$base/image/Dockerfile" <<'DOCKER'
FROM docker.io/library/python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/frontend
COPY --chown=65532:65532 dist/ /srv/frontend/
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-m", "http.server", "8080", "--bind", "0.0.0.0", "--directory", "/srv/frontend"]
DOCKER
timeout 240s docker build --pull --platform linux/amd64 --tag "$image" "$base/image"

# The isolated control plane explicitly binds only runner loopback.
cat > "$base/kind.yaml" <<'KIND'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking:
  apiServerAddress: "127.0.0.1"
nodes:
  - role: control-plane
KIND

existing_clusters="$("$kind" get clusters)"
if grep -Fxq "$cluster" <<< "$existing_clusters"; then
  echo "Disposable cluster name already exists; refusing to use or delete it" >&2
  exit 1
fi
forward_pid=""
cleanup() {
  local original_status=$? cleanup_status=0
  trap - EXIT
  if [[ -n "$forward_pid" ]]; then
    kill "$forward_pid" 2>/dev/null || true
    wait "$forward_pid" 2>/dev/null || true
  fi
  # Only this uniquely scoped disposable runner-local cluster may be deleted.
  timeout 90s "$kind" delete cluster --name "$cluster" --kubeconfig "$kubeconfig" || cleanup_status=$?
  if (( original_status != 0 )); then exit "$original_status"; fi
  exit "$cleanup_status"
}
trap cleanup EXIT
timeout 300s "$kind" create cluster --name "$cluster" \
  --config "$base/kind.yaml" --kubeconfig "$kubeconfig" \
  --image kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed \
  --wait 180s
timeout 120s "$kind" load docker-image --name "$cluster" "$image"
k() { "$kubectl" --kubeconfig "$kubeconfig" --context "$context" "$@"; }
k apply -f "$script_dir/kubernetes_static_frontend.yaml"
k -n "$namespace" rollout status deployment/opsblaze-static --timeout=120s

ready_pod() {
  local exclude="$1" pod=""
  for _ in {1..60}; do
    pod="$(k --request-timeout=5s -n "$namespace" get pods -l app=opsblaze-static-ci -o json |
      jq -r --arg exclude "$exclude" '
        [.items[] | select(.metadata.uid != $exclude and .metadata.deletionTimestamp == null)
          | select(any(.status.conditions[]?; .type=="Ready" and .status=="True"))
          | select(any(.status.containerStatuses[]?; .name=="static-http" and .ready and .restartCount==0))]
        | if length == 1 then .[0] | [.metadata.name,.metadata.uid] | @tsv else empty end')"
    if [[ -n "$pod" ]]; then
      printf '%s\n' "$pod"
      return
    fi
    sleep 1
  done
  echo "No unique Ready static pod with zero restarts" >&2
  return 1
}

stable_ready_pod() {
  local exclude="$1" first_check second_check
  first_check="$(ready_pod "$exclude")"
  # Observe the same Ready pod across more than two configured liveness periods.
  # This is a bounded stability check, not proof of a liveness-trigger repair.
  sleep 7
  second_check="$(ready_pod "$exclude")"
  test "$first_check" = "$second_check"
  printf '%s\n' "$second_check"
}

readback() {
  local pod="$1" label="$2" port=""
  "$kubectl" --kubeconfig "$kubeconfig" --context "$context" -n "$namespace"     port-forward --address 127.0.0.1 "pod/$pod" :8080 >"$base/forward-$label.log" 2>&1 &
  forward_pid=$!
  for _ in {1..40}; do
    kill -0 "$forward_pid"
    port="$(sed -nE 's/^Forwarding from 127\.0\.0\.1:([0-9]+) -> 8080$/\1/p' "$base/forward-$label.log")"
    [[ "$port" =~ ^[0-9]+$ ]] && break
    sleep 0.25
  done
  [[ "$port" =~ ^[0-9]+$ ]]
  python3 "$script_dir/verify_frontend_static.py" \
    --artifact "$artifact" --port "$port" --receipt "$base/receipts/$label.json"
  kill "$forward_pid" 2>/dev/null || true
  wait "$forward_pid" 2>/dev/null || true
  forward_pid=""
}

first="$(stable_ready_pod "")"
IFS=$'\t' read -r first_name first_uid <<< "$first"
readback "$first_name" before
# Deliberately replace only the single disposable static pod, never a real service.
k -n "$namespace" delete "pod/$first_name" --wait=true --timeout=90s
second="$(stable_ready_pod "$first_uid")"
IFS=$'\t' read -r second_name second_uid <<< "$second"
test "$first_uid" != "$second_uid"
readback "$second_name" after
cmp "$base/receipts/before.json" "$base/receipts/after.json"
jq -n --arg before "$first_uid" --arg after "$second_uid" \
  '{scope:"disposable static frontend only",old_pod_uid:$before,new_pod_uid:$after,identical_static_readback:true}' \
  > "$base/receipts/replacement.json"
