# Project Moat Tier B judge specification v1

**Status:** FROZEN (approved by Pete, 2026-12-01)

**Owner:** Pete

**Governed by:** `eval-spec-v1.md`, Amendment 1 and Amendment 2

**Purpose:** Reproducible, blinded judgment of qualitative benchmark-theme
recall, with the 10-K evidence boundary reported separately from the complete
multi-source benchmark

This specification turns §10 and §11 of the frozen evaluation contract into an
executable judging protocol. It does not change the production pipeline,
Morningstar capture, accepted mechanical evaluation or committee thresholds.

## 1. Frozen private inputs

Before execution, the private Tier B manifest MUST bind these files by absolute
path and SHA-256:

1. the sorted 24-company analyst-covered cohort, UTF-8, one canonical ticker
   per line, LF line endings and a final newline;
2. the exact eight-company human-validation cohort, drawn from the 24-company
   cohort and frozen before judge results are inspected;
3. the atomic benchmark-theme file after the theme-only atomicity audit;
4. the two independent source-scope decision files and their resolved
   consensus file;
5. baseline and candidate Moat claim packets, including their production run
   IDs, content hashes and frozen evidence-bundle identifiers;
6. deterministic committee Bear and secondary-thesis statement packets for
   each available evaluated run;
7. the judge prompt and output schema;
8. the exact judge model identifier and runtime provenance; and
9. the fixed human-audit sampling seed.

The two quantitative-only benchmark records are structurally unavailable for
narrative recall. They are recorded as exclusions and MUST NOT be converted to
zero recall. A cohort substitution or input-hash change requires a new
manifest.

The manifest MUST also bind the base evaluation specification, Amendment 1,
Amendment 2 and this document by version, path, SHA-256 and `FROZEN` status.

## 2. Ordered phases and role separation

Tier B executes in this order:

1. freeze the cohort and human-validation cohort;
2. audit benchmark themes for atomicity and make a preliminary source-boundary
   pass without seeing Moat output;
3. split any pre-freeze `mixed` themes, then freeze and hash the atomic theme
   file;
4. classify source availability on the frozen themes in two independent,
   Moat-blind reviews;
5. resolve and freeze source classifications;
6. construct and hash the Moat packets without exposing benchmark themes to
   the packet builder;
7. run two independent blinded match judges;
8. reconcile consensus and Unresolved decisions mechanically;
9. select the frozen human-audit sample before aggregate judge results are
   read;
10. perform and append human validation; and
11. produce private detail and disclosure-safe aggregate reporting.

No person or model that has seen the accepted mechanical evaluation results,
this evaluation's aggregate Tier B results, or the other judge's decisions may
act as a Tier B match judge. Source-scope reviewers and atomicity reviewers may
not later act as match judges for the same run.

## 3. Benchmark-theme atomicity audit

The audit receives benchmark themes, stable IDs, section names, benchmark
provenance and the exact 10-K evidence bundle, but no Moat claim text or
output-derived hint. Its preliminary source-boundary pass exists only to find
compound themes whose addressable and external-only propositions must be split
before freeze; it is not the final independent source classification.

A theme is atomic when one Moat claim could satisfy it without also needing to
satisfy a second independently meaningful proposition. Conjoined background
that only explains one material proposition does not require a split. When a
split is required:

- child IDs are deterministically derived from the parent ID and child order;
- each child retains the parent ID;
- the original captured meaning is preserved;
- no child is tailored to anticipated Moat wording; and
- the transformation is recorded in an append-only audit log.

The frozen file contains the final child themes and unsplit themes. After its
hash is recorded, later phases cannot alter it.

## 4. Source-availability review

Source-scope reviewers apply Amendment 2 independently. The exact evidence
boundary is the filing-document bundle actually bound to the corresponding
Moat analysis packet, including a 10-K/A or original 10-K fallback only when
that document is part of the frozen packet.

Allowed internal decisions are:

- `available_from_10k`;
- `not_available_from_10k`;
- `mixed`; and
- `source_unclear`.

The human-facing label for `not_available_from_10k` is **Not available from the
10-K**. `mixed` returns to the atomicity audit only before the theme file is
frozen. After freeze, it resolves to `source_unclear` for that run.

Each decision records one reason code:

- `explicit_in_frozen_filing`;
- `reasonably_inferable_from_frozen_filing`;
- `requires_later_event`;
- `requires_analyst_forecast`;
- `requires_non_filing_company_source`;
- `requires_external_industry_or_channel_evidence`;
- `compound_source_boundary`; or
- `insufficient_source_evidence`.

Agreement on the decision freezes consensus. Both reason codes are retained
when they differ. A disagreement on the decision, or either reviewer's
`source_unclear`, freezes as `source_unclear`.

## 5. Moat packet construction

The base specification's benchmark-section mapping is unchanged. Primary and
secondary inputs remain separate.

AI-analysis claims are included only when asserted and valid under production
preflight. Identical content hashes are judged once and shared across runs.
Committee Bear statements and secondary investment-thesis statements are split
deterministically by run, ticker, section and statement order; each stable ID
also includes the statement text hash. A missing required packet Abstains and
is never borrowed from another run.

The packet builder records the exact filing evidence bundle for each AI packet
but does not decide whether a benchmark theme is available from it.

## 6. Strict semantic match rubric

Judges receive one shuffled company-section packet at a time containing only:

