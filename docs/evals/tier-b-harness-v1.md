# Tier B harness v1

This harness implements the mechanical stages of the frozen Tier B protocol.
The November mechanical evaluation remains the accepted reference. Tier B
pins its manifest digest and uses a separate set of private artifacts and
outputs. The Amendment 1 committee replicate remains outside the Tier B run
sets.

## Owner decisions before the next phase

- Approve the checksummed input-selection profile and record that approval
  privately. The repository copy remains marked
  `pending_owner_approval` until approval is given. Prepare requires an
  approval receipt with `approved_by` set to `Pete` and `profile_sha256` set to
  the checksum of that exact version.
- Freeze the sorted analyst-covered cohort, its two quantitative-only
  exclusions, and the eight-company human cohort. Check that the eight cover
  all six cases named in the judge specification.
- Confirm whether the captured theme labels satisfy the independence
  requirement. Any approved rewrite belongs in a properly versioned input
  before the atomicity audit. The execution harness verifies pre-audit inputs
  against their frozen source records.
- Before the ready manifest, name the two independent Codex judge sessions,
  their exact model and runtime, and three distinct private seeds. Prepare
  requires the private cohort and profile approval first. Judge configuration
  becomes mandatory when the ready manifest is frozen.

## Private paths and phase manifests

Run these commands from the repository root in an environment with the
project dependencies. The shell examples use `python` from that environment.
Set `TIER_B` to a new private execution directory outside every checkout and
outside the accepted run directory. All configured paths are canonical,
absolute paths. The private benchmark record directory contains the 26
top-level JSON files. Cohort files use a canonical ticker per line, sorted
uniquely, with LF and a final newline. The three files contain 24, eight and two
companies respectively. Keep every configuration and phase artifact private.

The prepare configuration contains `mode` (`authoritative` or
`development`), `mechanical`, `baseline_db`, `candidate_db`,
`benchmark_directory`, `cohort`, `human_cohort`, `exclusions`,
`profile_approval`, `mechanical_output_roots`, and `outputs`. List all
accepted mechanical output directories in `mechanical_output_roots` as
sorted, unique, existing absolute paths. The accepted manifest's directory
is protected automatically. The outputs object contains
`private_directory` and `public_report`. Put the public report outside the
private output directory and separate from all inputs.

The manifest configuration keeps `mode`, `mechanical`, both database paths,
`benchmark_directory`, `mechanical_output_roots`, and `outputs` from the prepare configuration. Replace
the four cohort and approval keys with an `artifacts` object containing those
same four file paths plus the artifact paths in the table below. Also set
`status`, `previous`, and `judging`. The first manifest sets `previous` to
null. Later manifests name the preceding manifest. Keep all earlier artifact
bindings. The command freezes file paths and hashes, checks history, and
rejects changes to previous bindings.

| Status | Artifact keys added by this phase |
| --- | --- |
| `inputs_frozen` | `cohort`, `human_cohort`, `exclusions`, `profile_approval`, `inventory`, `initial_themes`, `evidence_baseline`, `evidence_candidate` |
| `themes_frozen` | `atomicity_log`, `atomic_themes` |
| `scope_frozen` | `scope_1`, `scope_2`, `scope_consensus` |
| `ready` | `packet_baseline`, `packet_candidate` |
| `judged` | `judge_1`, `judge_2` |
| `sampled` | `consensus`, `sample` |
| `human_frozen` | `human_decisions` |
| `validated` | `human_expansion` |

Set `judging` to null through `scope_frozen`. Starting at `ready`, give it
`sessions`, `shuffle_seeds` and `human_sampling_seed`. The first two are
objects keyed by `judge_1` and `judge_2`. Each session contains `session`,
`model`, and `runtime`. The runtime contains `client`, `client_version` and
`transport`. Generate three independent 32-byte seeds and use their lowercase
hex encodings. The harness adds the checksummed prompt and schema and the
two-attempt retry policy. Keep this configuration fixed through validation.

## Commands in execution order

The **next phase begins in a fresh atomicity-audit session**. Do not give that
session Moat claim or committee text. The first command produces the source
inventory, the initial themes, and metadata-only evidence indexes. The
`atomicity-input.json` projection joins themes, source-record digests, and the
opaque filing-bundle IDs. The optional filing export verifies the exact
normalized document bytes and places the prose in a separate private file.
Both reviewer exports rebuild the prose-free evidence indexes from the
verified snapshots before producing any projection.

