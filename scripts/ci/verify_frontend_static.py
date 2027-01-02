"""Compare actual loopback HTTP responses with the same downloaded build artifact."""
from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import http.client
import json
from pathlib import Path
import re

ASSET = re.compile(r"/assets/[A-Za-z0-9_.-]+\.js")


class EntryParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        source = attr.get("src")
        if tag == "script" and attr.get("type") == "module" and source and ASSET.fullmatch(source):
            self.entries.append(source)


def get_exact(port: int, route: str, expected: Path, mime: frozenset[str]) -> dict:
    payload = expected.read_bytes()
    if not payload:
        raise ValueError(f"empty build artifact: {expected.name}")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", route)
        result = connection.getresponse()
        # Read at most one more byte than the expected artifact; detect truncation/extra content.
        actual = result.read(len(payload) + 1)
        if result.status != 200 or actual != payload:
            raise ValueError(f"static content mismatch: {route}; HTTP {result.status}")
        media = result.headers.get_content_type()
        if media not in mime:
            raise ValueError(f"static MIME mismatch: {route}; {media}")
        return {"route": route, "http": result.status, "media": media,
                "bytes": len(actual), "sha256": hashlib.sha256(actual).hexdigest()}
    finally:
        connection.close()


def verify(directory: Path, port: int) -> dict:
    if not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    index = directory / "index.html"
    parser = EntryParser()
    parser.feed(index.read_text(encoding="utf-8"))
    if len(parser.entries) != 1:
        raise ValueError("expected exactly one hashed static entry JS in index.html")
    entry = parser.entries[0]
    return {
        "scope": "static frontend artifact only; no backend or production claim",
        "root": get_exact(port, "/", index, frozenset({"text/html"})),
        "entry_js": get_exact(port, entry, directory / entry[1:], frozenset({"text/javascript", "application/javascript"})),
    }


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument("--artifact", type=Path, required=True)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument("--receipt", type=Path, required=True)
    args = cli.parse_args()
    receipt = verify(args.artifact, args.port)
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
