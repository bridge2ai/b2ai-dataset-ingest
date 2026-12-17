"""Run a dataset's tables through their hand-written LinkML schemas and linkml-map specs.

Everything a table means is in the LinkML files under ``linkml/<dataset>/``. A table's schema
says what the table is: its file, its columns, its answer scales, what identifies one record,
and which ontology terms its columns correspond to. Its spec says how a record becomes
phenopacket pieces. This module knows nothing about any table. It does only what linkml-map
0.6.2 does not:

* **Find the tables.** A class annotated ``source_table`` (a path under the phenotype
  directory; a glob reads several files into one class) is where a table's rows go, and the
  spec whose ``source_schema`` is that class's schema transforms them. A spec whose source
  schema declares no table is *shared*: it runs after every table's own spec, over the
  records that spec made.
* **Read the TSV.** Blank cells are absent. Only the columns the class declares are read. A
  column named in a slot's ``aliases`` is read as that slot when the slot's own column is
  absent (the real release names its session columns per instrument). A class annotated
  ``file_name_slot`` gets each row's file name, without ``.tsv``, in that slot.
* **Merge rows** that share the class's ``unique_keys`` into one record, a later non-blank
  cell replacing an earlier one (linkml-map has no group-by). If a key column is missing the
  rows are not merged, because merging would blend different visits.
* **Chain the derivations.** Each class derivation runs, in the order written, on the records
  of the class it is ``populated_from``, including records nested inside what an earlier one
  made (linkml-map runs one derivation on one object). A table's rows are records of its
  class and of every ancestor (``is_a``), so a shared spec can derive from a common parent.
* **Join** the phenopacket pieces that share an ``id``: lists are concatenated, objects merged
  field by field. Then add ``metaData`` with a ``Resource`` for exactly the CURIE prefixes the
  packet uses, from ``linkml/metadata.yaml``, and the run's ``created``.
* **Write** each packet through the official GA4GH ``phenopackets`` library, which refuses a
  field or a type Phenopacket v2 does not have, and the writer production uses
  (:mod:`b2ai_dataset_ingest.phenopacket_json`). The library does not check required fields;
  ``tests/test_linkml_voice.py`` validates what is written against linkml-phenopackets.

Nothing here logs or raises a cell value or a participant id: linkml-map is only called
through :mod:`b2ai_dataset_ingest.linkml_native.safety`, and the runner's own messages name
tables and counts.
"""

from __future__ import annotations

import csv
import functools
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from b2ai_dataset_ingest.linkml_native import safety
from b2ai_dataset_ingest.phenopacket_json import timestamp, to_json

logger = logging.getLogger(__name__)

#: The repository's ``linkml/`` directory: one subdirectory per dataset, plus metadata.yaml.
LINKML_DIR = Path(__file__).resolve().parents[3] / "linkml"

#: The class every packet piece is an instance of.
PACKET_CLASS = "Phenopacket"


@dataclass(frozen=True)
class Table:
    """One source table: where its rows are, which class they become, which spec reads it."""

    source: str  # path under the phenotype directory; may be a glob
    row_class: str
    schema: Path
    spec: Path
    file_name_slot: str | None = None


@dataclass
class RunReport:
    """Aggregate counts for one run. Names and numbers only: safe to print for real data."""

    tables_read: list[str] = field(default_factory=list)
    tables_missing: list[str] = field(default_factory=list)
    tables_unmerged: list[str] = field(default_factory=list)
    rows_read: int = 0
    rows_merged: int = 0
    pieces_without_id: int = 0
    prefixes_without_resource: set[str] = field(default_factory=set)
    packets: int = 0
    measurements: int = 0
    diseases: int = 0
    features: int = 0

    def lines(self) -> list[str]:
        out = [
            f"participants:        {self.packets}",
            f"measurements:        {self.measurements}",
            f"diseases:            {self.diseases}",
            f"features derived:    {self.features}",
            f"tables read:         {len(self.tables_read)} ({', '.join(self.tables_read)})",
            f"rows read:           {self.rows_read}",
            f"rows merged into an earlier row with the same keys (every table): {self.rows_merged}",
        ]
        if self.tables_missing:
            out.append(f"tables missing:      {', '.join(self.tables_missing)}")
        if self.tables_unmerged:
            out.append(f"no key column, rows not merged: {', '.join(self.tables_unmerged)}")
        if self.pieces_without_id:
            out.append(f"pieces without an id (dropped): {self.pieces_without_id}")
        if self.prefixes_without_resource:
            missing = ", ".join(sorted(self.prefixes_without_resource))
            out.append(f"CURIE prefixes with no Resource in metadata.yaml: {missing}")
        return out


