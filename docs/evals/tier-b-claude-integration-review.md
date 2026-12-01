# Tier B integration review for Claude

Please review the implementation against the production schemas and the
synthetic fixtures in `tests/test_tier_b_harness.py`.

- Check the joins from the fixed committee run through canonical ticker,
  `ai_claims_run_ids`, historical `ai_analysis`, and the terminal persisted
  request's ordered `document_map`. Check that the filing join retains
  bound documents without citations.
- Check the row-level AI and committee cache chains, including source
  verdicts under partial runs. Verify that the historical committee cache
  recomputation receives the same AI keys as the original bundle.
- Check first-claims resolution across copy-forward rows and the treatment of
  asserted claims, insufficient-evidence counts and identical content hashes.
- Check the private packet schema against the blinded projection. Only
  stable opaque IDs, aliases, mapped section, allowed schema and text should
  cross the boundary. Check identity and metadata redaction on synthetic
  variants.
- Check reuse of the production persona parser for Bear and Quality
  `STATEMENT` text. Confirm the thesis path reads `investment_thesis` and
  applies the versioned segmentation rule.
- Check missing-verdict and invalid-lineage abstentions, especially that
  committee text stays tied to the evaluated verdict and that the AI-only
  path remains independent.
- Use the synthetic historical SQLite fixtures and the synthetic phase walk
  to review joins, cache reuse, projection and abstentions.
