# Plan: the whole Bridge2AI-Voice ingest in plain LinkML

- **Date:** 2026-12-14
- **Related:** [ADR-0001](../adr/0001-name-architecture-tooling.md),
  [ADR-0002](../adr/0002-conditional-hpo-mapping.md),
  [plan 0001](0001-voice-ingest-remaining-work.md), [SDD: voice-ingest](../design/voice-ingest.md)

## Context

On 2026-11-18 we decided to move the ingest onto LinkML-ecosystem tooling: hand-written,
readable LinkML schemas for the source tables and linkml-map specs for the transform, in
place of the custom pieces the SSSOM and LinkML communities object to (the SSSOM extension
columns that encode conditions, the `config/` YAML dialect, the IR). An untracked prototype
(`experiments/linkml_native/`) did one table, PHQ-9, and its packets matched production
exactly. This plan does the same for everything the production Voice reader emits.

What production emits from the public synthetic release: 173 packets with 891 measurements,
669 diseases and 104 HPO features, from `demographics`, the 19 `diagnosis/` files and 11
questionnaires carrying 32 value gates. The prototype covered PHQ-9 only (152 measurements,
40 features) and wrote no subject, diseases or `metaData`.

Checked before starting, on 2026-12-14:

- linkml-map 0.6.2 and linkml-phenopackets 0.2.0 are drop-ins for the prototype: its 98
  PHQ-9 packets came out byte-identical.
- linkml-map 0.6.2's `required_slots` replaces the prototype's `if phenotype else None` guard
  on every field, with identical output.
- A linkml-map spec cannot import another. Shared transform logic has to be shared by
  chaining specs, not by inclusion.
- A fresh production run matches the November baseline (173/173), but the committed
  `examples/phenopackets/voice-synthetic/` is stale (159 packets differ in `metaData`). The
  oracle is a production run made at test time, never `examples/`.
- Stock `gen-sssom` builds the right triples from a schema's mappings, with
  `b2ai:<table>.<column>` subjects, but writes no `mapping_justification`, labels or
  confidence.

Decided:

- **Parity before breadth.** First reproduce exactly what production emits, with production
  as the test oracle. Tables production does not ingest come after, as new curation work.
- **Gates live in the specs**, as linkml-map expressions. A gate turns an answer into an
  assertion; it is a transformation, not a constraint on the questionnaire, so it does not
  go into schema `rules` (the shape open PR #44 uses for AI-READI).
- **The ontology-code check follows the mappings into the LinkML files.** The oaklib check
  that no code is made up runs on `mappings/*.sssom.tsv` today; it must cover every id and
  label in the schemas and specs. Whether plain SSSOM is then generated from the schemas or
  kept as the curated record is decided later.

## Steps

1. **Move the prototype into the repo, with a parity test.** `linkml/voice/` holds the LinkML
   files, `src/b2ai_dataset_ingest/linkml_native/` the generic runner and its PHI guard, and
   `tests/test_linkml_voice.py` compares the runner's packets with a production run on the
   synthetic release and on `tests/data/multisession`. A `linkml` extra pins linkml-map and
   linkml-phenopackets; a CI job fetches the public synthetic release and runs the test.
2. **GAD-7 next, to settle how specs share code.** Same answer scale as PHQ-9, 4 gates, and
   it shares LOINC:69722-7 with PHQ-9, so the only new question it raises is sharing. Each
   instrument's spec ends at a common `ScoredAnswer` record (score, assay, gate, question,
   rationale); one shared spec turns any `ScoredAnswer` into the phenopacket `Measurement`
   and `PhenotypicFeature`.
3. **Each shape PHQ-9 never had, once, before the bulk:** demographics into the subject (two
   sex columns with one taking precedence, age as an ISO 8601 duration); the diagnosis files
   (19 files into one class, the file name as the condition, one MONDO table; `control` and
   the conditions still marked TODO give a packet but no disease); VHI-10's precomputed
   total; `metaData` with a Resource for exactly the prefixes used; the real release's
   per-instrument session columns (`phq_9_session_id`, ...) as schema `aliases`, tested on a
   fixture with renamed headers.
4. **The remaining nine questionnaires**, each landing with its parity check.
5. **Whole-packet parity** on both trees, a canary test for the PHI guard, the ontology-code
   check over the LinkML files, and a test that each gate's rationale states the threshold,
   term and predicate its expression and schema actually use. Then a PHI-safe parity report
   for the real release, which the data owner runs.

After this plan, and only once the real-release report is clean: switch `b2ai-ingest voice`
to the runner and delete `config/voice`, the Voice reader, the IR and the SSSOM extension
columns (a plan of its own).

## Critical files

- `linkml/metadata.yaml`: the `MetaData` every packet starts from, as a linkml-phenopackets
  instance. Copied from `ontology/resources.py` and checked against it.
- `linkml/voice/*.schema.yaml`: one per source table, plus `common.schema.yaml` for the
  records instruments share.
- `linkml/voice/*.transform.yaml`: one per table, plus the shared `answers.transform.yaml`.
- `src/b2ai_dataset_ingest/linkml_native/runner.py`: finds tables from schema annotations
  (`source_table`, `file_name_slot`), reads and merges rows, chains the specs, joins pieces,
  adds `metaData`, writes through the `phenopackets` library. Knows no table.
