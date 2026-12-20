# TITAN local-only Python candidate (Linux x86-64, Python 3.12)

This is a parallel native Python package path, not a new supported release
profile, a deployment recipe, or a production qualification. Keep the
Community build and its existing lock unchanged until migration is approved.

From a clean checkout of the TITAN draft:

```sh
python3.12 -m venv .titan-build
.titan-build/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-build.lock
.titan-build/bin/python -m build --no-isolation --wheel --outdir dist
python3.12 -m venv .titan-runtime
.titan-runtime/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-titan-linux.lock
.titan-runtime/bin/python -m pip install --no-deps dist/*.whl
.titan-runtime/bin/python -m pip check
export OPSBLAZE_INFERENCE_MODE=local_only
.titan-runtime/bin/python -I scripts/verify_titan_package.py requirements-titan-linux.lock
```

The lock includes local scikit-learn and observability but not the OpenAI SDK or
A2A extra. Do not install Community's `ai` extra into this environment. Regenerate
with the command in the lock and independently review any dependency change.

For the API candidate, use `uvicorn backend.titan_api:create_app --factory`
rather than the Community entry point. The factory refuses to start without
`OPSBLAZE_INFERENCE_MODE=local_only`. Apply the same mode to every worker and
CLI process; do not provide model credentials. In local-only mode, the
legacy HTTP/SDK request boundaries refuse execution and the advisory runner
falls back without consulting cached model advice. An explicit attempt to
enable legacy advisory causes a settings error instead of silently enabling it.
Approved operational APIs (for example PostgreSQL, Temporal and telemetry)
are not inference APIs and still follow their existing controls.

Verification starts the installed ASGI app in-process, checks two read-only
endpoints, exercises a tiny local classifier, and fails if these actions call
Python socket connect/dns/send APIs. This is a smoke test, not network policy,
statistical calibration evidence, a full service startup, or a production test.
Existing simulator-only recovery and promotion restrictions are unchanged.
A production installer/service configuration, independent network egress
policies and native integration qualification remain open.
