"""Reconciliation, deterministic audit selection and disclosure-safe aggregates."""

from __future__ import annotations

from collections import Counter
from itertools import combinations, product
from statistics import mean

from moat.evals.constants import PUBLIC_DISCLOSURE_MIN_CELL
from moat.evals.reporting import _secondary_suppressed_count

from .contracts import (
    AI_TYPES, CHANNELS, DIAGNOSTIC, RUNS, SECONDARY, THEME_SECTION, fields, identifier, is_digest, nonempty, require,
)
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
            if company in full or row["decision"] == "Unresolved":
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


def _check_human_rows(observed_rows, required, consensus, scope, claim_aliases, previous=()):
    require(isinstance(observed_rows, list), "invalid Tier B human decisions")
    required_by_id = {item["id"]: item for item in required}
    machines = {(key, entry["theme_id"]): entry for key, result in consensus.items()
                for entry in result["decisions"]}
    assignments = {(row["scope_id"], row["claim_id"]) for row in previous if row["claim_id"] is not None}
    checked = {}
    for observed in observed_rows:
        fields(observed, "id decision reason claim_id")
        key = observed["id"]
        require(is_digest(key) and key in required_by_id and key not in checked and nonempty(observed["reason"]),
                "invalid Tier B human audit identity")
        item = required_by_id[key]
        claim = observed["claim_id"]
        decision = observed["decision"]
        if item["kind"] == "match":
            machine = machines[(item["scope_id"], item["theme_id"])]
            actual = machine["decision"]
            choices = MATCH_OUTCOMES
            if decision == "Match":
                aliases = claim_aliases[item["scope_id"]]
                require(is_digest(claim) and claim in aliases, "unknown Tier B human claim alias")
                claim = aliases[claim]
                edge = (item["scope_id"], claim)
                require(edge not in assignments, "invalid Tier B human match assignment")
                assignments.add(edge)
            else:
                require(claim is None, "unassigned Tier B human decision must have a null claim ID")
            agrees = actual == decision and (actual != "Match" or claim == machine["claim_id"])
        else:
            actual = scope[(item["theme_id"], item["scope_id"])]
            choices = tuple(code for code in SOURCE_REASONS if code != "mixed")
            require(claim is None, "Tier B human source decision cannot reference a claim")
            agrees = actual == decision
        require(decision in choices, "invalid Tier B human audit decision")
        checked[key] = {**item, "machine": actual, "human": decision, "agreed": agrees,
                        "reason": observed["reason"], "claim_id": claim}
    require(checked.keys() == required_by_id.keys(), "Tier B human audit is incomplete")
    return [checked[key] for key in sorted(checked)]


def verify_initial_human(record, sample, consensus, scope, sample_sha256, claim_aliases):
    """Validate the initial record and derive the trigger from its frozen decisions."""
    fields(record, "version reviewer session sample_sha256 systematic_defect decisions")
    require(record["version"] == "tier-b-human-review-v1" and record["sample_sha256"] == sample_sha256
            and nonempty(record["reviewer"]) and nonempty(record["session"])
            and type(record["systematic_defect"]) is bool, "invalid Tier B initial human review provenance")
    initial = _check_human_rows(record["decisions"], sample["decisions"], consensus, scope, claim_aliases)
    comparisons = [row["agreed"] for row in initial if row["machine"] not in ("Unresolved", "source_unclear")]
    return initial, record["systematic_defect"] or comparisons.count(False) * 10 > len(comparisons)


def expansion_selection(links, consensus, scope, cohort, seed, initial):
    prior = {row["id"] for row in initial}
    sample = audit_sample(links, consensus, scope, cohort, seed)
    return [row for row in sample["decisions"] if row["category"] == "full_company" and row["id"] not in prior]


def verify_expansion_cohort(expansion, needs_expansion, cohort, human_cohort):
    require(isinstance(expansion, list) and all(isinstance(company, str) for company in expansion)
            and (not expansion or (len(expansion) == 8 and sorted(set(expansion)) == expansion
                                   and set(expansion) <= set(cohort) - set(human_cohort))),
            "invalid Tier B audit expansion cohort")
    require(bool(expansion) == needs_expansion, "Tier B human audit expansion does not follow the frozen rule")


