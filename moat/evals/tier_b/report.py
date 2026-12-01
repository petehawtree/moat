"""Reconciliation, deterministic audit selection and disclosure-safe aggregates."""

from __future__ import annotations

from collections import Counter
from statistics import mean

from moat.evals.constants import PUBLIC_DISCLOSURE_MIN_CELL
from moat.evals.reporting import _secondary_suppressed_count

from .contracts import CHANNELS, DIAGNOSTIC, RUNS, SECONDARY, fields, identifier, is_digest, nonempty, require
from .judging import _alias
from .reviews import SOURCE_REASONS

SCOPE_LABELS = {
    "available_from_10k": "available_from_10k",
    "not_available_from_10k": "Not available from the 10-K",
    "source_unclear": "source_unclear",
}
MATCH_OUTCOMES = ("Match", "No match", "Unresolved")
METHODOLOGY = {
    "measure": "Tier B measures theme recall. Claim precision and general correctness are unvalidated.",
    "full_benchmark": "Full-benchmark recall includes the information-access disadvantage.",
    "addressable": "10-K-addressable recall is conditional on the frozen source-scope review.",
    "evidence_boundary": "Not available from the 10-K is an evidence-boundary category. Reasoning failures are a separate question.",
    "bounds": "Lower recall credits consensus Matches. Upper recall also credits Unresolved decisions.",
    "unit": "Company-level macro recall is primary. Skipped outputs abstain.",
    "committee": "Committee outputs are reported descriptively. Shared AI content receives one judgment.",
    "validation": "Automated results are recorded as provisional machine-judged theme coverage and human decisions are appended separately.",
}


