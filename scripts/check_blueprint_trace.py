"""Reconcile the user-supplied blueprint with the atomic OpsBlaze inventory."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import re


def reconcile(pdf, audit, omega):
    from pypdf import PdfReader

    with pdf.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
        if digest != audit["blueprint"]["sha256"]:
            raise ValueError("blueprint digest mismatch")
        stream.seek(0)
        pages = PdfReader(stream).pages
        if len(pages) != audit["blueprint"]["pages"]:
            raise ValueError("blueprint page count mismatch")
        atoms = {row["id"]: row for row in omega["requirements"] if row["origin"] == "ORIGINAL"}
        sections = []
        mapped = set()
        for cap in audit["capabilities"]:
            first, last = cap["pdf_pages"]
            section = cap["section"]
            identifier = cap["capability"]
            if not 1 <= first <= last <= len(pages):
                raise ValueError(f"invalid page range for {identifier}")
            start = " ".join(pages[first - 1].extract_text().split())
            if not re.search(rf"\b{re.escape(section)}\s+{re.escape(identifier)}\s+[—–-]", start):
                raise ValueError(f"missing source heading for {identifier}")
            children = []
            for parent in cap["requirements"]:
                for child in omega["traceability"][parent["id"]]:
                    row = atoms[child]
                    if child in mapped or row["original_id"] != parent["id"] or not row["source_section"].startswith("§" + section + " "):
                        raise ValueError(f"misattributed atomic row {child}")
                    children.append(child)
                    mapped.add(child)
            sections.append({"capability": identifier, "section": section, "pages": [first, last],
                             "anchors": len(cap["requirements"]), "atomic_rows": children})
        if mapped != atoms.keys():
            raise ValueError("unmapped atomic row")
        return {"scope": "capability headings, page spans and ledger links", "blueprint_sha256": digest,
                "pages": len(pages), "sections": sections, "original_atoms": len(mapped)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    args = parser.parse_args()
    docs = Path(__file__).resolve().parents[1] / "docs"
    report = reconcile(args.pdf, json.loads((docs / "requirements-audit.json").read_bytes()),
                       json.loads((docs / "requirements-omega.json").read_bytes()))
    print(json.dumps(report, indent=2))
