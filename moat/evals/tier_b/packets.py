"""Production-side statements and private packet lineage."""

from __future__ import annotations

import re

from moat.committee.parser import extract_statements

from .contracts import AI_TYPES, CHANNELS, PERSONAS, RUNS, fields, digest, identifier, is_digest, nonempty, require

SEGMENTATION_VERSION = "tier-b-thesis-segments-v1"
_REFS = re.compile(r"\[\s*refs\s*:[^\]]*\]", re.I)
_CONTROL = re.compile(
    r"(?im)(?:^\s*(?:#{1,6}\s*|\*\*)?(?:VERDICT|SCORES?|STATEMENTS|SEVERITY|STATUS)(?:\*\*)?\s*(?:[:=]|$)"
    r"|\boverall[ _]score\s*[:=]|\b(?:committee[ _]status|bear[ _]case[ _]severity|ai_conclusion|"
    r"captured_values|raw_persona_response)\b|\b(?:moat|star|capital allocation) rating\s*[:=]"
    r"|^\s*[A-Z_]+_SCORE\s*:|\b\d+(?:\.\d+)?/100\s*[—–-])"
)
_PATH = re.compile(
    r"(?i)(?:[a-z]:[\\/]|file://|(?<!\w)(?:~|\.{1,2})?/)(?:[\w.-]+[\\/])+[\w.-]+"
    r"|(?<!\w)(?:~[/\\]|/(?:users|home|private|tmp|var)/)"
)
_CORPORATE_SUFFIX = re.compile(r"(?i)(?:[ ,]+(?:incorporated|inc\.?|corporation|corp\.?|limited|ltd\.?|plc|llc|co\.?))+$")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|vs|approx|Inc|Corp|Ltd|Co|e\.g|i\.e)|(?:\b[A-Za-z]\.)+[A-Za-z])\.$", re.I)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])[ \t]+(?=[\"“‘'(]*[A-Z0-9])")


def redactions(names: dict[str, list[str]]) -> tuple[tuple[str, re.Pattern], ...]:
    patterns = []
    for company, values in sorted(names.items()):
        for value in sorted(set(values), key=lambda name: (-len(name), name)):
            for variant in dict.fromkeys((value, _CORPORATE_SUFFIX.sub("", value).strip())):
                if len(variant) > 2:
                    patterns.append((company, re.compile(r"(?<!\w)" + re.escape(variant) + r"(?!\w)", re.I)))
        symbols = {company, company.replace("-", ".")}
        for variant in sorted(symbols):
            patterns.append((company, re.compile(r"(?<!\w)" + re.escape(variant) + r"(?!\w)")))
    return tuple(patterns)


def blind_text(text: str, company: str, patterns) -> str:
    require(nonempty(text), "empty Tier B packet text")
    sanitized = _REFS.sub("", text).strip()
    require(not _CONTROL.search(sanitized) and not _PATH.search(sanitized)
            and "[refs:" not in sanitized.lower(), "restricted metadata in Tier B packet text")
    for owner, pattern in patterns:
        sanitized = pattern.sub("[company]" if owner == company else "[other company]", sanitized)
    require(nonempty(sanitized), "empty Tier B packet text after projection")
    return " ".join(sanitized.split())


def split_thesis(text: str) -> list[str]:
    """Split lines, then sentence punctuation before a capital or digit."""
    if not nonempty(text):
        return []
    text = _REFS.sub("", text)
    require(not _CONTROL.search(text), "restricted metadata in Tier B investment thesis")
    statements = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip()
        if not line:
            continue
        start = 0
        for boundary in _SENTENCE_BOUNDARY.finditer(line):
            clause = line[start:boundary.start()]
            if _ABBREVIATION.search(clause):
                continue
            statements.append(clause)
            start = boundary.end()
        statements.append(line[start:])
    return statements