def verify_human_expansion(record, initial_sha256, initial, additions, consensus, scope, claim_aliases):
    fields(record, "version initial_sha256 expansion_cohort decisions")
    require(record["version"] == "tier-b-human-expansion-v1" and record["initial_sha256"] == initial_sha256,
            "Tier B audit expansion does not bind the frozen initial review")
    appended = _check_human_rows(record["decisions"], additions, consensus, scope, claim_aliases, previous=initial)
    decisions = sorted(initial + appended, key=lambda item: item["id"])
    counts = {}
    for kind in ("match", "source_scope"):
        subset = [row for row in decisions if row["kind"] == kind]
        agreed = sum(row["agreed"] for row in subset)
        counts[kind] = {"audited": len(subset), "agreed": agreed, "corrected": len(subset) - agreed,
                        "unresolved": sum(row["human"] in ("Unresolved", "source_unclear") for row in subset)}
    return {"decisions": decisions, "counts": counts, "expanded": bool(record["expansion_cohort"])}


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
        recorded = [item for item in result["decisions"] if item["theme_id"] in labels] if result else []
        decisions = recorded if scored else []
        diagnostic = link["channel"] == DIAGNOSTIC
        row = {
            **{key: link[key] for key in ("company", "run", "channel", "committee_reused", "insufficient_evidence")},
            "abstention": reason,
            "frozen_themes": len(labels),
            "scope_counts": {SCOPE_LABELS[code]: source_counts[code] for code in SCOPE_LABELS},
            "judge_agreement": sum(item["decision"] != "Unresolved" for item in decisions),
            "judge_unresolved": sum(item["decision"] == "Unresolved" for item in decisions),
            "one_sided_unresolved": (sum(item["decision"] == "Unresolved" for item in recorded)
                                     if reason == "abstain_judge_failure" else 0),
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
              "judge_unresolved": sum(row["judge_unresolved"] for row in rows),
              "one_sided_unresolved": sum(row["one_sided_unresolved"] for row in rows),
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


VIEWS = ("full_benchmark", "addressable_10k")
COHORTS = ("overall", "paired")
ENDPOINTS = ("lower", "upper")
VIEW_OUTCOMES = ("matches", "no_matches", "unresolved")
VIEW_COUNTS = ("eligible_themes", "scored_themes", *VIEW_OUTCOMES)
JUDGE_COUNTS = ("judge_agreement", "judge_unresolved")


def _diagnostic_counts(channel):
    keys = ("unmatched_moat_claims", "possible_contradictions", "same_edge_contradictions")
    return (*keys, "insufficient_evidence") if channel in AI_TYPES else keys


def _support(rows, contributes):
    return len({row["company"] for row in rows if contributes(row)})


def _endpoint_support(rows, view, bound):
    scored = [row for row in rows if row[view][bound] is not None]
    return min(_support(scored, lambda row: row[view][bound] > 0),
               _support(scored, lambda row: row[view][bound] < 1))


def _view_cells(rows, summary, view, *, paired):
    cells = {}
    for key in VIEW_COUNTS:
        support = _support(rows, lambda row: row[view][key] > 0)
        if key in VIEW_OUTCOMES:
            support = min(support, _support(rows, lambda row: row[view]["scored_themes"] > row[view][key]))
        if key == "scored_themes" and not paired:
            support = min(support, _support(rows, lambda row: row[view]["eligible_themes"] > row[view][key]))
        cells[key] = (summary[key], support)
    cells["scored_companies"] = (summary["scored_companies"], _support(rows, lambda row: row[view]["lower"] is not None))
    for bound in ENDPOINTS:
        cells[f"macro_{bound}"] = (summary[f"macro_{bound}"], _endpoint_support(rows, view, bound))
    return cells


def _run_cells(rows, summary, channel, *, paired_views=None):
    paired = paired_views is not None
    counts = {"companies": (summary["companies"], _support(rows, lambda row: True))}
    scope_shares = {}
    if not paired:
        scored = _support(rows, lambda row: row["abstention"] is None)
        abstained = _support(rows, lambda row: row["abstention"] is not None)
        counts["abstentions"] = (summary["abstentions"], min(scored, abstained))
        counts["coverage"] = (summary["coverage"], min(scored, abstained))
    counts["frozen_themes"] = (summary["frozen_themes"], _support(rows, lambda row: row["frozen_themes"] > 0))
    for label in SCOPE_LABELS.values():
        support = min(_support(rows, lambda row: row["scope_counts"][label] > 0),
                      _support(rows, lambda row: row["frozen_themes"] > row["scope_counts"][label]))
        counts[label] = (summary["scope_counts"][label], support)
        scope_shares[label] = (summary["scope_shares"][label], support)
    agreement_support = min(_support(rows, lambda row: row["judge_agreement"] > 0),
                            _support(rows, lambda row: row["judge_unresolved"] > 0))
    for key in JUDGE_COUNTS:
        counts[key] = (summary[key], agreement_support)
    if not paired:
        for key in _diagnostic_counts(channel):
            support = min(_support(rows, lambda row: bool(row[key])), _support(rows, lambda row: not row[key]))
            if key == "same_edge_contradictions":
                support = min(support, _support(rows, lambda row: row["possible_contradictions"] > row[key]))
            counts[key] = (summary[key], support)

    result = {"counts": counts, "scope_shares": scope_shares}
    if channel != DIAGNOSTIC:
        for view in VIEWS:
            view_rows = paired_views[view] if paired else rows
            result[view] = _view_cells(view_rows, summary[view], view, paired=paired)
        full_scored = {row["company"] for row in (paired_views["full_benchmark"] if paired else rows)
                       if row["full_benchmark"]["lower"] is not None}
        addressable_scored = {row["company"] for row in (paired_views["addressable_10k"] if paired else rows)
                              if row["addressable_10k"]["lower"] is not None}
        gap = len(full_scored - addressable_scored)
        if gap:
            value, support = result["addressable_10k"]["scored_companies"]
            result["addressable_10k"]["scored_companies"] = (value, min(support, gap))
    return result


def _small_difference(*terms):
    """Test contributor support before publishing counts that can be subtracted."""
    companies = set().union(*(counts for _, counts in terms))
    positive = negative = 0
    for company in companies:
        change = sum(sign * counts.get(company, 0) for sign, counts in terms)
        positive += change > 0
        negative += change < 0
    return min((count for count in (positive, negative) if count), default=0) < PUBLIC_DISCLOSURE_MIN_CELL


def _protected_count_grid(counts, axes, *, fixed_across_runs=()):
    """Check each subtraction and its combinations across the published axes."""
    choices = [((first,), (second,), (first, second)) for first, second in axes]
    for selection in product(*choices):
        if all(len(values) == 1 for values in selection):
            continue  # Direct cells already have their own support checks.
        if len(selection[0]) == 2 and all(
            cell in fixed_across_runs and counts[(RUNS[0], *cell)] == counts[(RUNS[1], *cell)]
            for cell in product(*selection[1:])
        ):
            continue  # The same frozen denominator is published twice.
        terms = [
            ((-1) ** sum(index for index, _ in term), counts[tuple(value for _, value in term)])
            for term in product(*(enumerate(values) for values in selection))
        ]
        if _small_difference(*terms):
            return True
    return False


def _counts_by_company(groups, contribution):
    return {cell: {row["company"]: contribution(row) or 0 for row in rows} for cell, rows in groups.items()}


def _protected_scope_counts(groups, axes):
    for label in SCOPE_LABELS.values():
        scope = _counts_by_company(groups, lambda row: row["scope_counts"][label])
        complement = _counts_by_company(groups, lambda row: row["frozen_themes"] - row["scope_counts"][label])
        if _protected_count_grid(scope, axes) or _protected_count_grid(complement, axes):
            return True
    return False


def _protected_recall_counts(groups, axes, keys):
    for key in keys:
        counts = {cell: {row["company"]: row[cell[2]][key] for row in rows} for cell, rows in groups.items()}
        fixed = ()
        if key == "eligible_themes":
            fixed = {(cohort, "full_benchmark") for cohort in COHORTS}
        elif key == "scored_themes":
            fixed = {("paired", "full_benchmark")}
        if _protected_count_grid(counts, axes, fixed_across_runs=fixed):
            return True
    return False


def _linked_groups(groups_by_channel, channels):
    return {(*cell, channel): rows for channel in channels for cell, rows in groups_by_channel[channel].items()}


def _protected_linked_sections(cohorts_by_channel, recall_by_channel):
    for channels in combinations(cohorts_by_channel, 2):
        first, second = channels
        if THEME_SECTION[first] != THEME_SECTION[second]:
            continue
        if _protected_scope_counts(_linked_groups(cohorts_by_channel, channels), (RUNS, COHORTS, channels)):
            return True
        if all(recall_by_channel[channel] for channel in channels) and _protected_recall_counts(
            _linked_groups(recall_by_channel, channels), (RUNS, COHORTS, VIEWS, channels), VIEW_OUTCOMES,
        ):
            return True
    return False


def _protected_subtractions(cohorts, recall_groups, channel):
    runs = {(run,): cohorts[(run, "overall")] for run in RUNS}
    for key in _diagnostic_counts(channel):
        if _protected_count_grid(_counts_by_company(runs, lambda row: row[key]), (RUNS,)):
            return True

    axes = (RUNS, COHORTS)
    for key in ("frozen_themes", *JUDGE_COUNTS):
        fixed = {(cohort,) for cohort in COHORTS} if key == "frozen_themes" else ()
        if _protected_count_grid(_counts_by_company(cohorts, lambda row: row[key]), axes, fixed_across_runs=fixed):
            return True
    if _protected_scope_counts(cohorts, axes):
        return True
    return bool(recall_groups) and _protected_recall_counts(recall_groups, (RUNS, COHORTS, VIEWS), VIEW_COUNTS)


def _public_section(grouped, section, channel):
    result = {run: _run_cells(grouped[run], section["runs"][run], channel) for run in RUNS}
    union = {row["company"] for rows in grouped.values() for row in rows}
    scored = {run: {row["company"] for row in grouped[run] if row["abstention"] is None} for run in RUNS}
    common = scored["baseline"] & scored["candidate"]
    margins = {"entrants": section["entrants"], "exits": section["exits"],
               "both_scored": len(common), "neither_scored": len(union - set.union(*scored.values()))}
    result["paired_margins"] = {key: (value, min(value, len(union) - value)) for key, value in margins.items()}
    paired = {run: [row for row in grouped[run] if row["company"] in common] for run in RUNS}
    by_view = {run: {} for run in RUNS}
    if channel != DIAGNOSTIC:
        for view in VIEWS:
            eligible = [{row["company"] for row in paired[run] if row[view]["lower"] is not None} for run in RUNS]
            shared = eligible[0] & eligible[1]
            for run in RUNS:
                by_view[run][view] = [row for row in paired[run] if row["company"] in shared]
    result["paired"] = {run: _run_cells(paired[run], section["paired"][run], channel, paired_views=by_view[run])
                        for run in RUNS}
    if channel != DIAGNOSTIC:
        for view in VIEWS:
            left, right = ({row["company"]: row[view] for row in by_view[run][view]} for run in RUNS)
            changes = {}
            for bound in ENDPOINTS:
                changed = sum(left[company][bound] != right[company][bound] for company in left)
                support = min(changed, *(_endpoint_support(by_view[run][view], view, bound) for run in RUNS))
                key = f"macro_{bound}"
                changes[key] = (section["paired_delta"][view][key], support)
            result.setdefault("paired_delta", {})[view] = changes
    cohorts = {(run, cohort): groups[run] for cohort, groups in (("overall", grouped), ("paired", paired)) for run in RUNS}
    recall_groups = {}
    if channel != DIAGNOSTIC:
        recall_groups = {
            (run, cohort, view): cohorts[(run, cohort)] if cohort == "overall" else by_view[run][view]
            for run, cohort, view in product(RUNS, COHORTS, VIEWS)
        }
    return result, cohorts, recall_groups


def _protected_cells(tree):
    return any(_protected_cells(value) if isinstance(value, dict) else value[1] < PUBLIC_DISCLOSURE_MIN_CELL
               for value in tree.values())


def _publish_cells(tree, protected):
    return {key: (_publish_cells(value, protected) if isinstance(value, dict)
                  else _secondary_suppressed_count(value[1]) if protected else value[0])
            for key, value in tree.items()}


def public_report(private, rows):
    """Project allowlisted values under connected suppression."""
    cells = {}
    cohorts_by_channel = {}
    recall_by_channel = {}
    protected_subtraction = False
    for channel in CHANNELS:
        grouped = {run: [row for row in rows if row["channel"] == channel and row["run"] == run] for run in RUNS}
        cells[channel], cohorts, recall_groups = _public_section(
            grouped, private["sections"][channel], channel,
        )
        cohorts_by_channel[channel] = cohorts
        recall_by_channel[channel] = recall_groups
        protected_subtraction |= _protected_subtractions(cohorts, recall_groups, channel)
    protected = (protected_subtraction or _protected_cells(cells)
                 or _protected_linked_sections(cohorts_by_channel, recall_by_channel))
    return {"version": "tier-b-public-v1", "methodology": METHODOLOGY,
            "sections": _publish_cells(cells, protected)}