# -- finding the tables -----------------------------------------------------------------------


def _annotation(element: Any, key: str) -> str | None:
    annotations = getattr(element, "annotations", None) or {}
    value = annotations.get(key) if hasattr(annotations, "get") else None
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _spec_source_schema(spec: Path) -> Path:
    """The file a spec's ``source_schema: {name: ..., source_file: ...}`` points at."""
    reference = yaml.safe_load(spec.read_text()).get("source_schema")
    source_file = reference.get("source_file") if isinstance(reference, dict) else None
    if not source_file:
        raise ValueError(f"{spec.name}: source_schema needs a source_file, relative to the spec")
    return (spec.parent / source_file).resolve()


def discover(dataset_dir: Path) -> tuple[list[Table], list[Path]]:
    """The dataset's tables, in source-path order, and its shared specs."""
    from linkml_runtime.utils.schemaview import SchemaView

    tables: list[Table] = []
    shared: list[Path] = []
    for spec in sorted(Path(dataset_dir).glob("*.transform.yaml")):
        schema = _spec_source_schema(spec)
        view = SchemaView(str(schema))
        own = [
            cls
            for cls in view.all_classes(imports=False).values()
            if _annotation(cls, "source_table")
        ]
        if not own:
            shared.append(spec)
            continue
        for cls in own:
            tables.append(
                Table(
                    source=_annotation(cls, "source_table") or "",
                    row_class=cls.name,
                    schema=schema,
                    spec=spec,
                    file_name_slot=_annotation(cls, "file_name_slot"),
                )
            )
    # The order a packet's lists come out in follows the order tables are read: diseases in
    # diagnosis file order, measurements and features in questionnaire file order.
    tables.sort(key=lambda table: table.source)
    return tables, shared


# -- reading ----------------------------------------------------------------------------------


def _read_tsv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def read_table(table: Table, phenotype_dir: Path, report: RunReport) -> list[dict[str, str]]:
    """The table's records: declared columns only, aliases resolved, merged on unique_keys."""
    from linkml_runtime.utils.schemaview import SchemaView

    view = SchemaView(str(table.schema))
    slots = view.class_induced_slots(table.row_class)
    keys = [
        list(key.unique_key_slots)
        for key in (view.get_class(table.row_class).unique_keys or {}).values()
    ]
    key_slots = keys[0] if keys else []
    records: list[dict[str, str]] = []
    paths = sorted(Path(phenotype_dir).glob(table.source))
    if not paths:
        report.tables_missing.append(table.source)
        return records
    for path in paths:
        header, rows = _read_tsv(path)
        columns: dict[str, str] = {}  # source column -> slot
        for slot in slots:
            if slot.name in header:
                columns[slot.name] = slot.name
                continue
            for alias in slot.aliases or []:
                if alias in header:
                    columns[alias] = slot.name
                    break
        file_rows = []
        for row in rows:
            record = {
                slot: value.strip()
                for column, slot in columns.items()
                if (value := row.get(column)) is not None and value.strip()
            }
            if table.file_name_slot:
                record[table.file_name_slot] = path.stem
            file_rows.append(record)
        report.rows_read += len(file_rows)
        name = str(path.relative_to(phenotype_dir).with_suffix(""))
        report.tables_read.append(name)
        present = set(columns.values()) | ({table.file_name_slot} - {None})
        if key_slots and not set(key_slots) <= present:
            # No way to tell which rows are the same visit: keep every row as its own record.
            logger.error("%s: a unique_keys column is missing; rows are not merged", name)
            report.tables_unmerged.append(name)
            records.extend(file_rows)
        else:
            records.extend(_merge(file_rows, key_slots, report))
    return records