```sh
python scripts/run_tier_b_v1.py prepare --input "$TIER_B/prepare.json"
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/inputs-config.json" --out "$TIER_B/inputs-manifest.json"
python scripts/run_tier_b_v1.py review-documents --input "$TIER_B/inputs-manifest.json"
```

The atomicity session returns `atomicity-log.json`. It contains `version`
(`tier-b-atomicity-v1`), `source_sha256` (the hash of `initial-themes.json`),
`auditor`, `session`, and `entries`. Each entry contains `parent_id`,
`action` (`keep` or `split`), `children` (an ordered list of text,
empty for `keep`), and `reason`. Every parent needs one entry. The harness
assigns split children stable IDs and preserves their parent IDs.

```sh
python scripts/run_tier_b_v1.py freeze-themes --input "$TIER_B/inputs-manifest.json" --extra "$TIER_B/atomicity-log.json"
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/themes-config.json" --out "$TIER_B/themes-manifest.json"
python scripts/run_tier_b_v1.py review-input --input "$TIER_B/themes-manifest.json"
```

Send the private review projection and verified filing material to the two
independent source-scope sessions. Each returns `version`
(`tier-b-source-review-v1`), `reviewer`, `session`, `theme_sha256`,
`evidence_sha256`, and `decisions`. Copy both hashes from the projection.
Each decision contains `theme_id`, `bundle_id`, `decision`, and `reason`.
The supplied set is exactly the projected theme and evidence bundle pairs.
Write a private bindings JSON object with `scope_1` and `scope_2` pointing to
the two reviews.

```sh
python scripts/run_tier_b_v1.py scope-consensus --input "$TIER_B/themes-manifest.json" --extra "$TIER_B/scope-bindings.json"
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/scope-config.json" --out "$TIER_B/scope-manifest.json"
python scripts/run_tier_b_v1.py packets --input "$TIER_B/scope-manifest.json"
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/ready-config.json" --out "$TIER_B/ready-manifest.json"
python scripts/run_tier_b_v1.py judge-exchange --input "$TIER_B/ready-manifest.json" --extra judge_1
python scripts/run_tier_b_v1.py judge-exchange --input "$TIER_B/ready-manifest.json" --extra judge_2
```

Keep the exchange lists with the operator. Give each judge the checksummed
prompt and one packet at a time from its own list, in the exported order.
Before exporting a list, the harness rebuilds both private packets from the
immutable snapshots and checks that they match the bound packet files.
Reconciliation repeats that check and verifies the saved exchange lists
before importing receipts.
Theme and claim IDs in the exchange are keyed per packet and judge. Return
the IDs from the assigned exchange. The harness validates those aliases
and resolves them to private stable IDs before reconciliation.
Judges must be fresh sessions whose participants have seen neither the
accepted mechanical results nor earlier Tier B work. The harness imports
receipts from those sessions. A receipt contains `version`
(`tier-b-judge-receipts-v1`), `judge_slot`, `session`, `model`, `runtime`,
`exchange_sha256`, and `entries` in exchange order. Each entry contains
`packet_sha256` and `attempts`. Hash the complete ordered list for the
exchange digest and the individual packet for the packet digest. Both use
SHA-256 of the UTF-8 JSON with sorted object keys, compact separators
and unescaped Unicode. Each attempt contains `attempt`,
`timestamp`, `model`, `runtime`, `prompt_sha256`, `packet_sha256`,
`outcome`, `response`, and `request_id`. The outcome is `valid`,
`schema_invalid`, or `transport_failure`. Use the raw response string when
one was received and null for transport failure. Use a unique request ID
for every attempt in the judge session. Two unsuccessful attempts
produce a recorded abstention. Keep receipt files and attempt data private.

```sh
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/judged-config.json" --out "$TIER_B/judged-manifest.json"
python scripts/run_tier_b_v1.py reconcile --input "$TIER_B/judged-manifest.json"
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/sampled-config.json" --out "$TIER_B/sampled-manifest.json"
python scripts/run_tier_b_v1.py human-input --input "$TIER_B/sampled-manifest.json"
```

