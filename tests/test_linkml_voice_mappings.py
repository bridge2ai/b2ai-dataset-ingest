"""The LinkML files for Voice agree with themselves, and with the SSSOM set while both exist.

A table's meaning is spread over two hand-written files, and some of it is stated twice on
purpose so each file reads on its own: a gate's rationale restates its threshold, term and
confidence; the spec's assay codes restate the schema's LOINC mappings. These tests fail the
moment one copy moves without the other:

* every gate's rationale is exactly what its expression, the item's question and the schema's
  mapping (predicate, confidence) say, in the sentence production writes;
* only an exact or broad mapping gates (a narrower or related term cannot be asserted);
* each schema's HPO mappings are the SSSOM set's rows for that table, predicate for
  predicate, and each gate's threshold is the SSSOM row's when_value, until the SSSOM set is
  retired or generated;
* every item a schema declares is melted and has an assay, and nothing else is;
* the diagnosis enum's meanings are the spec's disease terms.

Plain YAML parsing: needs neither linkml nor oaklib.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
VOICE = REPO / "linkml" / "voice"
SSSOM = REPO / "mappings" / "b2ai-voice-questionnaires.sssom.tsv"
PREDICATES = {
    "exact_mappings": "skos:exactMatch",
    "broad_mappings": "skos:broadMatch",
    "narrow_mappings": "skos:narrowMatch",
    "related_mappings": "skos:relatedMatch",
    "close_mappings": "skos:closeMatch",
}
GATE = re.compile(
    r"^\{'id': '(HP:\d{7})', 'label': '([^']+)'\} if \(slot\('score'\) or 0\) >= (\d+) else None$"
)
CONFIDENCE = re.compile(r"^(HP:\d{7}) [^:]+: manual curation, confidence ([0-9.]+)\.")


def _questionnaires() -> list[str]:
    """The tables whose schema reads a questionnaire/ file."""
    tables = []
    for path in sorted(VOICE.glob("*.schema.yaml")):
        for cls in (yaml.safe_load(path.read_text()).get("classes") or {}).values():
            source = ((cls or {}).get("annotations") or {}).get("source_table", "")
            if source.startswith("questionnaire/"):
                tables.append(path.name.removesuffix(".schema.yaml"))
    return tables


QUESTIONNAIRES = _questionnaires()


def _load(table: str) -> tuple[dict, dict]:
    schema = yaml.safe_load((VOICE / f"{table}.schema.yaml").read_text())
    spec = yaml.safe_load((VOICE / f"{table}.transform.yaml").read_text())
    return schema, spec


def _row_class(schema: dict) -> dict:
    return next(c for c in schema["classes"].values() if (c.get("annotations") or {}))


def _derivation(spec: dict, name: str) -> dict:
    return next(d[name] for d in spec["class_derivations"] if name in d)


def _sssom_rows() -> list[dict[str, str]]:
    with open(SSSOM) as handle:
        lines = [line for line in handle if not line.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t"))


def test_all_eleven_questionnaires_are_here():
    assert len(QUESTIONNAIRES) == 11, QUESTIONNAIRES


@pytest.mark.parametrize("table", QUESTIONNAIRES)
def test_every_declared_item_is_melted_and_has_an_assay(table):
    schema, spec = _load(table)
    items = list(_row_class(schema)["attributes"])
    melted = _derivation(spec, "Answers")["slot_derivations"]["answers"]["pivot_operation"]
    scored = _derivation(spec, "ScoredAnswer")["slot_derivations"]
    assert melted["source_slots"] == items
    assert list(scored["assay"]["value_mappings"]) == items


@pytest.mark.parametrize("table", QUESTIONNAIRES)
def test_loinc_assays_are_the_schemas_loinc_mappings(table):
    schema, spec = _load(table)
    attributes = _row_class(schema)["attributes"]
    assays = _derivation(spec, "ScoredAnswer")["slot_derivations"]["assay"]["value_mappings"]
    for item, mapping in assays.items():
        code = mapping["value"]["id"]
        loinc = [c for c in attributes[item].get("exact_mappings", []) if c.startswith("LOINC:")]
        if code.startswith("LOINC:"):
            assert loinc == [code], item
        else:
            assert not loinc, f"{item} has a LOINC mapping but its assay is {code}"
            assert attributes[item]["slot_uri"] == code, item


@pytest.mark.parametrize("table", QUESTIONNAIRES)
def test_schema_mappings_are_the_sssom_rows(table):
    schema, _ = _load(table)
    ours = {
        (f"b2ai:{table}.{item}", PREDICATES[key], code)
        for item, slot in _row_class(schema)["attributes"].items()
        for key in PREDICATES
        for code in slot.get(key, [])
        if code.startswith("HP:")
    }
    theirs = {
        (row["subject_id"], row["predicate_id"], row["object_id"])
        for row in _sssom_rows()
        if row["subject_id"].startswith(f"b2ai:{table}.")
    }
    assert ours == theirs


@pytest.mark.parametrize("table", QUESTIONNAIRES)
def test_each_gate_is_stated_once_and_agrees_everywhere(table):
    schema, spec = _load(table)
    attributes = _row_class(schema)["attributes"]
    scored = _derivation(spec, "ScoredAnswer")["slot_derivations"]
    gates = (scored.get("phenotype") or {}).get("expression_mappings") or {}
    questions = (scored.get("question") or {}).get("value_mappings") or {}
    rationales = (scored.get("rationale") or {}).get("value_mappings") or {}
    assert set(questions) == set(gates) == set(rationales)
    when = {
        (row["subject_id"], row["object_id"]): row["when_value"]
        for row in _sssom_rows()
        if row.get("when_value")
    }
    gated = sorted(s.split(".", 1)[1] for s, _ in when if s.startswith(f"b2ai:{table}."))
    assert gated == sorted(gates), "the gated items are not the SSSOM set's gated rows"
    for item, expression in gates.items():
        match = GATE.match(expression)
        assert match, f"{item}: gate is not in the one form the tests can read: {expression}"
        code, label, threshold = match.groups()
        slot = attributes[item]
        predicate = next(
            PREDICATES[key] for key in ("exact_mappings", "broad_mappings")
            if code in slot.get(key, [])
        )  # StopIteration: only an exact or broad mapping may gate
        confidence = next(
            m.group(2) for note in slot.get("comments", [])
            if (m := CONFIDENCE.match(" ".join(note.split()))) and m.group(1) == code
        )
        expected = (
            f"Derived present from self-reported item b2ai:{table}.{item} ({questions[item]}) "
            f"[{predicate} {code} {label}] when answer >={threshold}, confidence {confidence}."
        )
        assert " ".join(rationales[item].split()) == expected, item
        assert when[(f"b2ai:{table}.{item}", code)] == f">={threshold}", item


def test_diagnosis_terms_are_the_enum_meanings():
    schema, spec = _load("diagnosis")
    values = schema["enums"]["VoiceCondition"]["permissible_values"]
    meanings = {
        name: {"id": pv["meaning"], "label": pv["title"]}
        for name, pv in values.items()
        if (pv or {}).get("meaning")
    }
    diseases = _derivation(spec, "Phenopacket")["slot_derivations"]["diseases"]
    term = diseases["class_derivations"][0]["Disease"]["slot_derivations"]["term"]
    assert {name: m["value"] for name, m in term["value_mappings"].items()} == meanings
