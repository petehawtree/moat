"""Production-side statements and private packet lineage."""

from __future__ import annotations

import re
from pathlib import Path

from moat.committee.parser import extract_statements
from moat.evals.constants import RUN_IDS
from moat.evals.util import sha256_text

from .contracts import AI_TYPES, CHANNELS, PERSONAS, RUNS, TierBError, digest, fields, identifier, is_digest, nonempty, require
from .evidence import read_normalized_filing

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
_EXCHANGE = r"(?:NYSE(?: AMERICAN)?|NASDAQ|AMEX|NYSEARCA|OTC(?:QX|QB)?)"
_RUN_IDENTITY = re.compile(
    "|".join(re.escape(run_id) for runs in RUN_IDS.values() for run_id in runs.values())
    + r"|\b(?:baseline|candidate)\s+(?:run|snapshot|committee)\b", re.I,
)
_PROVENANCE_FIELDS = {
    "run_id", "analysis_run_id", "claims_run_id", "valuation_run_id", "quality_run_id", "accession_number",
}
_PROVENANCE_MAPS = {"runs", "claims_run_ids", "bundles"}
_GENERIC_TARGET_LEFT = re.compile(r"\b(?:price|sale[s]?|revenue|margin|growth|inflation)\s+$", re.I)
_GENERIC_TARGET_RIGHT = re.compile(r"^\s+(?:price|market|margin|audience|range|date|return|company)\b", re.I)
_DETERMINER_LEFT = re.compile(r"\b(?:the|a|their|its)\s+$", re.I)
_COMPANY_LEFT = re.compile(r"\b(?:shares of|stock of|retailer|issuer|company|ticker)\s+$", re.I)
_COMPANY_RIGHT = re.compile(r"^(?:[’']s\b|\s+(?:reported|announced|operates|posted|acquired|said|plans)\b)", re.I)
_IDENTITY_MARKER = re.compile(r"\[(?:run|provenance|company|other company)\]")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|vs|approx|Inc|Corp|Ltd|Co|e\.g|i\.e)|(?:\b[A-Za-z]\.)+[A-Za-z])\.$", re.I)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])[ \t]+(?=[\"“‘'(]*[A-Z0-9])")
_PERSONA_TEXT_COLUMNS = {
    "bear": "bear_analyst_view",
    "management_quality": "quality_analyst_view",
    "bull_thesis": "investment_thesis",
}
_AI_PACKET_ABSTENTIONS = ("restricted_text", "invalid_claim_provenance")
_COMMITTEE_PACKET_ABSTENTIONS = ("restricted_text", "invalid_statement_provenance", "missing_statement_text")


class RestrictedPacketText(TierBError):
    """A statement contains private paths or evaluation metadata."""


def redactions(names: dict[str, list[str]]) -> tuple[tuple[str, re.Pattern, bool], ...]:
    qualified = []
    patterns = []
    for company, values in sorted(names.items()):
        for value in sorted(set(values), key=lambda name: (-len(name), name)):
            for variant in dict.fromkeys((value, _CORPORATE_SUFFIX.sub("", value).strip())):
                if len(variant) > 2:
                    single_word = re.fullmatch(r"\w+", variant) is not None
                    patterns.append((company, re.compile(r"(?<!\w)" + re.escape(variant) + r"(?!\w)", re.I),
                                     single_word))
        symbols = {company, company.replace("-", ".")}
        for variant in sorted(symbols):
            symbol = re.escape(variant)
            contextual = rf"(?:\$|{_EXCHANGE}\s*:\s*|ticker(?:\s*[:=]\s*|\s+)){symbol}"
            qualified.append((company, re.compile(rf"(?<!\w){contextual}(?!\w|[.-]\w)", re.I), False))
            if len(variant) >= 3:
                patterns.append((company, re.compile(rf"(?<!\w){symbol}(?!\w|[.-]\w)"), False))
    return (*qualified, *patterns)


def provenance_redactions(*bindings):
    """Collect private IDs and filenames from the bound inputs."""
    identifiers = set()

    def collect(binding):
        if isinstance(binding, dict):
            for key, value in binding.items():
                if key == "text":
                    continue
                if (key in _PROVENANCE_FIELDS and nonempty(value)) or is_digest(value):
                    identifiers.add(value)
                elif key in {"filename", "path", "local_path"} and nonempty(value):
                    identifiers.add(Path(value).name)
                elif key in _PROVENANCE_MAPS and isinstance(value, dict):
                    identifiers.update(item for item in value.values() if nonempty(item))
                elif key == "reuse_chain" and isinstance(value, list):
                    identifiers.update(item for item in value if nonempty(item))
                else:
                    collect(value)
        elif isinstance(binding, (list, tuple)):
            for item in binding:
                collect(item)

    collect(bindings)
    expressions = []
    for value in sorted(identifiers - {""}, key=lambda item: (-len(item), item)):
        token = re.escape(value)
        expressions.append(token if len(value) >= 8 else rf"(?<!\w){token}(?!\w)")
    if expressions:
        return re.compile(f"({_IDENTITY_MARKER.pattern})|" + "|".join(expressions), re.I)
    return None