def _claims(conn, company, analysis_type, lineage, canonical, patterns):
    scope = (lineage["claims_run_id"], company, analysis_type)
    rows = conn.execute(
        "SELECT claim_id, claim_order, claim_text, assertion_status FROM analysis_claims "
        "WHERE run_id = ? AND ticker = ? AND analysis_type = ? ORDER BY claim_order",
        scope,
    ).fetchall()
    documents = {(doc["accession_number"], doc["section_id"], doc["norm_version"], doc["doc_sha256"])
                 for doc in lineage["documents"]}
    require(rows and len({row["claim_order"] for row in rows}) == len(rows), "invalid Tier B claim order")
    assembled = []
    projected = []
    insufficient = 0
    for row in rows:
        status = row["assertion_status"]
        require(status in ("asserted", "insufficient_evidence") and nonempty(row["claim_text"])
                and type(row["claim_order"]) is int and row["claim_order"] > 0, "invalid Tier B claim row")
        if status == "asserted":
            anchors = conn.execute(
                "SELECT accession_number, section_id, norm_version, doc_sha256 FROM citations WHERE claim_id = ?",
                (row["claim_id"],),
            ).fetchall()
            require(anchors and all(tuple(anchor) in documents for anchor in anchors), "unbound Tier B claim citation")
            projected.append({"text": blind_text(row["claim_text"], canonical, patterns),
                              "order": row["claim_order"], "source_claim_id": row["claim_id"]})
            assembled.append(f"CLAIM: {row['claim_text']}")
        else:
            insufficient += 1
            assembled.append(f"INSUFFICIENT EVIDENCE: {row['claim_text']}")
    content = "\n".join(assembled).strip()
    for run_id in lineage["reuse_chain"]:
        row = conn.execute(
            "SELECT content FROM ai_analysis WHERE run_id = ? AND ticker = ? AND analysis_type = ?",
            (run_id, company, analysis_type),
        ).fetchone()
        require(row is not None and row["content"] == content, "Tier B AI content differs from resolved claims")
    content_hash = digest(["tier-b-ai-content-v1", content])
    output = []
    for claim in projected:
        output.append({"id": identifier([canonical, analysis_type, content_hash, claim["order"]]),
                       "text": claim["text"], "source_claim_id": claim["source_claim_id"]})
    return content_hash, output, insufficient


def _statements(conn, company, canonical, lineage, patterns):
    fields = "bear_analyst_view, quality_analyst_view, investment_thesis"
    outputs = []
    for run_id in lineage["reuse_chain"]:
        row = conn.execute(f"SELECT {fields} FROM committee_verdicts WHERE run_id = ? AND ticker = ?",
                           (run_id, company)).fetchone()
        require(row is not None, "missing Tier B committee text lineage")
        outputs.append(tuple(row))
    require(all(row == outputs[0] for row in outputs), "reused Tier B committee output differs from its source")
    bear, quality, thesis = outputs[0]
    statements = {
        "bear": [statement.text for statement in extract_statements(bear or "")],
        "management_quality": [statement.text for statement in extract_statements(quality or "")],
        "bull_thesis": split_thesis(thesis),
    }
    result = {}
    for channel, group in statements.items():
        claims = []
        for position, text in enumerate(group, 1):
            claims.append({"id": identifier([SEGMENTATION_VERSION, canonical, lineage["run_id"], channel, position,
                                             digest(text)]),
                           "text": blind_text(text, canonical, patterns)})
        result[channel] = claims
    return result


def build_packets(conn, evidence: dict, patterns) -> dict:
    """Build one run's private packets without reading benchmark theme files."""
    result = {}
    for company, row in sorted(evidence["companies"].items()):
        sections = {}
        ai_inputs = {}
        for channel, analysis_type in AI_TYPES.items():
            lineage = row["analysis"][analysis_type]
            if analysis_type not in ai_inputs:
                if "abstention" in lineage:
                    ai_inputs[analysis_type] = lineage
                else:
                    content_hash, claims, insufficient = _claims(
                        conn, row["database_ticker"], analysis_type, lineage, company, patterns,
                    )
                    ai_inputs[analysis_type] = {"content_sha256": content_hash, "claims": claims,
                                                "insufficient_evidence": insufficient, "lineage": lineage}
            sections[channel] = {**ai_inputs[analysis_type], "bundle_id": row["bundles"][channel]}
        lineage = row["committee"]
        statements = {} if "abstention" in lineage else _statements(conn, row["database_ticker"], company, lineage, patterns)
        for channel in PERSONAS:
            claims = statements.get(channel, [])
            sections[channel] = {"bundle_id": row["bundles"][channel]}
            if claims:
                sections[channel].update({"claims": claims, "lineage": lineage,
                                          "content_sha256": digest([claim["text"] for claim in claims])})
            else:
                sections[channel]["abstention"] = lineage.get("abstention", "missing_statement_text")
        result[company] = sections
    return {"version": "tier-b-packets-v1", "segmentation": SEGMENTATION_VERSION,
            "runs": evidence["runs"], "companies": result}


