"""Compare the LinkML-native Voice transform with production on a phenotype tree. Counts only.

Made for the real release, which only its data owner may run. It runs both pipelines in
memory and writes nothing. Nothing it prints names a participant or quotes a cell: it
reports, per packet section and per source table, how many items each pipeline produced and
how many packets differ, so a difference can be traced to a table without opening a packet.

    uv sync --extra linkml
    sudo -u b2aidata .venv/bin/python scripts/linkml_voice_parity.py --input <phenotype dir>

Phenotypic features are compared as a set: production orders them by the SSSOM file's rows,
the LinkML specs by the order the items are asked. Exits 0 when every packet matches,
1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
SECTIONS = ("subject", "diseases", "measurements", "phenotypicFeatures", "metaData")


def _comparable(section: str, value):
    if section == "phenotypicFeatures" and isinstance(value, list):
        return sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
    return value


def _assay_tables(voice: Path) -> dict[str, str]:
    """Assay code -> the table(s) whose spec writes it (LOINC:69722-7 ends PHQ-9 and GAD-7)."""
    tables: dict[str, set[str]] = {}
    for spec in sorted(voice.glob("*.transform.yaml")):
        for derivation in yaml.safe_load(spec.read_text())["class_derivations"]:
            scored = derivation.get("ScoredAnswer")
            if not scored:
                continue
            for mapping in scored["slot_derivations"]["assay"]["value_mappings"].values():
                tables.setdefault(mapping["value"]["id"], set()).add(spec.name.split(".")[0])
    return {code: "|".join(sorted(names)) for code, names in tables.items()}


def _count(packets: dict[str, dict], section: str) -> int:
    """Items in a list section; packets that have it, for a single-valued one."""
    total = 0
    for packet in packets.values():
        value = packet.get(section)
        total += len(value) if isinstance(value, list) else int(value is not None)
    return total


def _by_table(packets: dict[str, dict], assays: dict[str, str]) -> tuple[Counter, Counter]:
    measurements, features = Counter(), Counter()
    for packet in packets.values():
        for m in packet.get("measurements", []):
            measurements[assays.get(m["assay"]["id"], "(unknown assay)")] += 1
        for f in packet.get("phenotypicFeatures", []):
            reference = (f.get("evidence") or [{}])[0].get("reference", {}).get("id", "")
            features[reference.split(":", 1)[-1].split(".", 1)[0] or "(no evidence)"] += 1
    return measurements, features


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", "-i", type=Path, required=True, help="the phenotype/ dir")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    from google.protobuf.json_format import MessageToJson

    from b2ai_dataset_ingest.emitters import PhenopacketEmitter
    from b2ai_dataset_ingest.linkml_native import runner
    from b2ai_dataset_ingest.sources.voice import VoiceSource

    voice = REPO / "linkml" / "voice"
    source = VoiceSource(root=args.input, config_dir=REPO / "config" / "voice")
    emitter = PhenopacketEmitter()
    theirs = {
        p.individual.id: json.loads(MessageToJson(emitter.emit(p))) for p in source.read()
    }
    report = runner.RunReport()
    metadata = runner.load_metadata()
    ours = {
        p["id"]: json.loads(MessageToJson(runner.to_message(p, metadata, report)))
        for p in runner.run(voice, args.input, report)
    }

    print("LinkML-native Voice transform vs production (counts only)")
    print(f"packets: production {len(theirs)}, linkml {len(ours)}; "
          f"only in production {len(set(theirs) - set(ours))}, "
          f"only in linkml {len(set(ours) - set(theirs))}")
    both = sorted(set(theirs) & set(ours))
    print(f"{'section':20s} {'production':>11s} {'linkml':>8s} {'packets differing':>18s}")
    mismatched = len(set(theirs) ^ set(ours))
    for section in SECTIONS:
        differ = sum(
            1 for pid in both
            if _comparable(section, theirs[pid].get(section))
            != _comparable(section, ours[pid].get(section))
        )
        mismatched += differ
        print(f"{section:20s} {_count(theirs, section):11d} {_count(ours, section):8d} "
              f"{differ:18d}")

    assays = _assay_tables(voice)
    (m_theirs, f_theirs), (m_ours, f_ours) = _by_table(theirs, assays), _by_table(ours, assays)
    for title, a, b in (("measurements", m_theirs, m_ours), ("features", f_theirs, f_ours)):
        print(f"{title} by table (production / linkml):")
        for table in sorted(set(a) | set(b)):
            flag = "" if a[table] == b[table] else "   <-- differs"
            print(f"  {table:40s} {a[table]:7d} / {b[table]:7d}{flag}")
    print("LinkML run:")
    print("\n".join("  " + line for line in report.lines()))
    print("result:", "every packet matches" if not mismatched else f"{mismatched} mismatches")
    return 0 if not mismatched else 1


if __name__ == "__main__":
    sys.exit(main())
