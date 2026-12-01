"""Inventory and selected theme projection. Atomicity decisions are external."""

from __future__ import annotations

import hashlib
from pathlib import Path

from moat.evals.benchmark import canonical_ticker

from .contracts import TierBError, THEME_SECTION, decode_json, fields, identifier, is_digest, nonempty, read_bytes, require

VERSION = "tier-b-input-selection-v1"
NARRATIVE = {
    "moat": "derived_labels.moat.reasoning_summary",
    "management": "derived_labels.capital_allocation.summary",
    "bear": "derived_labels.bears",
    "bull": "derived_labels.bulls",
    "risk": "derived_labels.risks",
}
PROFILE = {
    "version": VERSION,
    "approval_status": "pending_owner_approval",
    "narrative": NARRATIVE,
    "separate_moat_source_metric": "derived_labels.moat.assigned_sources",
    "contradictions_only": "derived_labels.moat.explicitly_ruled_out",
    "exclude_from_positive_recall": "derived_labels.moat.mentioned_but_not_assigned",
    "run_sets": ["baseline", "candidate"],
}

ROOT = set("ticker company_name provenance captured_values fve_assumptions derived_labels scoring tier_c_crosschecks".split())
ROOT_OPTIONAL = {"_note", "_derived_labels_note", "analyst_notes", "analyst_note"}
MOAT = {"rating", "assigned_sources", "reasoning_summary"}
MOAT_OPTIONAL = set(
    "_source_note mentioned_but_not_assigned explicitly_ruled_out explicit_moat_test "
    "primary_source industry_cap company_specific_vs_template why_not_wide "
    "segment_differentiated_switching_costs sector_template_warning".split()
)
CAPITAL = {"rating", "components", "summary", "leadership_transition"}
CAPITAL_OPTIONAL = {"_note", "_tension", "_governance_note"}


def ticker(value) -> str:
    require(nonempty(value), "invalid Tier B company identifier")
    return canonical_ticker(value)


def cohort_file(raw: bytes, expected_count: int) -> tuple[str, ...]:
    try:
        result = tuple(raw.decode("utf-8").splitlines())
    except UnicodeError:
        raise TierBError("invalid Tier B cohort encoding") from None
    require(len(result) == expected_count and tuple(sorted(set(result))) == result,
            "invalid Tier B cohort cardinality or order")
    require(all(ticker(value) == value for value in result) and raw == ("\n".join(result) + "\n").encode(),
            "Tier B cohort must use canonical tickers and LF")
    return result


def _shape(value, required, optional):
    require(isinstance(value, dict) and required <= value.keys() <= required | optional,
            "unrecognized Tier B record shape")


def normalize_record(record: dict) -> dict:
    """Normalize only audited aliases and preserve unselected fields in memory."""
    _shape(record, ROOT, ROOT_OPTIONAL)
    normalized = {**record, "ticker": ticker(record["ticker"])}
    require(nonempty(record["company_name"]) and all(isinstance(record[key], dict) for key in
            ("provenance", "captured_values", "fve_assumptions", "scoring", "tier_c_crosschecks")),
            "invalid Tier B source record types")
    require("analyst_note" not in record or "analyst_notes" not in record,
            "ambiguous Tier B analyst-note variants")
    if "analyst_note" in record:
        require(isinstance(record["analyst_note"], dict), "invalid Tier B analyst-note shape")
        normalized["analyst_notes"] = [normalized.pop("analyst_note")]
    if "analyst_notes" in normalized:
        require(isinstance(normalized["analyst_notes"], list)
                and all(isinstance(note, dict) for note in normalized["analyst_notes"]),
                "invalid Tier B analyst notes")
    scoring = dict(record["scoring"])
    require(not {"status", "_status"} <= scoring.keys(), "ambiguous Tier B scoring status variants")
    if "_status" in scoring:
        scoring["status"] = scoring.pop("_status")
    normalized["scoring"] = scoring
    labels = record["derived_labels"]
    if labels is None:
        return normalized
    fields(labels, "moat capital_allocation bears bulls risks", "unrecognized Tier B derived-label shape")
    _shape(labels["moat"], MOAT, MOAT_OPTIONAL)
    _shape(labels["capital_allocation"], CAPITAL, CAPITAL_OPTIONAL)
    return normalized