def validate_packets(packets, evidence, cohort):
    fields(packets, "version segmentation runs companies")
    require(packets["version"] == "tier-b-packets-v1" and packets["segmentation"] == SEGMENTATION_VERSION
            and packets["runs"] == evidence["runs"], "invalid Tier B packet provenance")
    fields(packets["companies"], " ".join(cohort))
    for company in cohort:
        channels = fields(packets["companies"][company], " ".join(CHANNELS))
        company_evidence = evidence["companies"][company]
        for channel, packet in channels.items():
            is_ai = channel in AI_TYPES
            expected = (company_evidence["analysis"][AI_TYPES[channel]] if is_ai else company_evidence["committee"])
            require(isinstance(packet, dict), "invalid Tier B packet")
            if "abstention" in packet:
                fields(packet, "bundle_id abstention")
                require(packet["abstention"] == expected.get("abstention", "missing_statement_text")
                        and (not is_ai or "abstention" in expected), "invalid Tier B packet abstention")
            else:
                fields(packet, "bundle_id claims lineage content_sha256" + (" insufficient_evidence" if is_ai else ""))
                require(packet["lineage"] == expected and "abstention" not in expected
                        and is_digest(packet["content_sha256"]) and isinstance(packet["claims"], list),
                        "invalid Tier B packet lineage")
                if is_ai:
                    require(type(packet["insufficient_evidence"]) is int and packet["insufficient_evidence"] >= 0
                            and (packet["claims"] or packet["insufficient_evidence"]), "invalid Tier B claim counts")
                else:
                    require(packet["claims"], "empty Tier B statement packet")
                seen = set()
                for claim in packet["claims"]:
                    fields(claim, "id text" + (" source_claim_id" if is_ai else ""))
                    require(is_digest(claim["id"]) and claim["id"] not in seen and nonempty(claim["text"])
                            and (not is_ai or (type(claim["source_claim_id"]) is int and claim["source_claim_id"] > 0)),
                            "invalid Tier B claim projection")
                    seen.add(claim["id"])
            require(packet["bundle_id"] == company_evidence["bundles"][channel], "Tier B packet evidence mismatch")
        require(all(channels[channel] == channels["moat"] for channel in ("moat_sources", "moat_contradictions")),
                "Tier B moat submetrics do not share the bound AI claim packet")


def packet_plan(packets: dict, themes: list[dict], patterns) -> tuple[dict, list[dict]]:
    """Deduplicate AI by company, match channel and content across runs."""
    from .contracts import THEME_SECTION

    units = {}
    links = []
    for run in RUNS:
        for company, channels in sorted(packets[run]["companies"].items()):
            for channel in CHANNELS:
                packet = channels[channel]
                selected = [theme for theme in themes if (theme["ticker"], theme["section"]) ==
                            (company, THEME_SECTION[channel])]
                if not selected:
                    continue
                key = None
                if "abstention" not in packet:
                    assignment_channel = "moat" if channel == "moat_sources" else channel
                    assignment_themes = selected
                    if assignment_channel == "moat":
                        assignment_themes = [theme for theme in themes if theme["ticker"] == company
                                             and theme["section"] in ("moat", "moat_sources")]
                    identity = packet["content_sha256"] if channel in AI_TYPES else packets[run]["runs"]["committee"]
                    key = identifier(["tier-b-match-packet-v1", company, assignment_channel, identity])
                    body = {"company": company, "channel": assignment_channel,
                            "themes": [{"id": theme["id"], "text": blind_text(theme["text"], company, patterns)}
                                       for theme in assignment_themes],
                            "claims": [{"id": claim["id"], "text": blind_text(claim["text"], company, patterns)}
                                       for claim in packet["claims"]]}
                    require(key not in units or units[key] == body, "identical Tier B content has inconsistent claims")
                    units[key] = body
                links.append({"run": run, "company": company, "channel": channel, "bundle_id": packet["bundle_id"],
                              "unit": key, "theme_ids": [theme["id"] for theme in selected],
                              "abstention": packet.get("abstention"),
                              "insufficient_evidence": packet.get("insufficient_evidence", 0),
                              "committee_reused": (len(packet.get("lineage", {}).get("reuse_chain", [])) > 1
                                                   if channel in PERSONAS and key is not None else None)})
    return units, links
