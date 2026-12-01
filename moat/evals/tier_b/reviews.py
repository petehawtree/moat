"""External source-scope decisions and conservative mechanical consensus."""

from .contracts import CHANNELS, THEME_SECTION, fields, is_digest, nonempty, require
from .evidence import NO_EVIDENCE

SOURCE_REASONS = {
    "available_from_10k": ("explicit_in_frozen_filing", "reasonably_inferable_from_frozen_filing"),
    "not_available_from_10k": ("requires_later_event", "requires_analyst_forecast",
                              "requires_non_filing_company_source", "requires_external_industry_or_channel_evidence"),
    "mixed": ("compound_source_boundary",),
    "source_unclear": ("insufficient_source_evidence",),
}


def review_keys(themes, indexes):
    bundles = {}
    for evidence in indexes.values():
        for company, row in evidence["companies"].items():
            for channel in CHANNELS:
                key = (company, THEME_SECTION[channel])
                bundles.setdefault(key, set()).add(row["bundles"][channel])
    return {(theme["id"], bundle) for theme in themes
            for bundle in bundles[(theme["ticker"], theme["section"])]}


def source_consensus(inputs, reviews, theme_sha256, evidence_sha256):
    parsed = []
    identities = []
    require(isinstance(reviews, (list, tuple)) and len(reviews) == 2, "two Tier B source reviews are required")
    for review in reviews:
        fields(review, "version reviewer session theme_sha256 evidence_sha256 decisions")
        require(review["version"] == "tier-b-source-review-v1" and nonempty(review["reviewer"])
                and nonempty(review["session"]) and review["theme_sha256"] == theme_sha256
                and review["evidence_sha256"] == evidence_sha256 and isinstance(review["decisions"], list),
                "invalid Tier B source review provenance")
        identities.append((review["reviewer"], review["session"]))
        decisions = {}
        for row in review["decisions"]:
            fields(row, "theme_id bundle_id decision reason")
            require(is_digest(row["theme_id"]) and is_digest(row["bundle_id"]) and nonempty(row["decision"])
                    and row["decision"] in SOURCE_REASONS and row["reason"] in SOURCE_REASONS[row["decision"]],
                    "invalid Tier B source-scope decision")
            key = (row["theme_id"], row["bundle_id"])
            require(key in inputs and key not in decisions, "unexpected or duplicate Tier B source-scope identity")
            require(row["bundle_id"] != NO_EVIDENCE or row["decision"] == "source_unclear",
                    "Tier B source decision lacks a bound filing")
            decisions[key] = row
        require(decisions.keys() == inputs, "incomplete Tier B source review")
        parsed.append(decisions)
    require(all(a != b for a, b in zip(*identities)), "Tier B source reviews must be independent")
    rows = []
    for theme, bundle in sorted(inputs):
        first, second = (review[(theme, bundle)] for review in parsed)
        decision = first["decision"]
        if decision != second["decision"] or decision == "mixed":
            decision = "source_unclear"
        rows.append({"theme_id": theme, "bundle_id": bundle, "decision": decision,
                     "reviews": [[row["decision"], row["reason"]] for row in (first, second)]})
    return {"version": "tier-b-source-consensus-v1", "decisions": rows}
