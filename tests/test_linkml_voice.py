"""The LinkML-native Voice transform (linkml/voice) against the production reader.

Production is the oracle: both pipelines read the same tables and the packets must come out
the same. Compared per participant and in order, on the public synthetic release (when
fetched: scripts/fetch_synthetic_data.sh) and on the hand-made multi-session fixture, which
has what the synthetic release lacks (a second session, a VHI-10 total, filled sex columns).

Needs the ``linkml`` extra; skipped without it.
"""

from __future__ import annotations

import json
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

#: The questionnaire tables linkml/voice covers so far; production is restricted to the same.
QUESTIONNAIRES = {"phq9", "gad7_anxiety"}
#: The packet sections compared so far.
SECTIONS = ("measurements", "phenotypicFeatures")
#: Compared as sets, not lists. Production orders one questionnaire's features by the rows of
#: the SSSOM file that gates them; the specs order them as the items are asked, like the
#: measurements. The order of phenotypicFeatures carries no meaning in a phenopacket.
UNORDERED = {"phenotypicFeatures"}


def _comparable(section: str, items: list) -> list:
    if section in UNORDERED:
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    return items

TREES = [
    pytest.param(
        SYNTHETIC,
        id="synthetic",
        marks=pytest.mark.skipif(
            not SYNTHETIC.is_dir(),
            reason="synthetic data not fetched (run scripts/fetch_synthetic_data.sh)",
        ),
    ),
    pytest.param(MULTISESSION, id="multisession"),
]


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


@pytest.fixture(scope="module", params=TREES)
def both(request) -> tuple[dict[str, dict], dict[str, dict]]:
    return production(request.param), linkml(request.param)


@pytest.mark.parametrize("section", SECTIONS)
def test_section_matches_production(both, section):
    theirs, ours = both
    participants = sorted(set(theirs) | set(ours))
    differ = [
        pid
        for pid in participants
        if _comparable(section, theirs.get(pid, {}).get(section, []))
        != _comparable(section, ours.get(pid, {}).get(section, []))
    ]
    assert not differ, (
        f"{section}: {len(differ)} of {len(participants)} participants differ; first "
        f"{differ[0]}:\nproduction {json.dumps(theirs.get(differ[0], {}).get(section))[:800]}"
        f"\nlinkml     {json.dumps(ours.get(differ[0], {}).get(section))[:800]}"
    )


def test_something_was_compared(both):
    theirs, ours = both
    assert any(packet.get("measurements") for packet in ours.values())
    assert sum(len(p.get("measurements", [])) for p in ours.values()) == sum(
        len(p.get("measurements", [])) for p in theirs.values()
    )
