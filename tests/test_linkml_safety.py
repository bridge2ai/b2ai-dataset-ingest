"""Canary tests for the PHI guard around linkml-map (linkml_native/safety.py).

A copy of the multi-session fixture gets canary tokens where a real release has values that
must never leave the packets: the participant id, an answer off the scale, an opaque session
id, an age that is not a number, an unknown sex, a total that is not a number. The whole
pipeline then runs with every logger at DEBUG, and no canary may appear in a log record, a
warning, or anything written to stdout or stderr. With the guard switched off the same run
must leak, so the test has teeth. A failing expression must surface as a SafeTransformError
that names the spec, the derivation and the slot, never the value, and keeps no reference to
the original exception.

Needs the ``linkml`` extra; skipped without it.
"""

from __future__ import annotations

import csv
import logging
import shutil
import traceback
import warnings
from pathlib import Path

import pytest

pytest.importorskip("linkml_map")

from b2ai_dataset_ingest.linkml_native import runner, safety  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
MULTISESSION = REPO / "tests" / "data" / "multisession"
CANARY = "CNRY"
#: file -> {column: canary value}; the participant id is replaced in every file.
CANARIES = {
    "demographics/demographics.tsv": {"age": "CNRYAGE", "sex_at_birth": "CNRYSEX"},
    "questionnaire/phq9.tsv": {"no_interest": "CNRYANSWER", "session_id": "CNRYSESSION"},
    "questionnaire/vhi10.tsv": {"vhi_10_calc_score": "CNRYTOTAL"},
}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "phenotype"
    shutil.copytree(MULTISESSION, root)
    for path in root.rglob("*.tsv"):
        with open(path, newline="") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        replace = CANARIES.get(str(path.relative_to(root)), {})
        for index, row in enumerate(rows):
            row["participant_id"] = "CNRYPARTICIPANT"
            if index == 0:
                row.update(replace)
        with open(path, "w", newline="") as handle:
            writer = csv.DictWriter(handle, list(rows[0]), delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return root


def _run_everything_at_debug(tree: Path, dest: Path, caplog, capfd) -> str:
    """Run and write with every logger at DEBUG; return everything said outside the packets."""
    safety.install()
    loggers = [logging.getLogger(n) for n in (*safety.GUARDED_PACKAGES, "b2ai_dataset_ingest")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            report = runner.RunReport()
            packets = runner.run(runner.LINKML_DIR / "voice", tree, report)
            runner.write(packets, dest, report=report)
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)
    out, err = capfd.readouterr()
    said = [record.getMessage() for record in caplog.records]
    said += [str(w.message) for w in caught]
    said += [out, err, "\n".join(report.lines())]
    return "\n".join(said)


def test_no_canary_leaves_the_packets(tree, tmp_path, caplog, capfd, monkeypatch):
    monkeypatch.delenv(safety.UNSAFE_ENV, raising=False)
    said = _run_everything_at_debug(tree, tmp_path / "packets", caplog, capfd)
    assert caplog.records, "nothing was logged at DEBUG: the test is not looking"
    assert CANARY not in said
    # The packets themselves are the one place the participant id belongs.
    assert (tmp_path / "packets" / "CNRYPARTICIPANT.json").exists()


def test_without_the_guard_the_same_run_leaks(tree, tmp_path, caplog, capfd, monkeypatch):
    monkeypatch.setenv(safety.UNSAFE_ENV, "1")
    said = _run_everything_at_debug(tree, tmp_path / "packets", caplog, capfd)
    assert CANARY in said


SCHEMA = """\
id: https://example.org/canary
name: canary
prefixes: {linkml: https://w3id.org/linkml/}
default_range: string
imports: [linkml:types]
classes:
  Row:
    attributes:
      value: {}
  Out:
    attributes:
      number: {range: integer}
"""
SPEC = """\
id: https://example.org/canary/transform
source_schema: {name: canary, source_file: canary.schema.yaml}
target_schema: {name: canary}
class_derivations:
  - Out:
      populated_from: Row
      slot_derivations:
        number:
          expr: "int(value)"
"""


#: Built, not written out, so a traceback quoting this file's source lines cannot contain it.
BOOM = CANARY + "BOOM"


def _failing_spec(tmp_path: Path) -> tuple[Path, dict]:
    (tmp_path / "canary.schema.yaml").write_text(SCHEMA)
    spec = tmp_path / "canary.transform.yaml"
    spec.write_text(SPEC)
    return spec, {"Row": [{"value": BOOM}]}


def test_a_failing_expression_names_the_slot_not_the_value(tmp_path, monkeypatch):
    monkeypatch.delenv(safety.UNSAFE_ENV, raising=False)
    path, pool = _failing_spec(tmp_path)
    spec = runner._load_spec(path)
    with pytest.raises(safety.SafeTransformError) as caught:
        runner._apply(spec, pool)
    error = caught.value
    assert (error.derivation, error.slot) == ("Out", "number")
    assert error.__context__ is None and error.__cause__ is None
    text = "".join(traceback.format_exception(error)) + repr(error)
    assert BOOM not in text


def test_without_the_guard_the_error_carries_the_value(tmp_path, monkeypatch):
    monkeypatch.setenv(safety.UNSAFE_ENV, "1")
    path, pool = _failing_spec(tmp_path)
    spec = runner._load_spec(path)
    with pytest.raises(Exception) as caught:  # noqa: B017 - whatever linkml-map raises
        runner._apply(spec, pool)
    assert BOOM in "".join(traceback.format_exception(caught.value))
