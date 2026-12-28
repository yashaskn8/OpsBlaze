"""Exercise exact checkpoint SQL in a disposable PostgreSQL standalone backend.

No network or socket listener is needed. This qualifies actual SQL in
one backend, not RLS enforcement, asyncpg transport, concurrent transactions,
or historical commit availability. The companion networkless Unix-socket fixture is separate.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_ingest import DOMAIN_V2, SecurityEventV2, canonical
from scripts.qualify_security_ingest import _pg_bin


def _exact_queries() -> dict[str, str]:
    tree = ast.parse(Path("backend/security_ingest.py").read_text(encoding="utf-8"))
    definitions = {node.name: node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)}
    found = {}
    for function, wanted in (
        ("read_events_receipt_bounded", ("SELECT source,event_id,observed,received,payload,signature",)),
        ("read_events_from_checkpoint", ("SELECT seq,source,event_id,observed,received,payload,signature",)),
        ("commit_checkpoint", ("INSERT INTO titan_ingest.checkpoint", "UPDATE titan_ingest.checkpoint SET")),
    ):
        matches = [
            " ".join(node.value.split()) for node in ast.walk(definitions[function])
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and node.value.strip().startswith(wanted)
        ]
        for sql in matches:
            if sql.startswith("SELECT source,event_id,observed,received,payload,signature"):
                key = "receipt"
            elif sql.startswith("SELECT seq,source,event_id,observed,received,payload,signature"):
                key = "initial" if "observed >= $2" in sql else "resume"
            else:
                key = "bootstrap" if sql.startswith("INSERT") else "advance"
            if key in found:
                raise AssertionError(f"ambiguous SQL {key}")
            found[key] = sql
    assert set(found) == {"receipt", "initial", "resume", "bootstrap", "advance"}
    return found


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _program(queries: dict[str, str]) -> str:
    # The input schema is repository-owned SQL, not external material.
    schema = " ".join(line for line in Path("scripts/security_ingest.sql").read_text().splitlines()
                      if not line.lstrip().startswith("--"))
    commands = [chunk.strip() for chunk in schema.split(";") if chunk.strip()]
    commands.extend([
        "CREATE ROLE exporter LOGIN NOINHERIT",
        "CREATE ROLE analyst LOGIN NOINHERIT",
        "CREATE ROLE unrelated LOGIN NOINHERIT",
        "GRANT USAGE ON SCHEMA titan_ingest TO exporter,analyst,unrelated",
        "GRANT SELECT ON ALL TABLES IN SCHEMA titan_ingest TO exporter,analyst,unrelated",
        "GRANT INSERT,UPDATE ON titan_ingest.checkpoint TO analyst",
        # Single-user backend bypass is independently exhibited on a tiny
        # unrelated deny-all table. It cannot establish network-session RLS.
        "CREATE TABLE public.standalone_rls_probe(id integer)",
        "INSERT INTO public.standalone_rls_probe VALUES(1)",
        "ALTER TABLE public.standalone_rls_probe ENABLE ROW LEVEL SECURITY",
        "CREATE POLICY deny_probe ON public.standalone_rls_probe FOR SELECT USING(false)",
        "GRANT SELECT ON public.standalone_rls_probe TO unrelated",
    ])
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    digest = hashlib.sha256(b"owned-test-only").hexdigest()
    public = key.public_key().public_bytes_raw().hex()
    commands.extend([
        f"INSERT INTO titan_ingest.source VALUES('t','s','metric','exporter','analyst',ARRAY['a'],decode('{public}','hex'),true)",
        f"INSERT INTO titan_ingest.batch(tenant,source,digest,key_pin) VALUES('t','s',decode('{digest}','hex'),decode('{hashlib.sha256(bytes.fromhex(public)).hexdigest()}','hex'))",
    ])
    end = datetime(2026, 12, 28, 12, tzinfo=UTC)
    specs = [
        ("first", end - timedelta(seconds=30), end - timedelta(seconds=10)),
        ("blocked", end + timedelta(seconds=1), end + timedelta(seconds=5)),
        ("late", end - timedelta(seconds=40), end + timedelta(seconds=10)),
    ]
    for event_id, observed, received in specs:
        event = SecurityEventV2(
            version=2, tenant="t", source="s", event_id=event_id, kind="metric", asset="a",
            observed=observed, action="recovery", outcome="success",
        )
        payload = canonical(event)
        signature = key.sign(DOMAIN_V2 + payload)
        commands.append(
            "INSERT INTO titan_ingest.event(tenant,source,digest,event_id,observed,payload,signature,received) "
            f"VALUES('t','s',decode('{digest}','hex'),'{event_id}',"
            f"{_sql_quote(observed.isoformat())},decode('{payload.hex()}','hex'),"
            f"decode('{signature.hex()}','hex'),{_sql_quote(received.isoformat())})"
        )
    commands.append("SET SESSION AUTHORIZATION analyst")
    for name, sql in queries.items():
        # Do not annotate PREPARE types: exercise the same parameter inference as asyncpg.
        commands.append(f"PREPARE {name} AS {sql}")
    commands.extend([
        "CREATE TEMP TABLE legacy_visible AS SELECT event_id,seq FROM titan_ingest.event WHERE tenant='t' AND observed >= '2026-12-28 11:00:00+00' AND observed < '2026-12-28 12:00:00+00' AND source=ANY(ARRAY['s']) ORDER BY seq LIMIT 4",
        "DO $$ BEGIN IF (SELECT array_agg(event_id ORDER BY seq) FROM legacy_visible) IS DISTINCT FROM ARRAY['first','late'] THEN RAISE EXCEPTION 'original transient filter mechanism mismatch'; END IF; END $$",
        "CREATE TEMP TABLE initial_rows AS EXECUTE initial('t','2026-12-28 11:00:00+00',ARRAY['s'],4)",
        "DO $$ BEGIN IF (SELECT array_agg(event_id ORDER BY seq) FROM initial_rows) IS DISTINCT FROM ARRAY['first','blocked','late'] THEN RAISE EXCEPTION 'initial query dropped visible row'; END IF; END $$",
        "CREATE TEMP TABLE resume_rows AS EXECUTE resume('t',1,ARRAY['s'],3)",
        "DO $$ BEGIN IF (SELECT array_agg(event_id ORDER BY seq) FROM resume_rows) IS DISTINCT FROM ARRAY['blocked','late'] THEN RAISE EXCEPTION 'resume query dropped visible row'; END IF; END $$",
        "CREATE TEMP TABLE receipt_rows AS EXECUTE receipt('t','2026-12-28 11:00:00+00','2026-12-28 12:00:00+00','2026-12-28 12:00:00+00',ARRAY['s'],4)",
        "DO $$ BEGIN IF (SELECT array_agg(event_id) FROM receipt_rows) IS DISTINCT FROM ARRAY['first'] THEN RAISE EXCEPTION 'receipt bound failed'; END IF; END $$",
        "EXECUTE bootstrap('t','worker','2026-12-28 11:59:30+00','s','first','2026-12-28 11:59:50+00',1,'2026-12-28 12:00:00+00',1,0)",
        "EXECUTE bootstrap('t','worker','2026-12-28 11:59:30+00','s','first','2026-12-28 11:59:50+00',1,'2026-12-28 12:00:00+00',1,0)",
        "DO $$ BEGIN IF (SELECT events_processed FROM titan_ingest.checkpoint WHERE tenant='t' AND consumer='worker') IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'retry inflated count'; END IF; END $$",
        "EXECUTE bootstrap('t','worker','2026-12-28 11:59:20+00','s','late','2026-12-28 12:00:10+00',3,'2026-12-28 12:01:00+00',3,0)",
        "DO $$ BEGIN IF (SELECT last_seq FROM titan_ingest.checkpoint WHERE tenant='t' AND consumer='worker') IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'stale overlap advanced'; END IF; END $$",
        "EXECUTE advance('t','absent','2026-12-28 11:59:20+00','s','late','2026-12-28 12:00:10+00',3,'2026-12-28 12:01:00+00',2,1)",
        "DO $$ BEGIN IF EXISTS(SELECT 1 FROM titan_ingest.checkpoint WHERE tenant='t' AND consumer='absent') THEN RAISE EXCEPTION 'stale cursor created checkpoint'; END IF; END $$",
        "EXECUTE advance('t','worker','2026-12-28 11:59:20+00','s','late','2026-12-28 12:00:10+00',3,'2026-12-28 12:01:00+00',2,1)",
        "EXECUTE advance('t','worker','2026-12-28 11:59:20+00','s','late','2026-12-28 12:00:10+00',3,'2026-12-28 12:01:00+00',2,1)",
        "DO $$ BEGIN IF (SELECT last_seq FROM titan_ingest.checkpoint WHERE tenant='t' AND consumer='worker') IS DISTINCT FROM 3 OR (SELECT events_processed FROM titan_ingest.checkpoint WHERE tenant='t' AND consumer='worker') IS DISTINCT FROM 3 THEN RAISE EXCEPTION 'advance or retry accounting failed'; END IF; END $$",
        "SET SESSION AUTHORIZATION DEFAULT",
        "SET SESSION AUTHORIZATION unrelated",
        "DO $$ BEGIN IF (SELECT count(*) FROM public.standalone_rls_probe) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'standalone RLS probe did not reproduce mode-specific bypass'; END IF; END $$",
        "SET SESSION AUTHORIZATION DEFAULT",
        "SELECT 'checkpoint_visibility_sql_qualified' AS completed",
    ])
    return "\n".join(command.rstrip(";") + ";" for command in commands) + "\n"


def main() -> None:
    queries = _exact_queries()
    with tempfile.TemporaryDirectory(prefix="checkpoint-sql-", dir="/tmp") as root:
        db = str(Path(root) / "db")
        subprocess.run([_pg_bin("initdb"), "-D", db, "-U", "lab", "-A", "trust",
                        "--auth-host=reject", "--locale=C", "-E", "UTF8"], check=True,
                       stdout=subprocess.DEVNULL)
        result = subprocess.run([_pg_bin("postgres"), "--single", "-D", db, "postgres"],
                                input=_program(queries), text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, check=True, timeout=45)
        if re.search(r"(?:ERROR|FATAL|PANIC):", result.stdout) or "checkpoint_visibility_sql_qualified" not in result.stdout:
            raise RuntimeError(result.stdout[-12000:])
        print(json.dumps({
            "scope": "PostgreSQL standalone actual exact SQL, synthetic signed rows; no socket or RLS qualification",
            "query_sha256": {name: hashlib.sha256(sql.encode()).hexdigest() for name, sql in queries.items()},
            "all_native_sql_assertions_passed": True,
            "native_sql_output_sha256": hashlib.sha256(result.stdout.encode()).hexdigest(),
            "native_asyncpg_socket_test_passed": False,
            "standalone_mode_rls_bypass_reproduced_on_deny_all_probe": True,
            "rls_network_session_qualified": False,
            "concurrent_transactions_qualified": False,
            "zero_loss_concurrency_claim": False,
            "effect_authorized": False,
        }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
