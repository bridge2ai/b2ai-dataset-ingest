# The ingest in plain LinkML

Hand-written [LinkML](https://linkml.io) schemas and
[linkml-map](https://linkml.io/linkml-map/) specs that turn the Bridge2AI-Voice phenotype
tables into GA4GH Phenopackets, next to the production pipeline (`config/`, the readers, the
IR) until they replace it. See [docs/plans/0003](../docs/plans/0003-linkml-native-voice.md).

They write the same packets as production for every table it ingests: demographics, the
diagnosis files and eleven questionnaires (`tests/test_linkml_voice.py`).

## What is here

| File | Holds |
| --- | --- |
| `metadata.yaml` | The `MetaData` every packet starts from: a Phenopacket v2 (linkml-phenopackets) instance listing every Resource a packet may cite. A packet keeps only the ones it uses, and gets the run's `created`. |
| `voice/<table>.schema.yaml` | One source table: its file (`source_table`), its columns, its answer scales, what identifies one record (`unique_keys`), the ontology terms its columns correspond to (`exact_mappings`, `broad_mappings`, ...), with the curation notes as comments. |
| `voice/<table>.transform.yaml` | What the table's rows mean, read top to bottom. A questionnaire's spec melts each response into answers and gives each its score, its assay and, when its gate opens, its HPO phenotype. |
| `voice/common.schema.yaml` | What every Voice table shares: the participant and session slots, the working records a questionnaire's spec hands on, the answer scales PHQ-9 and GAD-7 share. |
| `voice/answers.transform.yaml` | Shared by every questionnaire: a scored answer written as a phenopacket measurement and, when it asserted one, a phenotypic feature. |

The runner, `src/b2ai_dataset_ingest/linkml_native/runner.py`, knows no table. It finds the
tables from the schemas, reads and merges rows, runs each table's spec and then the shared
one, joins the pieces into one packet per participant, and writes each through the official
`phenopackets` library and the JSON writer production uses, which writes a score of 0
rather than leaving it out. Every call into linkml-map goes through
`linkml_native/safety.py`, which keeps cell values and participant ids out of log records,
warnings and exceptions; `B2AI_LINKML_UNSAFE_DEBUG=1` turns that off, for synthetic input
only.

## Running it

```bash
uv sync --extra linkml
bash scripts/fetch_synthetic_data.sh
uv run --extra linkml pytest tests/test_linkml_voice.py -q      # parity with production, validity
```

```python
from b2ai_dataset_ingest.linkml_native import runner
packets = runner.run(runner.LINKML_DIR / "voice", phenotype_dir)
runner.write(packets, out_dir)  # metaData.created is now; to rebuild a run, pin it:
# runner.write(packets, out_dir, runner.load_metadata(created="2026-12-15T00:00:00Z"))
```

On the real release, run the counts-only comparison as the account that owns the data:
`scripts/linkml_voice_parity.py --input <phenotype dir>`. It also validates every packet of
both pipelines against linkml-phenopackets, and reports problems by kind and place, never by
value. `scripts/validate_phenopackets.py <dir>` does the same for packets already written.

## Conventions the tests hold you to

- **Copy codes, never type them.** Every HP and MONDO code must exist, be current and carry
  its release label (`tests/test_linkml_codes.py`); every prefix needs a Resource in
  `metadata.yaml`; one code has one label everywhere.
- **A gate lives in the spec**, in the one form
  `{'id': 'HP:…', 'label': '…'} if (slot('score') or 0) >= N else None`, and only on an
  exact or broad mapping. Its `rationale` restates the threshold, the term, the predicate and
  the confidence, so it must say exactly what the expression and the schema say
  (`tests/test_linkml_voice_mappings.py`). The reason for a threshold goes in a comment next
  to it.
- **List every spelling of an answer** the data dictionary defines: its label and its code
  (a number also as a decimal, `1.0`). An answer the score table does not list has no score
  and writes nothing.
- **Name a column as the real release names it** in the slot's `aliases` when the synthetic
  release names it differently (the per-instrument session columns).
- **Multi-line expressions go in parentheses**: a folded YAML line keeps the newlines of the
  lines indented under it, and an expression may only break inside brackets.
