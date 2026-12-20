#!/usr/bin/env bash
# Disposable GitHub-hosted runner only; not a host installation script.
set -euo pipefail
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ]]; then
  echo 'Refusing systemd qualification outside a disposable GitHub-hosted runner.' >&2
  exit 2
fi
test -x .titan-runtime/bin/python
test ! -e /srv/opsblaze
test ! -e /etc/opsblaze
if getent passwd opsblaze >/dev/null || systemctl cat opsblaze-api.service >/dev/null 2>&1; then
  echo 'Existing OpsBlaze identity or service; refusing to alter it.' >&2
  exit 2
fi
test "$(ps -p 1 -o comm=)" = systemd
test -z "$(ss -H -ltn 'sport = :8000')"

work="$(mktemp -d)"
fixture_pid=
api_created=
v4_created=
v6_created=
cleanup() {
  if [[ -n "$api_created" ]]; then
    sudo systemctl stop opsblaze-api.service || true
  fi
  if [[ -n "$fixture_pid" ]]; then
    kill "$fixture_pid" 2>/dev/null || true
    wait "$fixture_pid" 2>/dev/null || true
  fi
  if [[ -n "$v4_created" ]]; then sudo ip address del 192.0.2.2/32 dev lo || true; fi
  if [[ -n "$v6_created" ]]; then sudo ip -6 address del 2001:db8::2/128 dev lo || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT

.titan-runtime/bin/python -m scripts.titan_systemd opsblaze-api.service --loopback-only >"$work/90-titan.conf"
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin opsblaze
sudo install -d -m 0755 /srv/opsblaze /etc/systemd/system/opsblaze-api.service.d
sudo install -d -m 0750 /etc/opsblaze
sudo cp -a .titan-runtime /srv/opsblaze/.venv
sudo chown -R root:root /srv/opsblaze
sudo install -m 0644 deploy/systemd/opsblaze-api.service /etc/systemd/system/opsblaze-api.service
sudo install -m 0644 "$work/90-titan.conf" /etc/systemd/system/opsblaze-api.service.d/90-titan.conf
# The rendered startup command must override the old mode from this fixture file.
printf '%s\n' 'OPSBLAZE_ENVIRONMENT=development' 'OPSBLAZE_INFERENCE_MODE=community' 'OPENAI_API_KEY=fixture-not-a-credential' |
  sudo tee /etc/opsblaze/opsblaze.env >/dev/null
sudo chmod 0600 /etc/opsblaze/opsblaze.env

sudo ip address add 192.0.2.2/32 dev lo
v4_created=yes
sudo ip -6 address add 2001:db8::2/128 dev lo nodad
v6_created=yes
.titan-runtime/bin/python -I scripts/titan_egress_fixture.py serve >"$work/fixture.json" &
fixture_pid=$!
for _ in {1..30}; do
  test ! -s "$work/fixture.json" || break
  kill -0 "$fixture_pid"
  sleep 0.2
done
test -s "$work/fixture.json"
sudo install -m 0644 scripts/titan_egress_fixture.py /srv/opsblaze/titan_egress_fixture.py
sudo install -m 0644 "$work/fixture.json" /srv/opsblaze/titan_egress_fixture.json
probe=(/srv/opsblaze/.venv/bin/python -I /srv/opsblaze/titan_egress_fixture.py)
endpoints=(--endpoints /srv/opsblaze/titan_egress_fixture.json)
sudo -u opsblaze "${probe[@]}" control "${endpoints[@]}"
# The comparison process gets its policy from the rendered API drop-in.
mapfile -t ip_policy < <(grep -E '^IPAddress(Allow|Deny)=.+' "$work/90-titan.conf")
test "${#ip_policy[@]}" -eq 2
sudo systemd-run --wait --pipe --quiet --collect --property=User=opsblaze \
  --property=NoNewPrivileges=yes --property=RuntimeMaxSec=12 \
  --property="${ip_policy[0]}" --property="${ip_policy[1]}" \
  "${probe[@]}" restricted "${endpoints[@]}"
sudo -u opsblaze "${probe[@]}" control "${endpoints[@]}"

sudo systemd-analyze verify /etc/systemd/system/opsblaze-api.service
sudo systemctl daemon-reload
api_created=yes
sudo systemctl start opsblaze-api.service
for _ in {1..25}; do
  if curl --noproxy '*' --max-time 2 --silent --fail http://127.0.0.1:8000/healthz >"$work/health.json"; then break; fi
  sleep 1
done
curl --noproxy '*' --max-time 2 --silent --fail http://127.0.0.1:8000/release-profile >"$work/profile.json"
main_pid="$(systemctl show opsblaze-api.service --property=MainPID --value)"
sudo /usr/bin/python3 - "$main_pid" <<'PY'
import pathlib
import sys
pid = int(sys.argv[1])
if pid < 2:
    raise RuntimeError("systemd did not start an API process")
env = pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
if b"OPSBLAZE_INFERENCE_MODE=local_only" not in env or any(x.startswith(b"OPENAI_API_KEY=") for x in env):
    raise RuntimeError("API process violated the local-only launch contract")
PY
.titan-runtime/bin/python - "$work/health.json" "$work/profile.json" <<'PY'
import json
import pathlib
import sys
health, profile = (json.loads(pathlib.Path(p).read_text()) for p in sys.argv[1:])
if (health != {"status": "ok"} or profile["effect_scope"] != "simulator_only"
        or profile["live_policy_promotion"] is not False):
    raise RuntimeError("unhealthy service or unexpected effect authority")
print(json.dumps({"scope": "DISPOSABLE_SYSTEMD_STAGING", "api_healthy": True,
                  "forced_local_only_mode": True, "provider_environment_removed": True,
                  "loopback_tcp_families": 2, "non_loopback_tcp_blocked_families": 2,
                  "live_effects_qualified": False}))
PY
