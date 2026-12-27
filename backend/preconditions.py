"""Parse OpsBlaze's single-value concurrency preconditions, not general HTTP ETags."""

from fastapi import HTTPException

# Stored version, revision, attempt and epoch columns are PostgreSQL INTEGER.
MAX_REVISION = 2**31 - 1


def _single_token(header: str, limit: int) -> str | None:
    # Bound length before slicing, validation, or int conversion. Existing
    # clients use bare versions; also accept exactly one pair of quotes.
    if len(header) > limit + 2:
        return None
    if header.startswith('"') and header.endswith('"'):
        header = header[1:-1]
    if not 1 <= len(header) <= limit or not header.isascii() or '"' in header:
        return None
    return header


def revision_precondition(header: str, detail: str, *, digits: int = 10, status: int = 400) -> int:
    token = _single_token(header, digits)
    if token is not None and token.isdecimal():
        revision = int(token)
        if revision <= MAX_REVISION:
            return revision
    raise HTTPException(status, detail)


def state_precondition(header: str) -> str:
    token = _single_token(header, 64)
    if token is None or not all(c.isupper() or c.isdecimal() or c == "_" for c in token):
        raise HTTPException(400, "If-Match must be the evaluation state")
    return token
