"""How a Phenopacket is written: its JSON, and when it was made. Both pipelines use this.

Phenopacket v2 requires two things the protobuf library does not supply on its own:

* **Zeros.** ``MessageToJson`` leaves a scalar out when it holds its default value, so a
  questionnaire score of 0 ("Not at all") was written as a ``quantity`` with a unit and no
  ``value``. A protobuf reader gets 0.0 back, but the schema requires ``Quantity.value``, and
  anything that reads the JSON itself (a JSON Schema validator, pandas, jq) saw the answer as
  missing. :func:`to_json` writes the required fields that can be zero even when they are.
* **``MetaData.created``,** when the packet was made. Nothing set it. :func:`timestamp` gives a
  run its one value: the moment the run started, unless the caller names a moment, which is
  how a tree is rebuilt byte for byte.

Outside ``emitters`` so the LinkML-native runner can use it without importing the IR.
"""

from __future__ import annotations

import json
from typing import Any

from google.protobuf.json_format import MessageToDict
from google.protobuf.timestamp_pb2 import Timestamp

#: The required scalar fields that can hold zero, by message, among the messages the pipelines
#: write. linkml-phenopackets also requires GestationalAge.weeks, RadiationTherapy.dosage and
#: .fractions, and VcfRecord.pos; add them here if those messages are ever written.
ZERO_ABLE = {"Quantity": ("value",), "ReferenceRange": ("low", "high")}


def to_json(packet: Any) -> str:
    """``packet`` as ``MessageToJson`` writes it, plus every :data:`ZERO_ABLE` field it left out."""
    tree = MessageToDict(packet)
    _write_zeros(packet, tree)
    # MessageToJson is json.dumps(MessageToDict(...), indent=2): the same text, zeros aside.
    return json.dumps(tree, indent=2)


def _write_zeros(message: Any, tree: dict) -> None:
    fields = message.DESCRIPTOR.fields_by_name
    zeros = {
        fields[name].json_name: getattr(message, name)
        for name in ZERO_ABLE.get(message.DESCRIPTOR.name, ())
        if fields[name].json_name not in tree
    }
    if zeros:  # in field order, where MessageToJson puts a value that is not zero
        order = [field.json_name for field in message.DESCRIPTOR.fields]
        merged = sorted({**tree, **zeros}.items(), key=lambda item: order.index(item[0]))
        tree.clear()
        tree.update(merged)
    for field, value in message.ListFields():  # set fields only: an unset message has no zeros
        if field.message_type is None or field.message_type.GetOptions().map_entry:
            continue
        node = tree.get(field.json_name)
        # MessageToDict writes a repeated field as a list of the same length.
        pairs = [(value, node)] if hasattr(value, "DESCRIPTOR") else zip(value, node, strict=True)
        for child, child_tree in pairs:
            if isinstance(child_tree, dict):  # a Timestamp is written as a string
                _write_zeros(child, child_tree)


def timestamp(value: str | None = None) -> str:
    """``value`` as an RFC 3339 UTC timestamp (``2026-12-15T00:00:00Z``); without one, now.

    Now is to the whole second. A ``value`` with an offset is converted to UTC; anything that
    is not an RFC 3339 timestamp raises ``ValueError``.
    """
    stamp = Timestamp()
    if value is None:
        stamp.GetCurrentTime()
        stamp.nanos = 0
    else:
        stamp.FromJsonString(value)
    return stamp.ToJsonString()
