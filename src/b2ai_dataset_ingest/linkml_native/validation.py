"""Check phenopackets against linkml-phenopackets, and say what failed without quoting a value.

linkml-phenopackets is Phenopacket v2 as a LinkML schema. A packet's JSON is validated against
its ``Phenopacket`` class with every field the schema does not define counted as an error, so
this checks structure, types, enums and required fields. It does not check ontology
semantics (whether a term is current, or a term asserted beside its own ancestor);
phenopacket-tools does those.

The validator's messages quote the value that failed, and a path that runs through a map
(``individualToFileIdentifiers``) has a data key in it, such as a participant id. So a problem
is described only by the JSON Schema keyword that failed, the path to it with every array
index as ``*`` and every segment that is not a field of the schema as ``?``, and, for a
missing required field, the field's name. That is safe to print for the real releases.
"""

from __future__ import annotations

import functools
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from b2ai_dataset_ingest.linkml_native import safety

PACKET_CLASS = "Phenopacket"


@functools.cache
def _validator() -> tuple[Any, frozenset[str]]:
    safety.install()  # LinkML's own log records and warnings can carry a value too
    from linkml.validator import Validator
    from linkml.validator.plugins import JsonschemaValidationPlugin
    from linkml_phenopackets.datamodel import MAIN_SCHEMA_PATH
    from linkml_runtime.utils.schemaview import SchemaView

    view = SchemaView(str(MAIN_SCHEMA_PATH))
    # Materialised: given a path, the validator resolves the schema's imports against the cwd.
    schema = view.materialize_derived_schema()
    validator = Validator(schema, validation_plugins=[JsonschemaValidationPlugin(closed=True)])
    return validator, frozenset(view.all_slots())


def problems(packet: dict) -> list[str]:
    """Each way ``packet`` is not a valid Phenopacket, described without a value; [] if valid."""
    validator, fields = _validator()
    try:
        results = validator.validate(packet, PACKET_CLASS).results
    except Exception as exc:  # noqa: BLE001 - its message can quote the packet
        return [f"the validator raised {type(exc).__qualname__}"]
    return [_describe(result.source, fields) for result in results]


def _describe(error: Any, fields: frozenset[str]) -> str:
    if error is None:
        return "?"
    path = "/" + "/".join(
        "*" if isinstance(part, int) else part if part in fields else "?"
        for part in error.absolute_path
    )
    kind = f"{error.validator} at {path}"
    if error.validator == "required" and isinstance(error.instance, dict):
        # The names come from the schema; only whether the packet has them comes from it.
        missing = [name for name in error.validator_value if name not in error.instance]
        kind += f": missing {', '.join(missing)}"
    return kind


@dataclass
class Tally:
    """Counts over many packets: how many were checked, how many are valid, each problem."""

    packets: int = 0
    valid: int = 0
    errors: Counter = field(default_factory=Counter)  # problem -> errors
    packets_with: Counter = field(default_factory=Counter)  # problem -> packets that have it

    def add(self, packet: dict) -> list[str]:
        found = problems(packet)
        self.packets += 1
        self.valid += not found
        self.errors.update(found)
        self.packets_with.update(set(found))
        return found

    def lines(self) -> list[str]:
        lines = [f"{self.valid} of {self.packets} packets valid"]
        for problem, count in sorted(self.errors.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"{count:8d} errors in {self.packets_with[problem]:6d} packets: {problem}")
        return lines
