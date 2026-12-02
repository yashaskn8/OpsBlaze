"""Operator-only subscription and metering sandbox. No customer billing authority."""
import re
import sqlite3
from dataclasses import dataclass
from datetime import date

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


@dataclass(frozen=True)
class Plan:
    code: str
    currency: str
    base_minor: int
    included: int
    maximum: int
    overage_minor: int


def _identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("invalid sandbox identity")
    return value


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected ISO calendar date")
    return value


def _plan(plan):
    _identifier(plan.code)
    if not isinstance(plan.currency, str) or not re.fullmatch(r"[A-Z]{3}", plan.currency):
        raise ValueError("invalid currency code")
    if any(type(v) is not int or not 0 <= v <= 1_000_000
           for v in (plan.base_minor, plan.included, plan.maximum, plan.overage_minor)) or plan.included > plan.maximum:
        raise ValueError("invalid sandbox plan")


def initialize(db: sqlite3.Connection):
    """Use only a dedicated sandbox database, not the production database."""
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS sandbox_subscription (
            tenant TEXT NOT NULL, cycle TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL,
            code TEXT NOT NULL, currency TEXT NOT NULL, base_minor INTEGER NOT NULL,
            included INTEGER NOT NULL, maximum INTEGER NOT NULL, overage_minor INTEGER NOT NULL,
            PRIMARY KEY(tenant,cycle))""")
        db.execute("""CREATE TABLE IF NOT EXISTS sandbox_usage (
            tenant TEXT NOT NULL, cycle TEXT NOT NULL, event_id TEXT NOT NULL, occurred_at TEXT NOT NULL,
            PRIMARY KEY(tenant,event_id), FOREIGN KEY(tenant,cycle) REFERENCES sandbox_subscription(tenant,cycle))""")


def onboard(db, tenant: str, cycle: str, start: str, end: str, plan: Plan):
    tenant, cycle = _identifier(tenant), _identifier(cycle)
    start, end = _date(start), _date(end)
    if start >= end:
        raise ValueError("invalid billing interval")
    _plan(plan)
    values = (tenant, cycle, start, end, plan.code, plan.currency, plan.base_minor,
              plan.included, plan.maximum, plan.overage_minor)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM sandbox_subscription WHERE tenant=? AND cycle=?", (tenant, cycle)).fetchone()
        if row is not None:
            if tuple(row) != values:
                raise ValueError("conflicting sandbox subscription")
            return
        if db.execute("SELECT 1 FROM sandbox_subscription WHERE tenant=? AND start_at<? AND end_at>? LIMIT 1",
                      (tenant, end, start)).fetchone():
            raise ValueError("overlapping sandbox subscription")
        db.execute("INSERT INTO sandbox_subscription VALUES (?,?,?,?,?,?,?,?,?,?)", values)


def _cycle(db, tenant, cycle):
    row = db.execute("""SELECT start_at,end_at,code,currency,base_minor,included,maximum,overage_minor
        FROM sandbox_subscription WHERE tenant=? AND cycle=?""", (_identifier(tenant), _identifier(cycle))).fetchone()
    if row is None:
        raise ValueError("sandbox subscription not found")
    return row


def meter(db, tenant: str, cycle: str, event_id: str, occurred_at: str):
    """Exactly one synthetic investigation unit per tenant/event; retry-safe."""
    _identifier(event_id)
    occurred_at = _date(occurred_at)
    with db:
        db.execute("BEGIN IMMEDIATE")
        start, end, _, _, _, _, maximum, _ = _cycle(db, tenant, cycle)
        if not start <= occurred_at < end:
            raise ValueError("event outside subscription interval")
        existing = db.execute("SELECT cycle,occurred_at FROM sandbox_usage WHERE tenant=? AND event_id=?",
                              (tenant, event_id)).fetchone()
        if existing is not None:
            if tuple(existing) != (cycle, occurred_at):
                raise ValueError("conflicting sandbox usage event")
            return False
        count = db.execute("SELECT count(*) FROM sandbox_usage WHERE tenant=? AND cycle=?", (tenant, cycle)).fetchone()[0]
        if count >= maximum:
            raise ValueError("sandbox entitlement exhausted")
        db.execute("INSERT INTO sandbox_usage VALUES (?,?,?,?)", (tenant, cycle, event_id, occurred_at))
    return True


def preview(db, tenant: str, cycle: str) -> dict:
    """Read an internally consistent quote, never an invoice or payment request."""
    with db:
        db.execute("BEGIN")
        start, end, code, currency, base, included, maximum, overage = _cycle(db, tenant, cycle)
        used = db.execute("SELECT count(*) FROM sandbox_usage WHERE tenant=? AND cycle=?", (tenant, cycle)).fetchone()[0]
    excess = max(0, used - included)
    return {"scope": "COMMERCIAL_SANDBOX_ONLY", "tenant": tenant, "cycle": cycle,
            "start": start, "end": end, "plan": code, "currency": currency,
            "investigations": used, "remaining_entitlement": maximum - used,
            "included": included, "excess": excess, "estimated_minor": base + excess * overage,
            "charge_authorized": False}
