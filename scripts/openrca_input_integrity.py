"""Assert the historical frozen OpenRCA content contract before exposing bytes or scorers."""

from __future__ import annotations
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "docs/engineering/omega_xiii_rca/openrca_fixed_inputs.json"
)
PREFIX = "https://huggingface.co/datasets/cdreetz/OpenRCA/resolve/main/"


class OpenRCAInputError(ValueError):
    """An expected frozen raw observation could not be established; never score the partial date."""


@lru_cache(maxsize=1)
def _known() -> dict[str, dict[str, int | str]]:
    with MANIFEST.open(encoding="utf-8") as f:
        raw = json.load(f)["files"]
    if not isinstance(raw, dict) or not raw:
        raise OpenRCAInputError("empty frozen source manifest")
    for item in raw.values():
        sha = item.get("sha256")
        size = item.get("bytes")
        if (
            not isinstance(sha, str)
            or len(sha) != 64
            or any(c not in "0123456789abcdef" for c in sha)
            or type(size) is not int
            or not 0 < size <= 4 * 1024**3
        ):
            raise OpenRCAInputError("invalid frozen source receipt")
    return raw


def receipt(url: str) -> dict[str, int | str] | None:
    return _known().get(url.removeprefix(PREFIX)) if url.startswith(PREFIX) else None


def frozen_day(system: str, day: str) -> bool:
    prefix = f"{system}/telemetry/{day}/"
    return any(k.startswith(prefix) for k in _known())


def check_cached(url: str, path: Path) -> str:
    pin = receipt(url)
    if pin and path.stat().st_size != pin["bytes"]:
        raise OpenRCAInputError("frozen OpenRCA source length mismatch: " + path.name)
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    if pin and sha != pin["sha256"]:
        raise OpenRCAInputError("frozen OpenRCA source SHA mismatch: " + path.name)
    return sha


def checked_fetch(
    fetch: Callable[[str, Path], str],
    url: str,
    dest: Path,
    *,
    stream_computes_sha: bool = False,
) -> str:
    """Verify caller-specific expected content in a private directory before atomic publication.

    Unknown dates have no trusted historical reference and retain the downloader's usual
    transport validation; they must not be treated as a reexecution of this frozen cohort.
    """
    pin = receipt(url)
    if pin is None:
        return fetch(url, dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".openrca-verify-", dir=dest.parent
    ) as temp:
        stage = Path(temp) / dest.name
        try:
            observed = fetch(url, stage)
            if not stage.is_file() or stage.stat().st_size != pin["bytes"]:
                raise OpenRCAInputError(
                    "frozen OpenRCA source length mismatch: " + dest.name
                )
            if observed != pin["sha256"]:
                raise OpenRCAInputError(
                    "frozen OpenRCA source SHA mismatch: " + dest.name
                )
            # Default downloader hashes the stream as written. Arbitrary supplied extraction
            # callbacks must also prove the bytes on disk rather than return an asserted digest.
            if not stream_computes_sha:
                check_cached(url, stage)
        except OpenRCAInputError:
            raise
        except (OSError, ValueError) as exc:
            raise OpenRCAInputError(
                "frozen OpenRCA input unavailable or invalid: " + dest.name
            ) from exc
        os.replace(stage, dest)
        return observed
