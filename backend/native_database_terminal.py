"""Dependency-free interpretation of explicitly captured native PostgreSQL errors.

The SQLSTATE and the actual driver exception class must agree. Known operation
termination conditions do not establish a lock holder, an exclusive incident
cause, or authorization to intervene in the database.
"""
from __future__ import annotations

# PostgreSQL SQLSTATE class 40: transaction rollback; class 55: object not
# in prerequisite state. The exact asyncpg classes are bound rather than
# treating a generic exception or the entire class as specific contention.
# Reference: https://www.postgresql.org/docs/current/errcodes-appendix.html
_POSTGRES_TERMINALS = {
    "55P03": ("LockNotAvailableError", "observed_postgresql_lock_unavailable"),
    "40P01": ("DeadlockDetectedError", "observed_postgresql_deadlock"),
    "40001": ("SerializationError", "observed_postgresql_serialization_failure"),
}


def postgres_terminal_mechanism(sqlstate: object, exception_type: object) -> str | None:
    """Return the known paired native condition, or no supported mechanism."""
    if type(sqlstate) is not str or type(exception_type) is not str:
        return None
    known = _POSTGRES_TERMINALS.get(sqlstate)
    return known[1] if known is not None and known[0] == exception_type else None