def blind_text(text: str, company: str, patterns, provenance=None) -> str:
    require(nonempty(text), "empty Tier B packet text")
    sanitized = _REFS.sub("", text).strip()
    if _CONTROL.search(sanitized) or _PATH.search(sanitized) or "[refs:" in sanitized.lower():
        raise RestrictedPacketText("restricted metadata in Tier B packet text")
    sanitized = _RUN_IDENTITY.sub("[run]", sanitized)
    if provenance is not None:
        sanitized = provenance.sub(lambda match: match[1] or "[provenance]", sanitized)
    for owner, pattern, single_word in patterns:
        marker = "[company]" if owner == company else "[other company]"
        masked = list(_IDENTITY_MARKER.finditer(sanitized))

        def substitute(match):
            word = match[0]
            if any(region.start() <= match.start() < region.end() for region in masked):
                return word
            if not single_word:
                return marker
            left, right = sanitized[:match.start()], sanitized[match.end():]
            if _COMPANY_LEFT.search(left) or _COMPANY_RIGHT.match(right):
                return marker
            if word == "target" and (
                _GENERIC_TARGET_LEFT.search(left) or _GENERIC_TARGET_RIGHT.match(right) or _DETERMINER_LEFT.search(left)
            ):
                return word
            if not word.islower():
                return marker
            raise RestrictedPacketText("ambiguous company identity in Tier B packet text")

        sanitized = pattern.sub(substitute, sanitized)
    if not re.search(r"\w", _IDENTITY_MARKER.sub("", sanitized)):
        raise RestrictedPacketText("Tier B text has no proposition after identity masking")
    return " ".join(sanitized.split())


def split_thesis(text: str) -> list[str]:
    """Split lines, then sentence punctuation before a capital or digit."""
    if not nonempty(text):
        return []
    text = _REFS.sub("", text)
    if _CONTROL.search(text):
        raise RestrictedPacketText("restricted metadata in Tier B investment thesis")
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


def _validate_anchors(conn, claim_id, documents, repo, filing_text):
    anchors = conn.execute(
        "SELECT accession_number, section_id, norm_version, doc_sha256, start_char, end_char, quote, quote_sha256 "
        "FROM citations WHERE claim_id = ?", (claim_id,),
    ).fetchall()
    require(anchors, "missing asserted Tier B claim citation")
    for anchor in anchors:
        document = documents.get(tuple(anchor)[:4])
        require(document is not None, "unbound Tier B claim citation")
        path = repo / Path(document["local_path"])
        key = (path, document["doc_sha256"], document["char_length"])
        if key not in filing_text:
            filing_text[key] = read_normalized_filing(path, document)
        text = filing_text[key]
        start, end, quote = (anchor[name] for name in ("start_char", "end_char", "quote"))
        require(type(start) is int and type(end) is int and 0 <= start < end <= len(text) and isinstance(quote, str)
                and text[start:end] == quote and sha256_text(quote) == anchor["quote_sha256"],
                "invalid Tier B claim citation anchor")