def inventory(directory: Path, cohort: tuple[str, ...], exclusions: tuple[str, ...]):
    require(len(cohort) == 24 and len(exclusions) == 2 and not set(cohort) & set(exclusions),
            "invalid Tier B inventory cohort split")
    records = {}
    rows = {}
    try:
        files = sorted(directory.glob("*.json"))
    except OSError:
        raise TierBError("Tier B source directory is unreadable") from None
    require(len(files) == 26, "unexpected number of Tier B source records")
    for path in files:
        require(path.is_file() and not path.is_symlink(), "invalid Tier B source-record path")
        raw = read_bytes(path)
        record = normalize_record(decode_json(raw))
        company = record["ticker"]
        require(company not in records and company in set(cohort) | set(exclusions),
                "duplicate or unexpected Tier B company")
        covered = company in cohort
        require((record["derived_labels"] is not None) == covered,
                "Tier B record structure disagrees with frozen cohort")
        records[company] = record
        rows[company] = {"ticker": company, "filename": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
                         "coverage": "analyst" if covered else "quantitative_only"}
    require(records.keys() == set(cohort) | set(exclusions), "Tier B source records do not cover the cohort")
    return {"version": VERSION, "records": [rows[key] for key in sorted(rows)]}, records


def _theme(company, section, key, text) -> dict:
    require(nonempty(text), "invalid Tier B theme text")
    return {"id": identifier([VERSION, company, section, key]), "parent_id": None,
            "ticker": company, "section": section, "text": text.strip()}


def extract_themes(records: dict, cohort: tuple[str, ...]) -> list[dict]:
    themes = []
    for company in cohort:
        labels = records[company]["derived_labels"]
        for section, location in NARRATIVE.items():
            items = labels
            for key in location.split(".")[1:]:
                items = items[key]
            require(isinstance(items, list), "invalid Tier B theme list")
            for item in items:
                fields(item, "id label theme", "invalid Tier B theme shape")
                require(nonempty(item["id"]) and nonempty(item["label"]), "invalid Tier B source theme identifier")
                themes.append(_theme(company, section, item["id"], item["theme"]))
        for section, key in (("moat_sources", "assigned_sources"), ("moat_contradictions", "explicitly_ruled_out")):
            items = labels["moat"].get(key, [])
            require(isinstance(items, list), "invalid Tier B moat-source list")
            for item in items:
                require(nonempty(item), "invalid Tier B moat-source text")
                text = item if key == "assigned_sources" else f"Ruled-out source of economic moat: {item}"
                themes.append(_theme(company, section, item, text))
    validate_themes(themes, cohort)
    return sorted(themes, key=lambda theme: theme["id"])


def validate_themes(themes, cohort) -> None:
    require(isinstance(themes, list), "invalid Tier B theme list")
    seen = set()
    for theme in themes:
        fields(theme, "id parent_id ticker section text")
        require(is_digest(theme["id"]) and theme["id"] not in seen and nonempty(theme["text"])
                and theme["ticker"] in cohort and theme["section"] in tuple(THEME_SECTION.values())
                and (theme["parent_id"] is None or is_digest(theme["parent_id"])),
                "invalid Tier B theme identity")
        seen.add(theme["id"])


def freeze_themes(parents: list[dict], log: dict, source_sha256: str) -> list[dict]:
    """Apply the external, append-only audit. Each parent is accounted for."""
    fields(log, "version source_sha256 auditor session entries")
    require(log["version"] == "tier-b-atomicity-v1" and log["source_sha256"] == source_sha256
            and nonempty(log["auditor"]) and nonempty(log["session"]) and isinstance(log["entries"], list),
            "invalid Tier B atomicity provenance")
    by_id = {theme["id"]: theme for theme in parents}
    remaining = set(by_id)
    frozen = []
    for entry in log["entries"]:
        fields(entry, "parent_id action children reason")
        require(is_digest(entry["parent_id"]) and entry["parent_id"] in remaining and nonempty(entry["reason"])
                and isinstance(entry["children"], list), "invalid Tier B atomicity entry")
        remaining.remove(entry["parent_id"])
        parent = by_id[entry["parent_id"]]
        if entry["action"] == "keep":
            require(not entry["children"], "unchanged theme cannot have children")
            frozen.append(parent)
        else:
            require(entry["action"] == "split" and len(entry["children"]) >= 2
                    and all(nonempty(text) for text in entry["children"]),
                    "invalid Tier B theme split")
            children = [text.strip() for text in entry["children"]]
            require(len(set(children)) == len(children), "duplicate Tier B theme split text")
            for position, text in enumerate(children, 1):
                frozen.append({**parent, "id": identifier(["tier-b-atomicity-v1", parent["id"], position]),
                               "parent_id": parent["id"], "text": text})
    require(not remaining, "Tier B atomicity audit is incomplete")
    return sorted(frozen, key=lambda theme: theme["id"])