def _merge(rows: Iterable[dict[str, str]], key_slots: list[str], report: RunReport) -> list[dict]:
    """Rows sharing the key become one record; a later non-blank cell replaces an earlier one."""
    if not key_slots:
        return list(rows)
    merged: dict[tuple, dict[str, str]] = {}
    for row in rows:
        key = tuple(row.get(slot) for slot in key_slots)
        if key in merged:
            report.rows_merged += 1
            merged[key].update(row)
        else:
            merged[key] = dict(row)
    return list(merged.values())


# -- transforming -----------------------------------------------------------------------------


@functools.cache
def _phenopacket_schema() -> Any:
    from linkml_phenopackets.datamodel import MAIN_SCHEMA_PATH
    from linkml_runtime.utils.schemaview import SchemaView

    return SchemaView(str(MAIN_SCHEMA_PATH)).materialize_derived_schema()


@dataclass
class _Spec:
    name: str
    transformer: Any
    derivations: list[Any]
    target: Any
    local_classes: frozenset[str]


@functools.cache
def _load_spec(spec: Path) -> _Spec:
    safety.install()
    from linkml_map.transformer.object_transformer import ObjectTransformer
    from linkml_runtime.utils.schemaview import SchemaView

    schema = _spec_source_schema(spec)
    source = SchemaView(str(schema))
    target = SchemaView(str(schema))
    # The spec writes both into its own schema's working classes and into Phenopacket v2.
    target.merge_schema(_phenopacket_schema())
    transformer = ObjectTransformer(unrestricted_eval=False)
    transformer.source_schemaview = source
    transformer.target_schemaview = target
    def load() -> list[Any]:
        transformer.create_transformer_specification(yaml.safe_load(spec.read_text()))
        # Normalising the spec compiles its expressions: inside the boundary too.
        return list(transformer.derived_specification.class_derivations)

    derivations = safety.boundary(load, spec.name, None)
    return _Spec(spec.name, transformer, derivations, target, frozenset(source.all_classes()))


def _apply(spec: _Spec, pool: dict[str, list[dict]]) -> None:
    """Run every class derivation of ``spec``, in order, over the records in ``pool``."""
    for derivation in spec.derivations:
        records = pool.get(derivation.populated_from) or []
        produced = []
        for record in records:
            mapped = safety.boundary(
                functools.partial(
                    spec.transformer.map_object,
                    record,
                    source_type=derivation.populated_from,
                    class_derivation=derivation,
                ),
                spec.name,
                derivation.name,
            )
            if mapped is not None:  # filter_rows or required_slots dropped it
                produced.append(mapped)
        pool.setdefault(derivation.name, []).extend(produced)
        # Records nested in what this derivation made (the melted answers) feed later ones.
        for slot in spec.target.class_induced_slots(derivation.name):
            if slot.range not in spec.local_classes:
                continue
            for obj in produced:
                value = obj.get(slot.name)
                nested = value if isinstance(value, list) else [value] if value else []
                pool.setdefault(slot.range, []).extend(nested)


def run(dataset_dir: Path, phenotype_dir: Path, report: RunReport | None = None) -> list[dict]:
    """Every table of the dataset through its spec(s); one joined packet dict per id."""
    from linkml_runtime.utils.schemaview import SchemaView

    report = report if report is not None else RunReport()
    tables, shared = discover(dataset_dir)
    pieces: list[dict] = []
    for table in tables:
        records = read_table(table, Path(phenotype_dir), report)
        if not records:
            continue
        # A record is an instance of its class's ancestors too, so a shared spec can derive
        # from a common parent (QuestionnaireResponse) of every table that has one.
        ancestors = SchemaView(str(table.schema)).class_ancestors(table.row_class)
        pool: dict[str, list[dict]] = {name: records for name in ancestors}
        for spec in (table.spec, *shared):
            _apply(_load_spec(spec), pool)
        pieces.extend(pool.get(PACKET_CLASS, []))
    return join(pieces, report)


# -- joining ----------------------------------------------------------------------------------


def _list_fields() -> set[str]:
    from linkml_runtime.utils.schemaview import SchemaView

    view = SchemaView(_phenopacket_schema())
    return {slot.name for slot in view.class_induced_slots(PACKET_CLASS) if slot.multivalued}


