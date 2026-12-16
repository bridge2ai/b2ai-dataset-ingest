"""The LinkML-native Voice transform (linkml/voice) against the production reader.

Production is the oracle: both pipelines read the same tables and the packets must come out
the same. Compared per participant, on:

* the public synthetic release, when fetched (scripts/fetch_synthetic_data.sh);
* the hand-made multi-session fixture (tests/data/multisession), which has what the
  synthetic release lacks: a second session, a VHI-10 total, both sex columns filled;
* that fixture with the session columns renamed as the real release names them
  (phq_9_session_id, vhi_session_id) and none in the diagnosis file, as in the real release;
* that fixture with no session columns at all, where neither pipeline may merge rows;
* that fixture plus a participant whose only row is a questionnaire with every answer blank,
  who still gets a packet: a row means the questionnaire was administered.

Every packet either pipeline makes, and every file it writes, must also be a valid Phenopacket
by linkml-phenopackets: the protobuf library does not check required fields.

Needs the ``linkml`` extra; skipped without it.
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest
import yaml

pytest.importorskip("linkml_map")

from b2ai_dataset_ingest.emitters import PhenopacketEmitter  # noqa: E402
from b2ai_dataset_ingest.linkml_native import runner  # noqa: E402
from b2ai_dataset_ingest.linkml_native.validation import Tally  # noqa: E402
from b2ai_dataset_ingest.phenopacket_json import ZERO_ABLE, to_json  # noqa: E402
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
#: metaData.created for both pipelines: each would otherwise stamp the moment it ran.
CREATED = "2026-12-15T00:00:00Z"
#: Every section of a Voice packet, compared one by one so a failure names the section.
SECTIONS = ("subject", "diseases", "measurements", "phenotypicFeatures", "metaData")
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


def _blank_row(source: Path, dest: Path) -> Path:
    """The fixture plus a participant whose only row is a PHQ-9 row with every answer blank:
    a row means administered, so production gives them a packet."""
    shutil.copytree(source, dest)
    phq9 = dest / "questionnaire" / "phq9.tsv"
    with open(phq9, newline="") as handle:
        header = next(csv.reader(handle, delimiter="\t"))
    fill = {"participant_id": "ms-0002", "session_id": "ses-baseline"}
    with open(phq9, "a", newline="") as handle:
        csv.writer(handle, delimiter="\t", lineterminator="\n").writerow(
            [fill.get(column, "") for column in header]
        )
    return dest


def production(phenotype_dir: Path) -> dict[str, dict]:
    """Each packet as production writes it."""
    source = VoiceSource(root=phenotype_dir, config_dir=CONFIG, questionnaires=QUESTIONNAIRES)
    emitter = PhenopacketEmitter(created=CREATED)
    return {
        participant.individual.id: json.loads(to_json(emitter.emit(participant)))
        for participant in source.read()
    }


def linkml(phenotype_dir: Path) -> dict[str, dict]:
    """Each packet as the runner writes it."""
    metadata = runner.load_metadata(created=CREATED)
    return {
        packet["id"]: json.loads(to_json(runner.to_message(packet, metadata)))
        for packet in runner.run(VOICE, phenotype_dir)
    }


def _comparable(section: str, value):
    if section in UNORDERED and isinstance(value, list):
        return sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
    return value


@pytest.fixture(
    scope="module",
    params=["synthetic", "multisession", "real-headers", "no-session", "blank-row"],
)
def both(request, tmp_path_factory) -> tuple[dict[str, dict], dict[str, dict]]:
    if request.param == "synthetic":
        if not SYNTHETIC.is_dir():
            pytest.skip("synthetic data not fetched (run scripts/fetch_synthetic_data.sh)")
        tree = SYNTHETIC
    elif request.param == "multisession":
        tree = MULTISESSION
    elif request.param == "blank-row":
        tree = _blank_row(MULTISESSION, tmp_path_factory.mktemp(request.param) / "tree")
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


def test_whole_packets_match_production(both):
    theirs, ours = both

    def comparable(packet: dict) -> dict:
        return {name: _comparable(name, value) for name, value in packet.items()}

    differ = [pid for pid in theirs if comparable(theirs[pid]) != comparable(ours.get(pid, {}))]
    assert not differ, f"{len(differ)} of {len(theirs)} packets differ; first {differ[0]}"


def test_something_was_compared(both):
    theirs, ours = both
    for section in ("measurements", "diseases"):
        assert sum(len(p.get(section, [])) for p in ours.values()) == sum(
            len(p.get(section, [])) for p in theirs.values()
        )
    assert any(packet.get("measurements") for packet in ours.values())


@pytest.mark.parametrize("pipeline", ["production", "linkml"])
def test_every_packet_is_a_valid_phenopacket(both, pipeline):
    packets = both[0] if pipeline == "production" else both[1]
    tally = Tally()
    for packet in packets.values():
        tally.add(packet)
    assert tally.valid == tally.packets > 0, "\n".join(tally.lines())


@pytest.mark.parametrize("age", ["nan", "NaN", "inf", "-inf", "1e400", "sixty", "63.9"])
def test_an_age_that_is_not_a_finite_number_is_dropped(tmp_path, age):
    """An age never fails the run: one that is not a finite number is left out, as production
    leaves it out (production raises OverflowError on an infinite one, so there it is not
    compared)."""
    tree = _rewrite(MULTISESSION, tmp_path / "tree", {})
    demographics = tree / "demographics" / "demographics.tsv"
    demographics.write_text(demographics.read_text().replace("\t63\t", f"\t{age}\t"))
    ours = linkml(tree)["ms-0001"]["subject"]
    expected = {"age": {"iso8601duration": "P63Y"}} if age == "63.9" else None
    assert ours.get("timeAtLastEncounter") == expected
    if age not in ("inf", "-inf", "1e400"):
        assert ours == production(tree)["ms-0001"]["subject"]


@pytest.fixture(scope="module")
def written(tmp_path_factory) -> tuple[Path, Path, int, runner.RunReport]:
    """Both pipelines' files for the synthetic release, or the fixture when it is not fetched."""
    tree = SYNTHETIC if SYNTHETIC.is_dir() else MULTISESSION
    dest = tmp_path_factory.mktemp("written")
    source = VoiceSource(root=tree, config_dir=CONFIG, questionnaires=QUESTIONNAIRES)
    PhenopacketEmitter(created=CREATED).write_all(source.read(), dest / "production")
    report = runner.RunReport()
    metadata = runner.load_metadata(created=CREATED)
    count = runner.write(runner.run(VOICE, tree, report), dest / "linkml", metadata, report)
    return dest / "production", dest / "linkml", count, report