- `src/b2ai_dataset_ingest/linkml_native/safety.py`: keeps cell values out of linkml-map's
  log records, warnings and exceptions.
- `tests/test_linkml_voice.py`: parity with production.
- `pyproject.toml`: the `linkml` extra. `.github/workflows/ci.yml`: the `linkml-native` job.

## Verification

```bash
uv sync --extra linkml
bash scripts/fetch_synthetic_data.sh
uv run --extra linkml pytest tests/test_linkml_voice.py -q
uv run ruff check
```

The parity test is the acceptance signal: every packet the runner writes equals the one
production writes, on the synthetic release and on the multi-session fixture.

## Out of scope

- **Voice tables production does not ingest:** `confounders/`, `pediatric/`,
  `pediatric_questionnaire/`, `enrollment/`, `task/`, `productive_vocabulary`,
  `psychiatric_history`. There are no production packets to check them against, and each
  needs curation decisions first.
- **AI-READI.** Its joins and stratified gates are a separate problem.
- **Switching the CLI and deleting the production Voice pipeline**, until the real-release
  parity report is clean.
- **The future of `mappings/*.sssom.tsv`** (generated from the schemas, or kept as the
  curated record).
- **Running anything on the real release.** That is the data owner's run, through the
  account that owns `data/real/`.

## Outcome (2026-12-14)

Steps 1 to 5 are done, one commit each. On the synthetic release the runner writes the
packets production writes: 173 packets, 891 measurements, 669 diseases, 104 features; 172
packets identical as a whole, `metaData` included, and one whose features come in another
order (compared as a set: production orders a questionnaire's features by the rows of its
SSSOM file). The same holds on the multi-session fixture, on it with the real release's
column names, and on it with no session columns. 14 specs pass `linkml-map validate-spec`;
`linkml lint` finds no errors.

Found on the way, not changed here because each changes production's output:

- **`MetaData.created` is missing from every packet**, production's included. Phenopacket v2
  requires it; the protobuf library does not enforce required fields, so nothing caught it
  until LinkML validated `metadata.yaml` against linkml-phenopackets' `MetaData`. Writing it
  makes every run's output differ by a timestamp. (Fixed 2026-12-15, below.)
- **The HP and MONDO versions the packets declare are not the releases their codes are
  verified against**: packets say hp 2025-05-06 and mondo 2025-06-03; the codes are checked
  against hp 2026-02-16 and mondo 2026-05-05, the releases the SSSOM sets pin.

Next, in order: the counts-only parity report on the real release
(`scripts/linkml_voice_parity.py`), run by the data owner; then a plan for switching the CLI
and retiring the production Voice pipeline.

### The real release, and valid packets (2026-12-15)

**Real-release parity is clean.** The data owner ran `scripts/linkml_voice_parity.py` on
Bridge2AI-Voice 3.1.0 on 2026-12-14: 833 packets from each pipeline, none differing in any
section (277 diseases, 48,950 measurements, 5,505 features), and equal measurement and feature
counts for every table. The real session columns resolved through `aliases`; no table was
left unmerged.

**The packets were not valid Phenopacket v2, in either pipeline.** They had been checked by
the protobuf library and against each other, and the protobuf library does not check
required fields. Validated against linkml-phenopackets' `Phenopacket`, with every field the
schema does not define counted as an error, none of the 173 synthetic packets passed,
production's or the runner's, for two reasons:

- `metaData.created` was missing from all 173.
- A score of 0 had no value: 344 measurements in 136 packets. `MessageToJson` leaves out a
  scalar that holds its default, so a zero answer was written as a quantity with a unit and
  no `value`. A protobuf reader gets 0.0 back; a reader of the JSON saw the answer as missing.

Structure, types, enums and field names were all valid. Both pipelines now write through one
module, `src/b2ai_dataset_ingest/phenopacket_json.py`, so parity still holds:

- `created` is the moment the run started, one value per run. `b2ai-ingest voice` and
  `aireadi` take `--created` to pin it, which rebuilds a run byte for byte (the committed
  examples relied on reruns being identical).
- The required fields that can be zero (`Quantity.value`, `ReferenceRange.low` and `.high`) are
  written even when they are. Nothing else in a packet changes: on the synthetic release the
  new files equal the old ones apart from 173 `created` and 344 zero values.

All 173 synthetic packets are now valid from both pipelines. `tests/test_linkml_voice.py`
validates every packet on all five trees and every written file, and fails if no zero score
was written. `scripts/linkml_voice_parity.py` now reports validity too; it and
`scripts/validate_phenopackets.py` (for packets already written) print problems by kind and
place only, because the validator's messages quote values. This is schema validation;
ontology checks such as an obsolete term are still phenopacket-tools' job.

On the real release the data owner reran `scripts/linkml_voice_parity.py` (2026-12-15): all
833 packets are valid from both pipelines, and parity is unchanged, with no packet differing
in any section and the same counts as above.

Next: the plan for switching the CLI to the runner and retiring the production Voice
pipeline. Its precondition, a clean report on the real release, is met.