def _claims(conn, company, analysis_type, lineage, canonical, patterns, provenance, repo, filing_text):
    scope = (lineage["claims_run_id"], company, analysis_type)
    rows = conn.execute(
        "SELECT claim_id, claim_order, claim_text, assertion_status FROM analysis_claims "
        "WHERE run_id = ? AND ticker = ? AND analysis_type = ? ORDER BY claim_order",
        scope,
    ).fetchall()
    documents = {(doc["accession_number"], doc["section_id"], doc["norm_version"], doc["doc_sha256"]): doc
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
            _validate_anchors(conn, row["claim_id"], documents, repo, filing_text)
            projected.append({"text": blind_text(row["claim_text"], canonical, patterns, provenance),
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


def _statements(conn, company, canonical, lineage, patterns, provenance):
    columns = ", ".join(_PERSONA_TEXT_COLUMNS.values())
    outputs = []
    for run_id in lineage["reuse_chain"]:
        row = conn.execute(f"SELECT {columns} FROM committee_verdicts WHERE run_id = ? AND ticker = ?",
                           (run_id, company)).fetchone()
        if row is None:
            return {channel: {"abstention": "invalid_statement_provenance"} for channel in PERSONAS}
        outputs.append(row)
    result = {}
    for channel, column in _PERSONA_TEXT_COLUMNS.items():
        raw = outputs[0][column]
        if any(row[column] != raw for row in outputs) or (raw is not None and not isinstance(raw, str)):
            result[channel] = {"abstention": "invalid_statement_provenance"}
            continue
        try:
            texts = (split_thesis(raw) if channel == "bull_thesis" else
                     [statement.text for statement in extract_statements(raw or "")])
            claims = [
                {"id": identifier([SEGMENTATION_VERSION, canonical, lineage["run_id"], channel, position, digest(text)]),
                 "text": blind_text(text, canonical, patterns, provenance)}
                for position, text in enumerate(texts, 1)
            ]
            result[channel] = ({"claims": claims, "lineage": lineage,
                                "content_sha256": digest([claim["text"] for claim in claims])}
                               if claims else {"abstention": "missing_statement_text"})
        except RestrictedPacketText:
            result[channel] = {"abstention": "restricted_text"}
        except TierBError:
            result[channel] = {"abstention": "invalid_statement_provenance"}
    return result


def build_packets(conn, evidence: dict, patterns, *, repo: Path, provenance=None) -> dict:
    """Build one run's private packets without reading benchmark theme files."""
    result = {}
    filing_text = {}
    provenance = provenance or provenance_redactions(evidence)
    for company, row in sorted(evidence["companies"].items()):
        sections = {}
        ai_inputs = {}
        for channel, analysis_type in AI_TYPES.items():
            lineage = row["analysis"][analysis_type]
            if analysis_type not in ai_inputs:
                if "abstention" in lineage:
                    ai_inputs[analysis_type] = lineage
                else:
                    try:
                        content_hash, claims, insufficient = _claims(
                            conn, row["database_ticker"], analysis_type, lineage, company, patterns, provenance, repo, filing_text,
                        )
                        ai_inputs[analysis_type] = {"content_sha256": content_hash, "claims": claims,
                                                    "insufficient_evidence": insufficient, "lineage": lineage}
                    except RestrictedPacketText:
                        ai_inputs[analysis_type] = {"abstention": "restricted_text"}
                    except TierBError:
                        ai_inputs[analysis_type] = {"abstention": "invalid_claim_provenance"}
            sections[channel] = {**ai_inputs[analysis_type], "bundle_id": row["bundles"][channel]}
        lineage = row["committee"]
        statements = ({channel: lineage for channel in PERSONAS} if "abstention" in lineage else
                      _statements(conn, row["database_ticker"], company, lineage, patterns, provenance))
        for channel in PERSONAS:
            sections[channel] = {**statements[channel], "bundle_id": row["bundles"][channel]}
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
                allowed = (_AI_PACKET_ABSTENTIONS if is_ai else _COMMITTEE_PACKET_ABSTENTIONS)
                if "abstention" in expected:
                    allowed = (expected["abstention"],)
                require(packet["abstention"] in allowed, "invalid Tier B packet abstention")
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


def packet_plan(packets: dict, themes: list[dict], patterns, *, provenance=None) -> tuple[dict, list[dict]]:
    """Deduplicate AI by company, match channel and content across runs."""
    from .contracts import THEME_SECTION

    units = {}
    links = []
    provenance = provenance or provenance_redactions(packets)
    for run in RUNS:
        for company, channels in sorted(packets[run]["companies"].items()):
            for channel in CHANNELS:
                packet = channels[channel]
                selected = [theme for theme in themes if (theme["ticker"], theme["section"]) ==
                            (company, THEME_SECTION[channel])]
                if not selected:
                    continue
                key = None
                abstention = packet.get("abstention")
                if abstention is None:
                    assignment_channel = "moat" if channel == "moat_sources" else channel
                    assignment_themes = selected
                    if assignment_channel == "moat":
                        assignment_themes = [theme for theme in themes if theme["ticker"] == company
                                             and theme["section"] in ("moat", "moat_sources")]
                    identity = packet["content_sha256"] if channel in AI_TYPES else packets[run]["runs"]["committee"]
                    try:
                        body = {"company": company, "channel": assignment_channel,
                                "themes": [{"id": theme["id"], "text": blind_text(theme["text"], company, patterns, provenance)}
                                           for theme in assignment_themes],
                                "claims": [{"id": claim["id"], "text": blind_text(claim["text"], company, patterns, provenance)}
                                           for claim in packet["claims"]]}
                    except RestrictedPacketText:
                        abstention = "restricted_text"
                    else:
                        key = identifier(["tier-b-match-packet-v1", company, assignment_channel, identity])
                        require(key not in units or units[key] == body, "identical Tier B content has inconsistent claims")
                        units[key] = body
                links.append({"run": run, "company": company, "channel": channel, "bundle_id": packet["bundle_id"],
                              "unit": key, "theme_ids": [theme["id"] for theme in selected],
                              "abstention": abstention,
                              "insufficient_evidence": packet.get("insufficient_evidence", 0),
                              "committee_reused": (len(packet.get("lineage", {}).get("reuse_chain", [])) > 1
                                                   if channel in PERSONAS and key is not None else None)})
    return units, links
