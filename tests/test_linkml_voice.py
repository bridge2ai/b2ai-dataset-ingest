"""The LinkML-native Voice transform (linkml/voice) against the production reader.

Production is the oracle: both pipelines read the same tables and the packets must come out
the same. Compared per participant, on:

* the public synthetic release, when fetched (scripts/fetch_synthetic_data.sh);
* the hand-made multi-session fixture (tests/data/multisession), which has what the
  synthetic release lacks: a second session, a VHI-10 total, both sex columns filled;
* that fixture with the session columns renamed as the real release names them
  (phq_9_session_id, vhi_session_id) and none in the diagnosis file, as in the real release;
* that fixture with no session columns at all, where neither pipeline may merge rows.

Needs the ``linkml`` extra; skipped without it.
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("linkml_map")

from google.protobuf.json_format import MessageToJson  # noqa: E402

from b2ai_dataset_ingest.emitters import PhenopacketEmitter  # noqa: E402
from b2ai_dataset_ingest.linkml_native import runner  # noqa: E402
from b2ai_dataset_ingest.sources.voice import VoiceSource  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
VOICE = REPO / "linkml" / "voice"
CONFIG = REPO / "config" / "voice"
SYNTHETIC = (
    REPO / "data" / "synthetic" / "voice_dgp" / "b2ai-voice-synthetic-phenotype" / "output"
    / "phenotype"
)
MULTISESSION = REPO / "tests" / "data" / "multisession"

#: Which questionnaire tables production reads: None is every one it has a config for, the
#: same eleven linkml/voice has a schema for.
QUESTIONNAIRES = None
#: The packet sections compared so far.
SECTIONS = ("subject", "diseases", "measurements", "phenotypicFeatures")
#: Compared as sets, not lists. Production orders one questionnaire's features by the rows of
#: the SSSOM file that gates them; the specs order them as the items are asked, like the
#: measurements. The order of phenotypicFeatures carries no meaning in a phenopacket.
UNORDERED = {"phenotypicFeatures"}

#: Column renames per file, as the real release names them (None: the column is absent).
REAL_HEADERS = {
    "questionnaire/phq9.tsv": {"session_id": "phq_9_session_id"},
    "questionnaire/vhi10.tsv": {"session_id": "vhi_session_id"},
    "diagnosis/parkinsons_disease.tsv": {"session_id": None},
}
NO_SESSION = {
    "questionnaire/phq9.tsv": {"session_id": None},
    "questionnaire/vhi10.tsv": {"session_id": None},
}


def _rewrite(source: Path, dest: Path, renames: dict[str, dict[str, str | None]]) -> Path:
    """Copy a phenotype tree, renaming (or, to None, dropping) columns of the named files."""
    shutil.copytree(source, dest)
    for name, columns in renames.items():
        path = dest / name
        with open(path, newline="") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        header = [columns.get(c, c) for c in rows[0] if columns.get(c, c) is not None]
        with open(path, "w", newline="") as handle:
            writer = csv.DictWriter(handle, header, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {columns.get(c, c): v for c, v in row.items() if columns.get(c, c) is not None}
                )
    return dest


def production(phenotype_dir: Path) -> dict[str, dict]:
    source = VoiceSource(root=phenotype_dir, config_dir=CONFIG, questionnaires=QUESTIONNAIRES)
    emitter = PhenopacketEmitter()
    return {
        participant.individual.id: json.loads(MessageToJson(emitter.emit(participant)))
        for participant in source.read()
    }


def linkml(phenotype_dir: Path) -> dict[str, dict]:
    metadata = runner.load_metadata()
    return {
        packet["id"]: json.loads(MessageToJson(runner.to_message(packet, metadata)))
        for packet in runner.run(VOICE, phenotype_dir)
    }


def _comparable(section: str, value):
    if section in UNORDERED and isinstance(value, list):
        return sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
    return value


@pytest.fixture(
    scope="module", params=["synthetic", "multisession", "real-headers", "no-session"]
)
def both(request, tmp_path_factory) -> tuple[dict[str, dict], dict[str, dict]]:
    if request.param == "synthetic":
        if not SYNTHETIC.is_dir():
            pytest.skip("synthetic data not fetched (run scripts/fetch_synthetic_data.sh)")
        tree = SYNTHETIC
    elif request.param == "multisession":
        tree = MULTISESSION
    else:
        renames = REAL_HEADERS if request.param == "real-headers" else NO_SESSION
        tree = _rewrite(MULTISESSION, tmp_path_factory.mktemp(request.param) / "tree", renames)
    return production(tree), linkml(tree)


def test_same_participants(both):
    theirs, ours = both
    assert sorted(ours) == sorted(theirs)


@pytest.mark.parametrize("section", SECTIONS)
def test_section_matches_production(both, section):
    theirs, ours = both
    participants = sorted(set(theirs) | set(ours))
    differ = [
        pid
        for pid in participants
        if _comparable(section, theirs.get(pid, {}).get(section))
        != _comparable(section, ours.get(pid, {}).get(section))
    ]
    assert not differ, (
        f"{section}: {len(differ)} of {len(participants)} participants differ; first "
        f"{differ[0]}:\nproduction {json.dumps(theirs.get(differ[0], {}).get(section))[:800]}"
        f"\nlinkml     {json.dumps(ours.get(differ[0], {}).get(section))[:800]}"
    )


def test_something_was_compared(both):
    theirs, ours = both
    for section in ("measurements", "diseases"):
        assert sum(len(p.get(section, [])) for p in ours.values()) == sum(
            len(p.get(section, [])) for p in theirs.values()
        )
    assert any(packet.get("measurements") for packet in ours.values())
