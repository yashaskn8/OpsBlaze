"""Bounded, fail-closed reads of publicly published benchmark files, not a general network client."""

import os
import tempfile
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PUBLIC_SOURCES = frozenset(
    {"api.osv.dev", "raw.githubusercontent.com", "huggingface.co", "pypi.org"}
)
# Exact publisher-controlled transfer endpoints, intentionally excluding shared S3
# hosts. Sources: https://huggingface.co/.well-known/meta.json and
# https://huggingface.co/blog/migrating-the-hub-to-xet . Fail closed on new hosts.
HF_TRANSFER_HOSTS = frozenset(
    {
        "huggingface.co",
        "cas-bridge.xethub.hf.co",
        "transfer.xethub.hf.co",
        "transfer.xethub-eu.hf.co",
        "cdn-lfs.hf.co",
        "cdn-lfs-us-1.hf.co",
        "cdn-lfs-eu-1.hf.co",
        "aws.cdn.hf.co",
        "us.aws.cdn.hf.co",
        "us-east-1.aws.cdn.hf.co",
        "us-west-2.aws.cdn.hf.co",
        "eu-west-3.aws.cdn.hf.co",
        "ap-southeast-1.aws.cdn.hf.co",
        "us.gcp.cdn.hf.co",
        "us-east1.us.gcp.cdn.hf.co",
        "us-central1.us.gcp.cdn.hf.co",
        "us-west4.us.gcp.cdn.hf.co",
        "europe-west4.us.gcp.cdn.hf.co",
        "asia-southeast1.us.gcp.cdn.hf.co",
    }
)
ADVISORY_BYTES = 2 * 1024 * 1024
STRUCTURED_SAMPLE_BYTES = 8 * 1024 * 1024
# Prior OpenRCA runs stream large day files to disk; never hold that cap in RAM.
TELEMETRY_FILE_BYTES = 4 * 1024**3


def _https(url: str, allowed_hosts: frozenset[str]) -> str:
    parsed = urlsplit(url)
    if (
        not url.startswith("https://")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "#" in url
        or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url)
        or parsed.port not in (None, 443)
        or parsed.hostname not in allowed_hosts
    ):
        raise ValueError("unexpected historical evidence source")
    return parsed.hostname


class _HttpsRedirect(HTTPRedirectHandler):
    def __init__(self, origin_host: str) -> None:
        super().__init__()
        # Keep the original publisher's policy through every hop in the chain.
        self.allowed_hosts = (
            HF_TRANSFER_HOSTS
            if origin_host == "huggingface.co"
            else frozenset({origin_host})
        )

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https(newurl, self.allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_source(url: str, agent: str, timeout: int):
    origin_host = _https(url, PUBLIC_SOURCES)
    request = Request(url, headers={"User-Agent": agent, "Accept-Encoding": "identity"})
    return build_opener(_HttpsRedirect(origin_host)).open(request, timeout=timeout)


def _chunks(response, limit: int) -> Iterator[bytes]:
    if not isinstance(limit, int) or limit < 1:
        raise ValueError("invalid historical evidence byte limit")
    if response.status != 200 or response.headers.get("Content-Range") is not None:
        raise ValueError("partial or unsuccessful historical evidence response")
    stated = response.headers.get("Content-Length")
    if stated is not None:
        if not (stated.isascii() and stated.isdecimal() and len(stated) <= 20):
            raise ValueError("invalid historical evidence length")
        stated = int(stated)
        if stated > limit:
            raise ValueError("historical evidence exceeds byte limit")
    used = 0
    while True:
        part = response.read(min(1024 * 1024, limit - used + 1))
        if not part:
            break
        used += len(part)
        if used > limit:
            raise ValueError("historical evidence exceeds byte limit")
        yield part
    if used == 0 or (stated is not None and used != stated):
        raise ValueError("incomplete historical evidence response")


def read_source(url, *, agent, timeout, limit):
    with open_source(url, agent, timeout) as response:
        return b"".join(_chunks(response, limit))


def download_source(url, dest: Path, *, agent, timeout, limit=TELEMETRY_FILE_BYTES):
    """Publish no partial artifact, including when the destination already exists."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    digest = sha256()
    try:
        with (
            open_source(url, agent, timeout) as response,
            tempfile.NamedTemporaryFile(
                dir=dest.parent, prefix=".opsblaze-evidence-", delete=False
            ) as target,
        ):
            temp = Path(target.name)
            for chunk in _chunks(response, limit):
                target.write(chunk)
                digest.update(chunk)
        os.replace(temp, dest)
        return digest.hexdigest()
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
