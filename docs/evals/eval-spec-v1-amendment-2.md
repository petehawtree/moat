# Project Moat eval-spec-v1 amendment 2

**Status:** FROZEN (approved by Pete, 2026-12-01)

**Amendment owner:** Pete

**Base specification:** `docs/evals/eval-spec-v1.md`

**Base specification SHA-256:** `76ad487b10f1e114ff4ccd01247a110821cb495de43ed618f9b32f4a5a1163d6`

**Prior amendment:** `docs/evals/eval-spec-v1-amendment-1.md`

**Prior amendment SHA-256:** `fa95f4be7445abcae9514b18b75963b47b099db311eaf2a109030e9ece46d8a3`

**Purpose:** Make Tier B distinguish reasoning within Moat's 10-K evidence
boundary from the information-coverage gap to a multi-source analyst benchmark

This is an append-only amendment to the frozen v1 specification. The base
document and Amendment 1 remain unchanged. This amendment controls wherever it
is more specific than, or conflicts with, §10 or §11 of the base specification.
All other v1 and Amendment 1 rules remain in force.

Tier B execution MUST also follow the frozen
`docs/evals/tier-b-judge-spec-v1.md`. A Tier B execution manifest produced
after this amendment MUST bind the base specification, Amendment 1, this
amendment and the Tier B judge specification by version, path, SHA-256 and
`FROZEN` status. This amendment does not invalidate or alter the accepted
mechanical evaluation run, which did not execute Tier B.

The amendment digest is recorded in
`docs/evals/eval-spec-v1-amendment-2.md.sha256`.

## A2.1. Evidence-boundary principle

Morningstar's analyst research can use company filings, analyst forecasts,
earnings calls, industry research, later events and other sources. The Moat
qualitative analysis being evaluated is deliberately limited to its frozen
10-K evidence bundle. An unmatched theme that could not reasonably have been
supported from that bundle measures an information-coverage gap; it is not, by
itself, evidence of a reasoning failure.

The semantic standard for `Match` is not relaxed. Tier B instead reports two
views over the same independently judged one-to-one assignments:

1. **Full-benchmark recall** retains the base specification's comparison with
   all eligible analyst benchmark themes. It measures how much of the complete
   multi-source analyst output appears in Moat's output.
2. **10-K-addressable recall** uses only benchmark themes classified as
   `available_from_10k`. It measures theme recall within the evidence boundary
   actually available to Moat.

Neither view is a precision or factual-correctness metric. An unmatched Moat
claim remains unscored unless it directly contradicts an explicit benchmark
assertion, as already required by the base specification.

## A2.2. Source-availability classification

Every atomic benchmark theme MUST receive one of these source-availability
classifications before a match judge sees any Moat claim or mechanical result:

- `available_from_10k`: the theme's material proposition, including any
  necessary mechanism, direction and qualifier, could reasonably be supported
  from the exact contemporaneous 10-K evidence bundle bound to the evaluated
  Moat analysis packet;
- `not_available_from_10k`: the material proposition requires information
  outside that bundle, such as a later event, analyst forecast, earnings call,
  management interview, channel or industry research, or another external
  source;
- `mixed`: the theme contains independently meaningful 10-K-addressable and
  external-only propositions and must return to the pre-freeze atomicity audit
  for splitting; and
- `source_unclear`: the available evidence is insufficient to determine the
  boundary reliably.

The report-facing label for `not_available_from_10k` is exactly **Not available
from the 10-K**. Internal enum names MUST NOT replace that wording in prose
intended for a human reader.

Classification turns on reasonable recoverability from Moat's exact evidence
bundle, not on which source Morningstar happened to cite or use. A theme
remains `available_from_10k` when Morningstar used another source but the same
material proposition was reasonably supportable from Moat's contemporaneous
10-K. Conversely, information published only after the frozen filing or after
the Moat packet's evidence cut-off is not available merely because it later
became public.

Two independent source-scope reviewers classify the themes in separate
contexts. They may see the atomic benchmark theme, its provenance and the
exact 10-K evidence bundle, but MUST NOT see Moat claims, match decisions,
baseline/candidate identity, committee output or aggregate evaluation results.
Agreement freezes the classification. Any disagreement or either reviewer's
`source_unclear` result freezes as `source_unclear`; it is not forced into an
addressable or unavailable category.

## A2.3. Atomicity before source classification

The benchmark-theme atomicity audit occurs before source classification and
before any Moat claim is shown. A theme containing two propositions that could
be matched independently MUST be split into child themes with stable IDs and a
recorded parent ID. Splitting MUST preserve the captured meaning; it cannot add
a new proposition, merge distinct themes, or rewrite a theme to resemble Moat
output.

Once the atomic theme file is frozen and hashed, no theme may be created,
deleted, merged, split or substantively rewritten during source classification
or match judging. A `mixed` result after freeze therefore becomes
`source_unclear` for the frozen run rather than triggering a post-hoc edit.

## A2.4. Denominators and reporting

For each company and mapped section, the report MUST show counts sufficient to
reconcile:

- all frozen atomic benchmark themes;
- `available_from_10k` themes;
- themes labelled **Not available from the 10-K**;
- `source_unclear` themes;
- consensus Matches, consensus No matches and Unresolved match decisions; and
- unmatched Moat claims, outside any precision denominator.

The full-benchmark lower and upper recall bounds use all frozen atomic themes
eligible under the base specification. The 10-K-addressable lower and upper
recall bounds use only `available_from_10k` themes. In both views, the lower
bound treats Unresolved match decisions as misses and the upper bound treats
them as hits.

Themes labelled **Not available from the 10-K** remain in full-benchmark
recall. They do not enter the 10-K-addressable denominator and MUST NOT be
described as a Moat reasoning miss. `source_unclear` themes remain visible in
coverage accounting but do not enter the 10-K-addressable denominator.

The report MUST present both recall views together. It MUST NOT publish only
the source-aware result, use the source classification to relax a semantic
match, or describe full-benchmark misses as reasoning failures without
separating the information boundary.

## A2.5. Approval and versioning

The following decisions were approved before Tier B judging:

- retain strict semantic Match/No match logic: **approved**;
- preserve full-benchmark recall: **approved**;
- add 10-K-addressable recall over a preclassified denominator: **approved**;
- classify reasonable recoverability rather than Morningstar's actual source:
  **approved**;
- label external-only themes **Not available from the 10-K**: **approved**; and
- freeze source availability before match judges see Moat output: **approved**.

**Owner approval:** Pete, 2026-12-01

**Frozen at:** 2026-12-01

**Frozen amendment SHA-256:** recorded in
`docs/evals/eval-spec-v1-amendment-2.md.sha256`, computed over this file exactly
as committed.