def test_written_files_match_production(written):
    """The files themselves: same names, same packets, in an owner-only directory."""
    production_dir, linkml_dir, count, report = written
    theirs = sorted(production_dir.glob("*.json"))
    ours = sorted(linkml_dir.glob("*.json"))
    assert [p.name for p in ours] == [p.name for p in theirs]
    assert count == report.packets == len(ours)
    assert linkml_dir.stat().st_mode & 0o777 == 0o700
    for mine, production_file in zip(ours, theirs, strict=True):
        a, b = json.loads(mine.read_text()), json.loads(production_file.read_text())
        assert {k: _comparable(k, v) for k, v in a.items()} == {
            k: _comparable(k, v) for k, v in b.items()
        }, mine.name
    assert not report.prefixes_without_resource


@pytest.mark.parametrize("pipeline", ["production", "linkml"])
def test_every_written_file_is_a_valid_phenopacket(written, pipeline):
    """Including a score of 0, which the protobuf writer used to leave without a value."""
    directory = written[0] if pipeline == "production" else written[1]
    tally, zeros = Tally(), 0
    for path in sorted(directory.glob("*.json")):
        packet = json.loads(path.read_text())
        tally.add(packet)
        zeros += sum(
            m.get("value", {}).get("quantity", {}).get("value") == 0
            for m in packet.get("measurements", [])
        )
    assert tally.valid == tally.packets > 0, "\n".join(tally.lines())
    assert zeros, "no score of 0 was written, so the case was not exercised"


def test_every_required_number_is_written_when_zero():
    """phenopacket_json writes out the required numbers MessageToJson drops at zero. Those of
    the messages a Bridge2AI packet holds are all there; the rest are listed, so a new one in a
    later linkml-phenopackets release fails here."""
    from linkml_phenopackets.datamodel import MAIN_SCHEMA_PATH
    from linkml_runtime.utils.schemaview import SchemaView

    view = SchemaView(str(MAIN_SCHEMA_PATH))
    required = {
        (cls, slot.name)
        for cls in view.all_classes()
        for slot in view.class_induced_slots(cls)
        if slot.required and slot.range in {"double", "float", "integer", "boolean"}
    }
    zero_able = {(message, name) for message, names in ZERO_ABLE.items() for name in names}
    assert zero_able <= required
    assert required - zero_able == {
        ("GestationalAge", "weeks"),
        ("RadiationTherapy", "dosage"),
        ("RadiationTherapy", "fractions"),
        ("VcfRecord", "pos"),
    }


def test_metadata_is_productions():
    """linkml/metadata.yaml says what the production emitter's registry says."""
    from b2ai_dataset_ingest.emitters import phenopacket
    from b2ai_dataset_ingest.ontology.resources import KNOWN_RESOURCES

    metadata = runner.load_metadata()
    assert metadata["createdBy"] == phenopacket.CREATED_BY
    assert metadata["phenopacketSchemaVersion"] == phenopacket.SCHEMA_VERSION
    camel = {"namespace_prefix": "namespacePrefix", "iri_prefix": "iriPrefix"}
    production_resources = {
        prefix: {camel.get(k, k): v for k, v in fields.items()}
        for prefix, fields in KNOWN_RESOURCES.items()
    }
    ours = {r["namespacePrefix"].upper(): r for r in metadata["resources"]}
    assert ours == production_resources


def test_metadata_is_a_linkml_phenopackets_metadata():
    from linkml.validator import validate
    from linkml_phenopackets.datamodel import MAIN_SCHEMA_PATH
    from linkml_runtime.utils.schemaview import SchemaView

    # Materialised: a schema path given as a string resolves its imports against the cwd.
    schema = SchemaView(str(MAIN_SCHEMA_PATH)).materialize_derived_schema()
    metadata = runner.load_metadata()
    report = validate(metadata, schema, "MetaData")
    assert not report.results, [r.message for r in report.results]
    # `created`, which Phenopacket v2 requires, is the run's, not the template's.
    assert "created" not in yaml.safe_load((REPO / "linkml" / "metadata.yaml").read_text())
    assert runner.load_metadata(created="2026-12-15T01:00:00+01:00")["created"] == CREATED
    # ...and the check has teeth: without `created`, or with a field MetaData does not know
    # on a Resource, it fails.
    assert validate({**metadata, "created": None}, schema, "MetaData").results
    metadata["resources"][0]["homepage"] = "https://example.org"
    assert validate(metadata, schema, "MetaData").results
