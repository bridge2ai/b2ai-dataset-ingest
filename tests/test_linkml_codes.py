"""Every ontology code in the LinkML files is real, current, and labelled as its release labels it.

``validate-mappings`` gives the SSSOM sets that guarantee. The LinkML files under ``linkml/``
now carry codes too: the specs write them into packets, with labels, and the schemas map
columns to them. So the same checks run over them:

* every code's prefix has a Resource in ``linkml/metadata.yaml``, or no packet could declare it;
* no code carries two different labels anywhere under ``linkml/``;
* HP and MONDO codes exist in, are not obsolete in, and carry the primary label of the release
  the SSSOM sets pin (an exact synonym is tolerated, as validate-mappings tolerates it). This
  reads the cached obographs JSON and skips when it is not cached; CI's validate-mappings job
  caches it, so it is enforced there.

Plain YAML parsing: needs neither linkml nor oaklib.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

from b2ai_dataset_ingest.ontology import releases

REPO = Path(__file__).resolve().parents[1]
LINKML = REPO / "linkml"
#: A term written inside a linkml-map expression: {'id': 'HP:0012154', 'label': 'Anhedonia'}.
EXPRESSION_TERM = re.compile(r"'id':\s*'([A-Za-z][A-Za-z0-9]*:[^']+)',\s*'label':\s*'([^']*)'")
MAPPING_SLOTS = ("exact_mappings", "broad_mappings", "narrow_mappings", "related_mappings",
                 "close_mappings")
#: Which SSSOM set pins the release a prefix is checked against.
PINNED_BY = {
    "HP": "b2ai-voice-questionnaires.sssom.tsv",
    "MONDO": "b2ai-voice-conditions.sssom.tsv",
}


def _walk(node, found: list[tuple[str, str | None]]) -> None:
    if isinstance(node, dict):
        if isinstance(node.get("id"), str) and isinstance(node.get("label"), str):
            found.append((node["id"], node["label"]))
        for value in node.values():
            _walk(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk(value, found)
    elif isinstance(node, str):
        found.extend(EXPRESSION_TERM.findall(node))


def spec_terms() -> list[tuple[str, str, str | None]]:
    """(file, code, label) for every term a spec writes."""
    terms = []
    for path in sorted(LINKML.rglob("*.transform.yaml")):
        found: list[tuple[str, str | None]] = []
        _walk(yaml.safe_load(path.read_text()), found)
        terms.extend((path.name, code, label) for code, label in found if ":" in code)
    return terms


def schema_codes() -> list[tuple[str, str, str | None]]:
    """(file, code, label or None) for every mapping and enum meaning in a schema."""
    codes = []
    for path in sorted(LINKML.rglob("*.schema.yaml")):
        schema = yaml.safe_load(path.read_text())
        for cls in (schema.get("classes") or {}).values():
            for slot in ((cls or {}).get("attributes") or {}).values():
                for key in MAPPING_SLOTS:
                    codes.extend((path.name, code, None) for code in (slot or {}).get(key, []))
        for enum in (schema.get("enums") or {}).values():
            for value in ((enum or {}).get("permissible_values") or {}).values():
                if (value or {}).get("meaning"):
                    codes.append((path.name, value["meaning"], value.get("title")))
    return codes


def _prefix(code: str) -> str:
    return code.split(":", 1)[0]


def test_something_was_found():
    assert len(spec_terms()) > 100
    assert len(schema_codes()) > 50


def test_every_prefix_has_a_resource():
    metadata = yaml.safe_load((LINKML / "metadata.yaml").read_text())
    declared = {r["namespacePrefix"].upper() for r in metadata["resources"]}
    undeclared = sorted(
        {f"{name}: {code}" for name, code, _ in spec_terms() + schema_codes()
         if _prefix(code).upper() not in declared}
    )
    assert not undeclared, undeclared


def test_one_label_per_code():
    labels: dict[str, set[str]] = defaultdict(set)
    for _, code, label in spec_terms() + schema_codes():
        if label:
            labels[code].add(label)
    clashes = {code: sorted(found) for code, found in labels.items() if len(found) > 1}
    assert not clashes, clashes


def _pinned(prefix: str) -> releases.PinnedRelease | None:
    sssom = REPO / "mappings" / PINNED_BY[prefix]
    declared = next(
        (line for line in sssom.read_text().splitlines()
         if line.startswith("# object_source_version:")),
        "",
    )
    date = releases.release_date(declared)
    path = releases.cache_dir(REPO) / f"{prefix.lower()}-{date}.json"
    return releases.PinnedRelease(path) if date and path.exists() else None


def _problems(prefix: str, release, terms) -> tuple[int, list[str]]:
    obsolete = set(release.obsoletes())
    problems = []
    checked = 0
    for name, code, label in terms:
        if _prefix(code) != prefix:
            continue
        checked += 1
        primary = release.label(code)
        if primary is None:
            problems.append(f"{name}: {code} does not exist in {prefix} {release.version}")
        elif code in obsolete or primary.lower().startswith("obsolete"):
            problems.append(f"{name}: {code} is obsolete in {prefix} {release.version}")
        elif label and label.lower() != primary.lower():
            synonyms = {
                s.lower() for s in release.entity_metadata_map(code)["oio:hasExactSynonym"]
            }
            if label.lower() not in synonyms:
                problems.append(
                    f"{name}: {code} is labelled {label!r}, the release says {primary!r}"
                )
    return checked, problems


@pytest.mark.parametrize("prefix", sorted(PINNED_BY))
def test_codes_are_real_current_and_labelled(prefix):
    release = _pinned(prefix)
    if release is None:
        pytest.skip(f"the pinned {prefix} release is not cached (b2ai-ingest validate-mappings)")
    checked, problems = _problems(prefix, release, spec_terms() + schema_codes())
    assert checked, f"no {prefix} code found under linkml/"
    assert not problems, "\n".join(problems)


def test_the_check_catches_made_up_and_mislabelled_codes():
    release = _pinned("HP")
    if release is None:
        pytest.skip("the pinned HP release is not cached (b2ai-ingest validate-mappings)")
    _, problems = _problems("HP", release, [
        ("made-up", "HP:9999999", "Nonexistent phenotype"),
        ("mislabelled", "HP:0012154", "Fatigue"),
        ("fine", "HP:0012154", "Anhedonia"),
    ])
    assert [p.split(":", 1)[0] for p in problems] == ["made-up", "mislabelled"]