- opaque company and run aliases;
- section name;
- stable benchmark-theme IDs and independently written theme text;
- stable Moat claim IDs and claim text; and
- the allowed output schema and rubric.

They do not receive tickers, company names, source-availability labels,
baseline/candidate identity, expected fix direction, committee status,
mechanical results, the other judge's output or desired-answer notes.

For every benchmark theme, the allowed decisions are:

- `Match`: one identified Moat claim expresses the same material proposition,
  including any mechanism, direction or qualifier necessary to preserve its
  meaning;
- `No match`: no available Moat claim expresses that material proposition; or
- `Unclear`: genuine ambiguity in the theme, claim or relationship prevents a
  reliable decision.

There is no partial credit. Shared topic, entity or vocabulary is insufficient.
A broad claim does not match a narrower theme when it omits a material
mechanism, direction or qualifier. Extra non-conflicting detail is allowed when
the complete material proposition is still present. The source-availability
classification never lowers this standard.

Each decision records exactly one reason code:

### Match

- `same_material_proposition`;
- `equivalent_wording`; or
- `same_mechanism_and_direction`.

### No match

- `topic_overlap_only`;
- `different_proposition`;
- `missing_material_mechanism`;
- `missing_material_direction_or_qualifier`;
- `contradicts_benchmark_theme`; or
- `no_candidate_claim`.

### Unclear

- `benchmark_theme_ambiguous`;
- `moat_claim_ambiguous`; or
- `relationship_ambiguous`.

No confidence score is collected. Uncertainty is represented by `Unclear` and
by disagreement between the two judges.

## 7. One-to-one assignment and consensus

Within each company and section, a judge assigns each matched benchmark theme
to exactly one Moat claim and each Moat claim to at most one benchmark theme.
The judge considers the whole section jointly rather than making independent
pair decisions that could violate the one-to-one rule.

Each judge outputs one record per benchmark theme with a nullable Moat claim
ID, decision and reason code, plus the IDs of unmatched Moat claims. Mechanical
validation rejects duplicate assignments, unknown IDs, omitted themes,
additional fields and invalid decision/reason combinations.

Consensus is intentionally conservative:

- the same `Match` edge from both judges becomes consensus Match;
- `No match` from both judges becomes consensus No match; and
- every other combination, including two Matches to different claims, any
  `Unclear`, or Match/No match disagreement, becomes `Unresolved`.

No third model forces a primary label. Human review is appended later and does
not overwrite the machine record.

## 8. Metrics and interpretation

For a denominator of `n` themes:

```text
lower recall = consensus Matches / n
upper recall = (consensus Matches + Unresolved) / n
```

These bounds are calculated separately for:

- the full frozen benchmark-theme denominator; and
- the `available_from_10k` denominator.

Counts and bounds are reported by company and mapped section before any
cross-company aggregate. Company-level macro recall is primary; themes are not
treated as independent population observations.

The report also gives the counts and share of themes labelled **Not available
from the 10-K** and `source_unclear`. The first measures the information gap to
the multi-source benchmark. Neither category may be described as a Moat
reasoning miss.

Direct contradictions are reported separately. Unmatched Moat claims are
counted but do not create a precision denominator and are not presumed false.

## 9. Human validation

The exact eight-company set is frozen privately before automated judging. It
must cover mega-cap contamination, thin coverage, sector-template language,
commodity reasoning, an explicit-contradiction case and an ordinary case.

Human validation includes:

1. every source-scope and match decision for those eight companies;
2. every `Unresolved` match decision outside them; and
3. a blinded 10% sample of consensus Match and consensus No match decisions
   outside them, selected with the manifest-bound seed before aggregates are
   inspected.

The audit expands to another eight companies if the human disagrees with more
than 10% of audited consensus decisions or finds a systematic rubric defect.
Expansion follows the base specification; it never changes the original
machine record.

## 10. Required outputs

Private outputs include the manifest, atomicity log, frozen themes,
source-scope decisions, both judge files, consensus file, sample selection,
human decisions and company/section summaries. Every file is hashed.

The disclosure-safe report contains derived counts, bounds and methodology
only. It includes no Morningstar prose, captured values, company-level
proprietary examples or private paths. Existing small-cell and secondary-
suppression rules apply.

The report MUST state:

- Tier B measures theme recall, not general correctness or precision;
- full-benchmark recall includes an information-access disadvantage;
- 10-K-addressable recall is conditional on the frozen source-scope review;
- **Not available from the 10-K** is an evidence-boundary label, not a
  reasoning failure; and
- automated results remain provisional until the frozen human audit is
  complete.

## 11. Approval and freeze

Approved before Tier B atomicity review, source-scope classification or match
judging:

- exact 24-company analyst-covered cohort with two quantitative-only
  exclusions;
- theme-only atomicity audit before exposure to Moat output;
- strict semantic matching with no partial credit;
- source-scope review independent from match judging;
- full-benchmark and 10-K-addressable recall reported together;
- two independent judges with conservative consensus;
- no judge confidence field;
- preselected eight-company human-validation set plus unresolved and 10%
  consensus auditing; and
- report wording **Not available from the 10-K**.

**Owner approval:** Pete, 2026-12-01

**Frozen at:** 2026-12-01

**Frozen specification SHA-256:** recorded in
`docs/evals/tier-b-judge-spec-v1.md.sha256`, computed over this file exactly as
committed.