The independent human receives `human-input.json` and the verified filing
material. Keep the consensus and sample membership reasons with the operator.
The initial human record contains `version`
(`tier-b-human-review-v1`), `reviewer`, `session`, `sample_sha256`,
`systematic_defect` (boolean), and `decisions`. Each decision contains the exported `id`,
`decision`, `reason`, and `claim_id`. For a human Match, use the claim alias
shown in the audit packet. Use null for all other decisions. Freeze this
record in the `human_frozen` manifest.

```sh
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/human-config.json" --out "$TIER_B/human-manifest.json"
```

When the frozen initial judgments require expansion, provide a private
canonical eight-company expansion file. The harness checks the trigger
against the initial record before exporting the additional cases.

```sh
python scripts/run_tier_b_v1.py human-input --input "$TIER_B/human-manifest.json" --extra "$TIER_B/expansion-cohort.txt"
```

Bind a separate expansion record with `version` (`tier-b-human-expansion-v1`),
`initial_sha256` (the initial human record's file hash), `expansion_cohort`
(the sorted list), and `decisions` (the additional cases only). Supply empty
lists for the latter two fields when expansion is unnecessary. The machine
record and the original human judgments are preserved alongside additions.

```sh
python scripts/build_tier_b_manifest_v1.py --config "$TIER_B/validated-config.json" --out "$TIER_B/validated-manifest.json"
python scripts/run_tier_b_v1.py report --input "$TIER_B/validated-manifest.json"
```

Report writes private company/section records before computing aggregates.
The execution receipt binds the private summaries and the public report.
Stage outputs use atomic, write-once publication. Repeating a stage with the
same bytes is safe. A changed freeze requires a separate private execution.

## Mechanical decisions

- Source scope is keyed by theme and exact filing bundle. The same frozen
  assignment can serve different source denominators when historical packets
  used different filings. A missing evidence binding yields an explicit
  unbound case and requires `source_unclear`.
- AI analysis is selected as of the bound verdict timestamp when usable. With
  a missing verdict, analysis from before the run started and from the
  evaluated run itself is eligible. Same-run rows are bounded by the
  completion time when available. The committee's persisted claim runs must
  agree with the selected AI lineage for its persona packets to be eligible.
- The AI reuse chain points to the request frame. Filing provenance includes
  all bound documents, including sections with no citation. The accession
  and section order must match the recorded request. Asserted citations
  are checked against verified normalized text, including quote text and
  offsets. Each reuse source must have been persisted by the time of its
  copy. The request frame uses the original analysis's persisted timestamp.
  Reused committee prose binds the originating verdict's verified
  claim runs and filing bundle. Snapshot staleness flags are retained as
  private provenance.
- The single moat assignment covers both narrative and assigned-source themes.
  The source submetric and narrative recall have separate denominators.
  Explicitly ruled-out sources are used in a diagnostic packet. A
  contradiction reason carries the opposing claim ID without consuming a
  Match assignment.
- Investment-thesis segmentation v1 splits on lines and on sentence-ending
  punctuation followed by whitespace and a capital letter or digit. It
  skips common abbreviations and dotted initials, and strips list markers and
  reference tags. A statement ID binds the original statement hash, order,
  company, run and channel.
- Exchange-qualified and explicitly labelled ticker symbols are redacted
  case-insensitively. Short symbols require that ticker context. Case
  variants of company aliases are masked using context. Bound filenames,
  resolved historical run IDs, and provenance hashes are masked in themes
  and claims. Ambiguous identity and
  restricted text cause the affected packet to abstain, as do invalid claim
  provenance and inconsistent cached statement text.
- Audit sampling ranks unique eligible decisions using the frozen seed and
  rounds 10% up to a whole decision. Recorded unresolved decisions are all
  included, even when the packet abstains from automated recall. Private
  company summaries count one-sided unresolved decisions separately from
  scored decisions. The private sample is persisted before any aggregate is
  computed.
- Public numeric figures use a connected family across runs and linked
  sections. The allowlist includes recall denominators, judge agreement and
  unresolved counts, source shares, and paired comparisons. A protected cell
  suppresses its linked counts and rates. The contributor check covers
  source-scope counts and their complements. It combines subtractions across
  runs, recall views, and cohorts, and checks source-scope and recall
  outcome counts between sections that share benchmark themes. A denominator
  fixed by the frozen benchmark and identical in both runs is treated as one count.
  Unmatched claims have no precision denominator.