def _empty(value: Any) -> bool:
    return value is None or value == [] or value == {}


def _merge_object(into: dict, other: dict) -> None:
    for key, value in other.items():
        if _empty(value):
            continue
        if isinstance(value, dict) and isinstance(into.get(key), dict):
            _merge_object(into[key], value)
        else:
            into[key] = value


def join(pieces: Iterable[dict], report: RunReport | None = None) -> list[dict]:
    """Pieces with the same ``id`` become one packet: lists concatenate, objects merge."""
    list_fields = _list_fields()
    packets: dict[str, dict] = {}
    for piece in pieces:
        packet_id = piece.get("id")
        if not packet_id:
            if report is not None:
                report.pieces_without_id += 1
            continue
        packet = packets.setdefault(packet_id, {"id": packet_id})
        for name, value in piece.items():
            if name == "id" or _empty(value):
                continue
            if name in list_fields:
                packet.setdefault(name, []).extend(value if isinstance(value, list) else [value])
            elif isinstance(value, dict) and isinstance(packet.get(name), dict):
                _merge_object(packet[name], value)
            else:
                packet[name] = value
    return list(packets.values())


# -- writing ----------------------------------------------------------------------------------


def load_metadata(path: Path | None = None, created: str | None = None) -> dict[str, Any]:
    """The MetaData every packet of a run gets: ``linkml/metadata.yaml`` plus ``created``.

    ``created`` is now unless given as an RFC 3339 timestamp (``2026-12-15T00:00:00Z``), which
    rebuilds a run byte for byte. Load it once per run, so every packet has the same moment.
    """
    template = yaml.safe_load(Path(path or LINKML_DIR / "metadata.yaml").read_text())
    return {**template, "created": timestamp(created)}


def _prefixes(message: Any, found: set[str]) -> None:
    """Every CURIE prefix in a built message: OntologyClass ids and ExternalReference ids."""
    from phenopackets import ExternalReference, OntologyClass

    if isinstance(message, OntologyClass):
        if message.id:
            found.add(message.id.split(":", 1)[0].upper())
        return
    if isinstance(message, ExternalReference):
        if ":" in message.id:
            found.add(message.id.split(":", 1)[0].upper())
        return
    for descriptor, value in message.ListFields():
        if descriptor.message_type is None or descriptor.message_type.GetOptions().map_entry:
            continue
        if hasattr(value, "DESCRIPTOR"):
            _prefixes(value, found)
        else:
            for item in value:
                _prefixes(item, found)


def to_message(packet: dict, metadata: dict[str, Any], report: RunReport | None = None) -> Any:
    """A joined packet as a ``phenopackets.Phenopacket``, with its metaData filled in."""
    from google.protobuf import json_format
    from phenopackets import MetaData, Phenopacket

    message = json_format.ParseDict(packet, Phenopacket())
    used: set[str] = set()
    _prefixes(message, used)
    registry = {r["namespacePrefix"].upper(): r for r in metadata.get("resources", [])}
    resources = []
    for prefix in sorted(used):
        if prefix in registry:
            resources.append(registry[prefix])
        elif report is not None:
            report.prefixes_without_resource.add(prefix)
    meta = {k: v for k, v in metadata.items() if k != "resources"}
    message.meta_data.CopyFrom(json_format.ParseDict({**meta, "resources": resources}, MetaData()))
    if report is not None:
        report.packets += 1
        report.measurements += len(message.measurements)
        report.diseases += len(message.diseases)
        report.features += len(message.phenotypic_features)
    return message


def write(
    packets: Iterable[dict],
    out_dir: Path,
    metadata: dict[str, Any] | None = None,
    report: RunReport | None = None,
) -> int:
    """Write ``out_dir/<id>.json`` for each packet; the directory is owner-only (0700)."""
    metadata = metadata if metadata is not None else load_metadata()
    out_dir = Path(out_dir)
    # Packets from a source release carry its restrictions; see emitters/phenopacket.py.
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    out_dir.chmod(0o700)
    count = 0
    for packet in packets:
        message = to_message(packet, metadata, report)
        (out_dir / f"{message.id}.json").write_text(to_json(message))
        count += 1
    return count