def audit_sample(links, consensus, scope, audit_cohort, seed):
    """Select privately from unique decisions before computing any aggregate."""
    require(is_digest(seed), "invalid Tier B audit sampling seed")
    full = set(audit_cohort)
    company_by_unit = {}
    scope_companies = {}
    for row in links:
        if row["unit"] is not None:
            company_by_unit[row["unit"]] = row["company"]
        for theme in row["theme_ids"]:
            scope_companies[(theme, row["bundle_id"])] = row["company"]
    required = []
    eligible = []
    for (theme, bundle), company in sorted(scope_companies.items()):
        require((theme, bundle) in scope, "missing Tier B audit source scope")
        if company in full:
            required.append(_sample_item("source_scope", company, theme, bundle, "full_company"))
    for unit, judgment in sorted(consensus.items()):
        company = company_by_unit[unit]
        for row in judgment["decisions"]:
            theme = row["theme_id"]
            if company in full or (judgment["status"] == "scored" and row["decision"] == "Unresolved"):
                category = "full_company" if company in full else "unresolved"
                required.append(_sample_item("match", company, theme, unit, category))
            elif judgment["status"] == "scored":
                eligible.append(_sample_item("match", company, theme, unit, "random_consensus"))
    ranked = sorted(eligible, key=lambda item: _alias(seed, "human_audit", item["id"]))
    sample = required + ranked[: (len(ranked) + 9) // 10]
    return {"version": "tier-b-human-sample-v1", "decisions": sorted(sample, key=lambda item: item["id"])}


def _sample_item(kind, company, theme, scope, category):
    return {"id": identifier([kind, theme, scope]), "kind": kind, "company": company,
            "theme_id": theme, "scope_id": scope, "category": category}


def verify_human(record, sample, expanded_sample, consensus, scope, sample_sha256, *, cohort, human_cohort, claim_aliases):
    """Validate append-only external adjudications and the required expansion."""
    fields(record, "version reviewer session sample_sha256 systematic_defect expansion_cohort decisions")
    require(record["version"] == "tier-b-human-review-v1" and record["sample_sha256"] == sample_sha256
            and nonempty(record["reviewer"]) and nonempty(record["session"])
            and type(record["systematic_defect"]) is bool and isinstance(record["decisions"], list)
            and isinstance(record["expansion_cohort"], list)
            and all(isinstance(item, str) for item in record["expansion_cohort"]),
            "invalid Tier B human adjudication provenance")
    expansion = record["expansion_cohort"]
    require(not expansion or (len(expansion) == 8 and sorted(set(expansion)) == expansion
            and set(expansion) <= set(cohort) - set(human_cohort)), "invalid Tier B audit expansion cohort")
    initial = {item["id"]: item for item in sample["decisions"]}
    additions = {item["id"]: item for item in expanded_sample["decisions"]
                 if item["category"] == "full_company" and item["company"] in expansion}
    required = {**additions, **initial}
    machines = {(key, entry["theme_id"]): entry for key, result in consensus.items()
                for entry in result["decisions"]}
    checked = {}
    comparisons = []
    per_kind = Counter()
    assignments = set()
    for observed in record["decisions"]:
        fields(observed, "id decision reason claim_id")
        key = observed["id"]
        require(is_digest(key) and key in required and key not in checked and nonempty(observed["reason"]),
                "invalid Tier B human audit identity")
        item = required[key]
        kind = item["kind"]
        claim = observed["claim_id"]
        if kind == "match":
            machine = machines[(item["scope_id"], item["theme_id"])]
            actual = machine["decision"]
            choices = MATCH_OUTCOMES
            if observed["decision"] == "Match":
                aliases = claim_aliases[item["scope_id"]]
                require(is_digest(claim) and claim in aliases, "unknown Tier B human claim alias")
                claim = aliases[claim]
                edge = (item["scope_id"], claim)
                require(edge not in assignments, "invalid Tier B human match assignment")
                assignments.add(edge)
            else:
                require(claim is None, "unassigned Tier B human decision must have a null claim ID")
            agrees = actual == observed["decision"] and (actual != "Match" or claim == machine["claim_id"])
            if key in initial and actual != "Unresolved":
                comparisons.append(agrees)
        else:
            actual = scope[(item["theme_id"], item["scope_id"])]
            choices = tuple(code for code in SOURCE_REASONS if code != "mixed")
            require(claim is None, "Tier B human source decision cannot reference a claim")
            agrees = actual == observed["decision"]
            if key in initial and actual != "source_unclear":
                comparisons.append(agrees)
        require(observed["decision"] in choices, "invalid Tier B human audit decision")
        checked[key] = {**item, "machine": actual, "human": observed["decision"],
                        "reason": observed["reason"], "claim_id": claim}
        per_kind[(kind, "audited")] += 1
        per_kind[(kind, "agreed")] += int(agrees)
        per_kind[(kind, "corrected")] += int(not agrees)
        per_kind[(kind, "unresolved")] += int(observed["decision"] in ("Unresolved", "source_unclear"))
    require(checked.keys() == required.keys(), "Tier B human audit is incomplete")
    needs_expansion = record["systematic_defect"] or (comparisons.count(False) * 10 > len(comparisons))
    require(bool(expansion) == needs_expansion, "Tier B human audit expansion does not follow the frozen rule")
    return {"decisions": [checked[key] for key in sorted(checked)],
            "counts": {kind: {key: per_kind[(kind, key)] for key in ("audited", "agreed", "corrected", "unresolved")}
                       for kind in ("match", "source_scope")},
            "expanded": bool(expansion)}


def _bounds(outcomes, denominator, scored):
    matched = outcomes.count("Match")
    unresolved = outcomes.count("Unresolved")
    return {"eligible_themes": denominator, "scored_themes": denominator if scored else 0,
            "matches": matched, "no_matches": outcomes.count("No match"), "unresolved": unresolved,
            "lower": matched / denominator if scored and denominator else None,
            "upper": (matched + unresolved) / denominator if scored and denominator else None}


def company_rows(links, consensus, source_scope):
    rows = []
    for link in links:
        result = consensus.get(link["unit"])
        reason = link["abstention"]
        if result and result["status"] != "scored":
            reason = result["status"]
        labels = {theme: source_scope[(theme, link["bundle_id"])] for theme in link["theme_ids"]}
        source_counts = Counter(labels.values())
        scored = reason is None
        decisions = [item for item in result["decisions"] if item["theme_id"] in labels] if result and scored else []
        diagnostic = link["channel"] == DIAGNOSTIC
        row = {
            **{key: link[key] for key in ("company", "run", "channel", "committee_reused", "insufficient_evidence")},
            "abstention": reason,
            "frozen_themes": len(labels),
            "scope_counts": {SCOPE_LABELS[code]: source_counts[code] for code in SCOPE_LABELS},
            "judge_agreement": sum(item["decision"] != "Unresolved" for item in decisions),
            "unmatched_moat_claims": len(result["unmatched_claim_ids"]) if result and scored else None,
            "possible_contradictions": sum(bool(item["contradictions"]) for item in decisions),
            "same_edge_contradictions": sum(len(set(item["contradictions"])) == 1 and len(item["contradictions"]) == 2
                                            for item in decisions),
        }
        if not diagnostic:
            addressable = [item["decision"] for item in decisions if labels[item["theme_id"]] == "available_from_10k"]
            row["full_benchmark"] = _bounds([item["decision"] for item in decisions], len(labels), scored)
            row["addressable_10k"] = _bounds(addressable, source_counts["available_from_10k"], scored)
        rows.append(row)
    return rows


def _aggregate(rows):
    scope = {label: sum(row["scope_counts"][label] for row in rows) for label in SCOPE_LABELS.values()}
    total = sum(scope.values())
    scored_companies = sum(row["abstention"] is None for row in rows)
    result = {"companies": len(rows), "abstentions": len(rows) - scored_companies,
              "coverage": scored_companies / len(rows) if rows else None,
              "judge_agreement": sum(row["judge_agreement"] for row in rows),
              "frozen_themes": total, "scope_counts": scope,
              "scope_shares": {label: count / total if total else None for label, count in scope.items()},
              "unmatched_moat_claims": sum(row["unmatched_moat_claims"] or 0 for row in rows),
              "insufficient_evidence": sum(row["insufficient_evidence"] for row in rows),
              "possible_contradictions": sum(row["possible_contradictions"] for row in rows),
              "same_edge_contradictions": sum(row["same_edge_contradictions"] for row in rows),
              "reused_committee_packets": sum(row["committee_reused"] is True for row in rows)}
    for view in ("full_benchmark", "addressable_10k"):
        bounds = [row[view] for row in rows if view in row]
        scored = [bound for bound in bounds if bound["lower"] is not None]
        result[view] = {
            "scored_companies": len(scored),
            **{key: sum(row[key] for row in bounds) for key in
               ("eligible_themes", "scored_themes", "matches", "no_matches", "unresolved")},
            "macro_lower": mean(row["lower"] for row in scored) if scored else None,
            "macro_upper": mean(row["upper"] for row in scored) if scored else None,
        }
    return result


def aggregate(rows, exclusions):
    views = {}
    for channel in CHANNELS:
        grouped = {run: [row for row in rows if row["run"] == run and row["channel"] == channel] for run in RUNS}
        scored = {run: {row["company"] for row in grouped[run] if row["abstention"] is None} for run in RUNS}
        paired = scored["baseline"] & scored["candidate"]
        paired_runs = {run: _aggregate([row for row in grouped[run] if row["company"] in paired]) for run in RUNS}
        paired_delta = {}
        if channel != DIAGNOSTIC:
            addressable = [
                {row["company"] for row in grouped[run] if row["addressable_10k"]["lower"] is not None}
                for run in RUNS
            ]
            common = addressable[0] & addressable[1]
            for run in RUNS:
                paired_runs[run]["addressable_10k"] = _aggregate(
                    [row for row in grouped[run] if row["company"] in common]
                )["addressable_10k"]
            for view in ("full_benchmark", "addressable_10k"):
                paired_delta[view] = {}
                for endpoint in ("macro_lower", "macro_upper"):
                    baseline, candidate = (paired_runs[run][view][endpoint] for run in RUNS)
                    paired_delta[view][endpoint] = candidate - baseline if baseline is not None else None
        views[channel] = {"classification": "diagnostic" if channel == DIAGNOSTIC else
                          "secondary" if channel in SECONDARY else "primary",
                          "runs": {run: _aggregate(grouped[run]) for run in RUNS},
                          "paired": paired_runs, "paired_delta": paired_delta,
                          "entrants": len(scored["candidate"] - scored["baseline"]),
                          "exits": len(scored["baseline"] - scored["candidate"])}
    return {"version": "tier-b-report-v1", "methodology": METHODOLOGY,
            "quantitative_only_exclusions": len(exclusions), "sections": views}


def _endpoint_support(rows, view, bound):
    # An endpoint and its complement both need company-level support.
    values = [row[view][bound] for row in rows if view in row and row[view][bound] is not None]
    return min(sum(value > 0 for value in values), sum(value < 1 for value in values))


def public_report(private, rows):
    """Project only allowlisted cells. Protect linked counts and both recall views."""
    proposed = {}
    counts = {}
    for channel in CHANNELS:
        for run in RUNS:
            group = [row for row in rows if row["channel"] == channel and row["run"] == run]
            metrics = private["sections"][channel]["runs"][run]
            for category in SCOPE_LABELS.values():
                supporting = sum(row["scope_counts"][category] > 0 for row in group)
                support = min(supporting, len(group) - supporting)
                counts[(channel, run, category)] = (metrics["scope_counts"][category], support)
            for count in ("unmatched_moat_claims", "insufficient_evidence", "possible_contradictions",
                          "same_edge_contradictions"):
                supporting = sum(bool(row[count]) for row in group)
                counts[(channel, run, count)] = (metrics[count], min(supporting, len(group) - supporting))
            if channel == DIAGNOSTIC:
                continue
            for view in ("full_benchmark", "addressable_10k"):
                for bound in ("lower", "upper"):
                    proposed[(channel, run, view, bound)] = (
                        metrics[view][f"macro_{bound}"], _endpoint_support(group, view, bound),
                    )
    # All numeric cells share the frozen cohort or a linked denominator.
    # A protected cell withholds the numeric family across runs and channels.
    protected = any(support < PUBLIC_DISCLOSURE_MIN_CELL
                    for _, support in (*proposed.values(), *counts.values()))
    result = {}
    for (channel, run, view, bound), (value, support) in proposed.items():
        cell = _secondary_suppressed_count(support) if protected else value
        result.setdefault(channel, {}).setdefault(run, {}).setdefault(view, {})[f"macro_{bound}"] = cell
    for (channel, run, name), (value, support) in counts.items():
        cell = _secondary_suppressed_count(support) if protected else value
        result.setdefault(channel, {}).setdefault(run, {}).setdefault("counts", {})[name] = cell
    return {"version": "tier-b-public-v1", "methodology": METHODOLOGY, "sections": result}
