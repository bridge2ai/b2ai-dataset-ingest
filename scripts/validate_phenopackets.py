"""Validate written phenopackets against linkml-phenopackets (Phenopacket v2). Counts only.

Safe on packets built from the real releases. For each directory it prints how many packets it
read and how many are valid and, for each kind of problem, where it is in the packet (array
indices as ``*``, any name the schema does not define as ``?``), the required fields missing,
and how many errors and packets have it. Never a file name (a participant id), a value, or the
validator's own message, which quotes the value.

    uv sync --extra linkml
    .venv/bin/python scripts/validate_phenopackets.py <dir of packets> [<dir> ...]

It checks structure, types, enums and required fields, and counts any field the schema does not
define as an error. It does not check ontology semantics; phenopacket-tools does those. Where a
field may hold one of several classes, jsonschema reports the one problem that best explains
the failure, so an object with two problems shows one until that is fixed. Exits 0 when every
packet in every directory is valid, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("dirs", nargs="+", type=Path, metavar="DIR", help="<id>.json packets")
    args = parser.parse_args()

    from b2ai_dataset_ingest.linkml_native.validation import Tally

    failed = False
    for directory in args.dirs:
        tally, unreadable = Tally(), 0
        for path in sorted(directory.glob("*.json")):
            try:
                packet = json.loads(path.read_text())
            except (OSError, ValueError):  # not printed: the message can quote the file
                unreadable += 1
                continue
            tally.add(packet)
        print(f"{directory}:")
        print("\n".join("  " + line for line in tally.lines()))
        if unreadable:
            print(f"  {unreadable} files not readable as JSON")
        if not tally.packets and not unreadable:
            print("  no .json files here")
        failed |= bool(unreadable) or not tally.packets or tally.valid < tally.packets
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
