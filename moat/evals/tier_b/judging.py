"""Blinded exchange, strict output validation and a replayable retry ledger."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from .contracts import RETRY_POLICY, RUBRIC_VERSION, SECTIONS, TierBError, decode_json, digest, fields, is_digest, nonempty, require
from .evidence import timestamp

REASONS = {
    "Match": ("same_material_proposition", "equivalent_wording", "same_mechanism_and_direction"),
    "No match": ("topic_overlap_only", "different_proposition", "missing_material_mechanism",
                 "missing_material_direction_or_qualifier", "contradicts_benchmark_theme", "no_candidate_claim"),
    "Unclear": ("benchmark_theme_ambiguous", "moat_claim_ambiguous", "relationship_ambiguous"),
}
CONTRADICTION = "contradicts_benchmark_theme"
_ID = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
OUTPUT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["decisions", "unmatched_claim_ids"],
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["theme_id", "claim_id", "decision", "reason"],
                "properties": {
                    "theme_id": _ID,
                    "claim_id": {"anyOf": [_ID, {"type": "null"}]},
                    "decision": {"enum": list(REASONS)},
                    "reason": {"enum": [reason for reasons in REASONS.values() for reason in reasons]},
                },
                "oneOf": [
                    {"properties": {"decision": {"const": decision}, "reason": {"enum": list(codes)},
                                    "claim_id": _ID if decision == "Match" else {"type": "null"}}}
                    for decision, codes in (
                        ("Match", REASONS["Match"]), ("Unclear", REASONS["Unclear"]),
                        ("No match", tuple(code for code in REASONS["No match"] if code != CONTRADICTION)),
                    )
                ] + [{"properties": {"decision": {"const": "No match"}, "reason": {"const": CONTRADICTION},
                                     "claim_id": _ID}}],
            },
        },
        "unmatched_claim_ids": {"type": "array", "items": _ID, "uniqueItems": True},
    },
}


def _alias(seed: str, *parts: str) -> str:
    return hmac.new(bytes.fromhex(seed), digest(parts).encode("ascii"), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class PacketBinding:
    unit_id: str
    theme_ids: dict[str, str]
    claim_ids: dict[str, str]


def _blind_rows(rows, seed, unit_id, kind):
    ordered = sorted(rows, key=lambda row: _alias(seed, unit_id, kind, "order", row["id"]))
    projected = [{"id": _alias(seed, unit_id, kind, "id", row["id"]), "text": row["text"]} for row in ordered]
    aliases = {visible["id"]: original["id"] for visible, original in zip(projected, ordered)}
    require(len(aliases) == len(rows), "duplicate identifier in blinded Tier B packet")
    return projected, aliases


def blind_exchange(units: dict, seed: str) -> tuple[list[dict], dict[str, PacketBinding]]:
    """Each judge receives one packet at a time, in a different keyed order."""
    require(is_digest(seed), "malformed Tier B shuffle seed")
    out = []
    crosswalk = {}
    for key in sorted(units, key=lambda item: _alias(seed, "packet_order", item)):
        unit = units[key]
        themes, theme_ids = _blind_rows(unit["themes"], seed, key, "theme")
        claims, claim_ids = _blind_rows(unit["claims"], seed, key, "claim")
        packet = {
            "rubric_version": RUBRIC_VERSION,
            "company_alias": _alias(seed, "company", unit["company"]),
            "run_alias": _alias(seed, "input", key),
            "section": SECTIONS.get(unit["channel"], unit["channel"]),
            "themes": themes,
            "claims": claims,
            "output_schema": OUTPUT_SCHEMA,
        }
        packet_sha256 = digest(packet)
        require(packet_sha256 not in crosswalk, "duplicate blinded Tier B packet")
        crosswalk[packet_sha256] = PacketBinding(key, theme_ids, claim_ids)
        out.append(packet)
    return out, crosswalk


def validate_output(output, packet):
    fields(output, "decisions unmatched_claim_ids")
    require(isinstance(output["decisions"], list) and isinstance(output["unmatched_claim_ids"], list),
            "invalid Tier B judge result arrays")
    themes = {theme["id"] for theme in packet["themes"]}
    claims = {claim["id"] for claim in packet["claims"]}
    seen = set()
    assigned = set()
    for result in output["decisions"]:
        fields(result, "theme_id claim_id decision reason")
        theme, claim = result["theme_id"], result["claim_id"]
        decision, reason = result["decision"], result["reason"]
        require(is_digest(theme) and theme in themes and theme not in seen,
                "unknown or duplicate Tier B judge theme ID")
        require(nonempty(decision) and decision in REASONS and reason in REASONS[decision],
                "invalid Tier B judge decision and reason combination")
        if decision == "Match" or reason == CONTRADICTION:
            require(is_digest(claim) and claim in claims, "unknown Tier B judge claim ID")
        else:
            require(claim is None, "unassigned Tier B decision must have a null claim ID")
        if decision == "Match":
            require(claim not in assigned, "duplicate Tier B match assignment")
            assigned.add(claim)
        seen.add(theme)
    unmatched = output["unmatched_claim_ids"]
    require(all(is_digest(claim) for claim in unmatched) and len(set(unmatched)) == len(unmatched)
            and set(unmatched) == claims - assigned and seen == themes, "incomplete Tier B judge assignment")
    return output


def _check_attempts(attempts, packet, judge, configuration):
    require(isinstance(attempts, list) and 1 <= len(attempts) <= RETRY_POLICY["maximum_attempts"],
            "invalid Tier B attempt count")
    valid = None
    metadata = []
    previous = None
    for position, attempt in enumerate(attempts, 1):
        fields(attempt, "attempt timestamp model runtime prompt_sha256 packet_sha256 outcome response request_id")
        require(valid is None and type(attempt["attempt"]) is int and attempt["attempt"] == position
                and attempt["model"] == judge["model"] and attempt["runtime"] == judge["runtime"]
                and attempt["prompt_sha256"] == configuration["prompt"]["sha256"]
                and attempt["packet_sha256"] == digest(packet)
                and nonempty(attempt["request_id"])
                and all(entry["request_id"] != attempt["request_id"] for entry in metadata),
                "invalid Tier B retry provenance")
        current = timestamp(attempt["timestamp"])
        require(previous is None or current >= previous, "Tier B attempt timestamps are out of order")
        previous = current
        response = attempt["response"]
        if attempt["outcome"] == "transport_failure":
            require(response is None, "Tier B transport failure contains a response")
            response_hash = None
        else:
            require(isinstance(response, str), "Tier B attempt response is missing")
            try:
                raw = response.encode("utf-8")
            except UnicodeError:
                raise TierBError("invalid Tier B response encoding") from None
            response_hash = hashlib.sha256(raw).hexdigest()
            try:
                valid = validate_output(decode_json(raw), packet)
                outcome = "valid"
            except TierBError:
                outcome = "schema_invalid"
            require(attempt["outcome"] == outcome, "incorrect Tier B attempt outcome")
        metadata.append({**{key: value for key, value in attempt.items() if key != "response"},
                         "response_sha256": response_hash})
    require(valid is not None or len(attempts) == RETRY_POLICY["maximum_attempts"],
            "Tier B execution has a retry remaining")
    return valid, metadata


def import_judge(review, packets, crosswalk, configuration, judge_slot):
    """Verify an external judge session and preserve every terminal attempt."""
    fields(review, "version judge_slot session model runtime exchange_sha256 entries")
    judge = configuration["sessions"][judge_slot]
    require(review["version"] == "tier-b-judge-receipts-v1" and review["judge_slot"] == judge_slot
            and all(review[key] == judge[key] for key in ("session", "model", "runtime"))
            and review["exchange_sha256"] == digest(packets)
            and isinstance(review["entries"], list) and len(review["entries"]) == len(packets),
            "Tier B judge provenance does not match manifest")
    results = {}
    requests = set()
    for entry, packet in zip(review["entries"], packets, strict=True):
        fields(entry, "packet_sha256 attempts")
        key = digest(packet)
        require(entry["packet_sha256"] == key and key in crosswalk and crosswalk[key].unit_id not in results,
                "Tier B receipts are outside the bound exchange order")
        binding = crosswalk[key]
        valid, metadata = _check_attempts(entry["attempts"], packet, judge, configuration)
        for attempt in metadata:
            request = attempt["request_id"]
            require(request not in requests, "duplicate Tier B judge request ID")
            requests.add(request)
        if valid is not None:
            # Only validated wire IDs can reach the private stable-ID crosswalk.
            valid = {
                "decisions": [
                    {**row, "theme_id": binding.theme_ids[row["theme_id"]],
                     "claim_id": binding.claim_ids[row["claim_id"]] if row["claim_id"] is not None else None}
                    for row in valid["decisions"]
                ],
                "unmatched_claim_ids": [binding.claim_ids[alias] for alias in valid["unmatched_claim_ids"]],
            }
        results[binding.unit_id] = {"decision": valid, "attempts": metadata}
    require(results.keys() == {binding.unit_id for binding in crosswalk.values()}, "Tier B judge receipts omit packets")
    return results


def reconcile(first, second):
    """Keep the original pair of judgments and produce conservative machine decisions."""
    require(first.keys() == second.keys(), "Tier B judges did not receive the same units")
    result = {}
    for key in sorted(first):
        a, b = first[key]["decision"], second[key]["decision"]
        if a is None or b is None:
            existing = a or b
            decisions = [] if existing is None else [
                {"theme_id": row["theme_id"], "decision": "Unresolved", "claim_id": None, "contradictions": [],
                 "judge_decisions": [row, None] if a else [None, row]}
                for row in sorted(existing["decisions"], key=lambda item: item["theme_id"])
            ]
            result[key] = {"status": "abstain_judge_failure", "decisions": decisions, "unmatched_claim_ids": []}
            continue
        other = {row["theme_id"]: row for row in b["decisions"]}
        decisions = []
        matched = set()
        for left in sorted(a["decisions"], key=lambda row: row["theme_id"]):
            right = other[left["theme_id"]]
            pair = (left["decision"], right["decision"])
            claim = None
            if pair == ("Match", "Match") and left["claim_id"] == right["claim_id"]:
                decision, claim = "Match", left["claim_id"]
                matched.add(claim)
            elif pair == ("No match", "No match"):
                decision = "No match"
            else:
                decision = "Unresolved"
            contradictions = [row["claim_id"] for row in (left, right) if row["reason"] == CONTRADICTION]
            decisions.append({"theme_id": left["theme_id"], "decision": decision, "claim_id": claim,
                              "contradictions": contradictions, "judge_decisions": [left, right]})
        claims = set(a["unmatched_claim_ids"]) | {row["claim_id"] for row in a["decisions"] if row["decision"] == "Match"}
        result[key] = {"status": "scored", "decisions": decisions, "unmatched_claim_ids": sorted(claims - matched)}
    return result
