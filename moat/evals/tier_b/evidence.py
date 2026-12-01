"""Index the historical analysis requests without selecting claim or filing prose."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from moat.analysis.persist import compute_bundle_key
from moat.analysis.prompt import REQUIRED_SECTIONS
from moat.evals.constants import RUN_IDS
from moat.evals.preflight import _check_run

from .benchmark import ticker
from .contracts import (AI_TYPES, CHANNELS, PERSONAS, TierBError, decode_json, digest, fields, is_digest, nonempty,
                        read_bytes, require)

ANALYSIS_TYPES = tuple(sorted(set(AI_TYPES.values())))
ANALYSIS_COLUMNS = (
    "run_id, ticker, analysis_type, model, prompt_version, cache_key, reused_from_run_id, "
    "claim_coverage, stale_analysis, created_at"
)
NO_EVIDENCE = digest(["tier-b-evidence-v1", "unbound"])
DOCUMENT_ORDER = (*REQUIRED_SECTIONS, "full")
SOURCE_COLUMNS = {
    "ai_analysis": ("run_id ticker analysis_type content model prompt_version cache_key created_at is_current "
                    "superseded_by_run_id reused_from_run_id claim_coverage stale_analysis"),
    "analysis_claims": "claim_id run_id ticker analysis_type claim_order claim_text assertion_status",
    "analysis_attempts": ("attempt_id run_id ticker batch_id custom_id accession_number model_id prompt_sha256 "
                          "protocol_version document_map usage_json cost_estimate outcome failure_reason raw_response created_at"),
    "citations": ("citation_id claim_id accession_number section_id doc_sha256 norm_version start_char end_char "
                  "quote quote_sha256 prefix suffix created_at"),
    "filings": ("accession_number ticker form_type filing_date period_of_report document_url local_path "
                "content_hash retrieved_at primary_document_url"),
    "filing_documents": ("filing_document_id accession_number section_id norm_version doc_sha256 char_length "
                         "extraction_method section_confidence local_path extraction_trace created_at"),
}


def validate_evidence_schema(conn):
    for table, columns in SOURCE_COLUMNS.items():
        actual = {row["name"] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        expected = set(columns.split())
        accepted = (expected, expected | {"citations"}) if table == "ai_analysis" else (expected,)
        require(actual in accepted, "unrecognized Tier B evidence database schema")


def timestamp(value):
    require(nonempty(value), "missing Tier B provenance timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise TierBError("invalid Tier B provenance timestamp") from None
    require(parsed.utcoffset() is not None, "Tier B provenance timestamp lacks a timezone")
    return parsed


def index_documents(conn, row) -> dict:
    """Use the persisted request's ordered document map, including unused citations."""
    persisted_at = timestamp(row["created_at"])
    attempts = conn.execute(
        "SELECT attempt_id, accession_number, model_id, prompt_sha256, protocol_version, document_map, created_at "
        "FROM analysis_attempts WHERE run_id = ? AND ticker = ? AND outcome = 'persisted' ORDER BY attempt_id",
        (row["run_id"], row["ticker"]),
    )
    matches = []
    for attempt in attempts:
        if ((attempt["model_id"], attempt["protocol_version"]) != (row["model"], row["prompt_version"])
                or timestamp(attempt["created_at"]) != persisted_at):
            continue
        mapping = decode_json(attempt["document_map"].encode())
        require(isinstance(mapping, dict), "invalid Tier B filing document map")
        if not mapping:
            continue
        require(set(mapping) == {str(index) for index in range(len(mapping))}
                and all(type(value) is int and value > 0 for value in mapping.values())
                and len(set(mapping.values())) == len(mapping), "invalid Tier B filing document indexes")
        documents = []
        for index in range(len(mapping)):
            doc = conn.execute(
                "SELECT d.filing_document_id, d.accession_number, d.section_id, d.norm_version, "
                "d.doc_sha256, d.local_path, d.char_length, d.extraction_method, "
                "f.ticker, f.form_type, f.filing_date, f.period_of_report "
                "FROM filing_documents d JOIN filings f USING (accession_number) WHERE d.filing_document_id = ?",
                (mapping[str(index)],),
            ).fetchone()
            require(doc is not None and doc["ticker"] == row["ticker"] and doc["form_type"] in ("10-K", "10-K/A")
                    and is_digest(doc["doc_sha256"]) and doc["section_id"] in DOCUMENT_ORDER
                    and type(doc["char_length"]) is int and doc["char_length"] > 0
                    and nonempty(doc["local_path"]), "unbound or invalid Tier B filing document")
            documents.append({"index": index, **{key: doc[key] for key in doc.keys() if key != "ticker"}})
        norms = {doc["norm_version"] for doc in documents}
        require(len(norms) == 1 and is_digest(attempt["prompt_sha256"]), "invalid Tier B filing request provenance")
        bundle_key = compute_bundle_key(
            [doc["doc_sha256"] for doc in documents], attempt["prompt_sha256"],
            attempt["model_id"], next(iter(norms)), attempt["protocol_version"],
        )
        if bundle_key == row["cache_key"]:
            require(nonempty(attempt["accession_number"]) and
                    all(doc["accession_number"] == attempt["accession_number"] for doc in documents),
                    "Tier B request accession does not match its documents")
            sections = [doc["section_id"] for doc in documents]
            require(sections == [section for section in DOCUMENT_ORDER if section in sections],
                    "Tier B request does not follow production document order")
            matches.append({"attempt_id": attempt["attempt_id"], "accession_number": attempt["accession_number"],
                            "created_at": attempt["created_at"],
                            "prompt_sha256": attempt["prompt_sha256"], "documents": documents})
    require(matches, "no verifiable document map for Tier B analysis")
    require(all(match["documents"] == matches[0]["documents"] for match in matches),
            "ambiguous Tier B filing request")
    return {"request_attempts": [{key: match[key] for key in ("attempt_id", "accession_number", "created_at")}
                                 for match in matches],
            "prompt_sha256": matches[0]["prompt_sha256"], "documents": matches[0]["documents"]}


def resolve_claims(conn, selected) -> dict:
    """Mirror production's first-claims resolution and attest the full reuse chain."""
    row = selected
    seen = set()
    lineage = []
    stale_at_snapshot = {}
    anchor = None
    reused_at = None
    while row is not None:
        run_id = row["run_id"]
        require(run_id not in seen, "cyclic Tier B AI cache reuse")
        seen.add(run_id)
        created_at = timestamp(row["created_at"])
        require(reused_at is None or created_at <= reused_at, "Tier B AI reuse source postdates its copy")
        reused_at = created_at
        require(row["cache_key"] == selected["cache_key"] and is_digest(row["cache_key"])
                and (row["model"], row["prompt_version"]) == (selected["model"], selected["prompt_version"])
                and row["claim_coverage"] == 1.0,
                "invalid Tier B AI cache lineage")
        lineage.append(run_id)
        stale_at_snapshot[run_id] = bool(row["stale_analysis"])
        count = conn.execute(
            "SELECT count(*) FROM analysis_claims WHERE run_id = ? AND ticker = ? AND analysis_type = ?",
            (run_id, row["ticker"], row["analysis_type"]),
        ).fetchone()[0]
        if count and anchor is None:
            anchor = run_id
        if row["reused_from_run_id"] is None:
            break
        row = conn.execute(
            f"SELECT {ANALYSIS_COLUMNS} FROM ai_analysis WHERE run_id = ? AND ticker = ? AND analysis_type = ?",
            (row["reused_from_run_id"], row["ticker"], row["analysis_type"]),
        ).fetchone()
        require(row is not None, "missing Tier B AI cache source")
    require(anchor is not None, "unbound Tier B claim run")
    request = index_documents(conn, row)
    return {"analysis_run_id": selected["run_id"], "claims_run_id": anchor, "reuse_chain": lineage,
            "stale_at_snapshot": stale_at_snapshot, "cache_key": selected["cache_key"],
            "model": selected["model"], "protocol": selected["prompt_version"],
            **request}


def _selected_analysis(conn, company, analysis_type, start, finish, committee_run_id, verdict_time):
    rows = conn.execute(
        f"SELECT {ANALYSIS_COLUMNS} FROM ai_analysis WHERE ticker = ? AND analysis_type = ?",
        (company, analysis_type),
    )
    eligible = []
    cutoff = verdict_time or start
    for row in rows:
        created = timestamp(row["created_at"])
        same_run = (verdict_time is None and row["run_id"] == committee_run_id
                    and (finish is None or created <= finish))
        if created <= cutoff or same_run:
            eligible.append((created, row))
    eligible.sort(key=lambda pair: pair[0], reverse=True)
    require(len(eligible) < 2 or eligible[0][0] != eligible[1][0], "ambiguous historical Tier B AI analysis")
    return eligible[0][1] if eligible else None


def _committee_row(conn, run_id, company):
    rows = conn.execute(
        "SELECT run_id, reused_from_run_id, cache_key, valuation_run_id, quality_run_id, ai_claims_run_ids, created_at "
        "FROM committee_verdicts WHERE run_id = ? AND ticker = ?", (run_id, company),
    ).fetchall()
    require(len(rows) <= 1, "duplicate historical Tier B committee verdict")
    return rows[0] if rows else None


def _committee_chain(conn, verdict, raw_ticker, runs):
    require(verdict["valuation_run_id"] == runs["valuation"] and verdict["quality_run_id"] == runs["screen"]
            and is_digest(verdict["cache_key"]), "invalid Tier B committee provenance")
    row = verdict
    chain = [row["run_id"]]
    while row["reused_from_run_id"] is not None:
        require(row["reused_from_run_id"] not in chain, "cyclic Tier B committee cache reuse")
        row = _committee_row(conn, row["reused_from_run_id"], raw_ticker)
        require(row is not None and row["cache_key"] == verdict["cache_key"], "invalid Tier B committee cache source")
        chain.append(row["run_id"])
    return chain, row


def _claim_runs(verdict):
    value = verdict["ai_claims_run_ids"]
    claims = fields(decode_json(value.encode()) if nonempty(value) else None, " ".join(ANALYSIS_TYPES))
    require(all(nonempty(run_id) for run_id in claims.values()), "invalid Tier B committee claim run")
    return claims


def _origin_bindings(conn, origin, company, selected_ai):
    claims = _claim_runs(origin)
    cutoff = timestamp(origin["created_at"])
    origin_ai = {}
    for analysis_type, expected in claims.items():
        selected = _selected_analysis(conn, company, analysis_type, cutoff, None, origin["run_id"], cutoff)
        require(selected is not None, "missing Tier B origin analysis")
        row = resolve_claims(conn, selected)
        require(row["claims_run_id"] == expected and row["cache_key"] == selected_ai[analysis_type]["cache_key"],
                "Tier B copied committee evidence differs from its origin")
        origin_ai[analysis_type] = row
    return {"run_id": origin["run_id"], "claims_run_ids": claims, "analysis": origin_ai,
            "evidence_bundle": _bundle(origin_ai.values())}


def _bundle(analyses):
    metadata = {}
    for analysis in analyses:
        for doc in analysis["documents"]:
            provenance = {key: doc[key] for key in (
                "accession_number", "section_id", "norm_version", "doc_sha256", "form_type",
                "filing_date", "period_of_report", "char_length", "extraction_method",
            )}
            metadata[digest(provenance)] = provenance
    return digest(["tier-b-evidence-v1", [metadata[key] for key in sorted(metadata)]]) if metadata else NO_EVIDENCE


def index_run(db, name, cohort, runs=None) -> dict:
    """Make a private, prose-free lineage index at the bound historical cutoffs."""
    runs = RUN_IDS[name] if runs is None else runs
    for stage, run_id in runs.items():
        _check_run(db, run_id, stage)
    conn = db.conn
    validate_evidence_schema(conn)
    run_times = conn.execute(
        "SELECT started_at, completed_at FROM pipeline_runs WHERE run_id = ?", (runs["committee"],)
    ).fetchone()
    start = timestamp(run_times["started_at"])
    finish = timestamp(run_times["completed_at"]) if run_times["completed_at"] is not None else None
    require(finish is None or finish >= start, "invalid Tier B committee run time range")
    requested = set(cohort)
    companies = {}
    for row in conn.execute("SELECT ticker FROM companies"):
        canonical = ticker(row["ticker"])
        if canonical in requested:
            require(canonical not in companies, "ambiguous Tier B database company alias")
            companies[canonical] = row["ticker"]

    result = {}
    for company in cohort:
        raw_ticker = companies.get(company)
        verdict = _committee_row(conn, runs["committee"], raw_ticker)
        verdict_time = None
        committee = {"abstention": "missing_verdict"}
        if verdict is not None:
            try:
                recorded = timestamp(verdict["created_at"])
                require(recorded >= start, "Tier B verdict predates its run")
                verdict_time = recorded
                claims = _claim_runs(verdict)
                chain, origin = _committee_chain(conn, verdict, raw_ticker, runs)
                require(timestamp(origin["created_at"]) <= verdict_time, "Tier B committee origin postdates its copy")
                committee = {"run_id": runs["committee"], "reuse_chain": chain, "cache_key": verdict["cache_key"],
                             "valuation_run_id": runs["valuation"], "quality_run_id": runs["screen"],
                             "claims_run_ids": claims}
            except TierBError:
                committee = {"abstention": "invalid_committee_provenance"}
        ai = {}
        for analysis_type in ANALYSIS_TYPES:
            try:
                selected = _selected_analysis(conn, raw_ticker, analysis_type, start, finish, runs["committee"], verdict_time)
                if selected is None:
                    ai[analysis_type] = {"abstention": "missing_analysis"}
                else:
                    ai[analysis_type] = resolve_claims(conn, selected)
            except TierBError:
                ai[analysis_type] = {"abstention": "invalid_analysis_provenance"}
        if "abstention" not in committee:
            if any(row.get("claims_run_id") != committee["claims_run_ids"][analysis_type]
                   for analysis_type, row in ai.items()):
                committee = {"abstention": "unbound_committee_analysis"}
            elif db.can_recompute_committee_bundle():
                cache_keys = {analysis_type: row["cache_key"] for analysis_type, row in ai.items()}
                recomputed = db.recompute_committee_bundle_key(
                    raw_ticker, runs["valuation"], runs["screen"], ai_cache_keys=cache_keys,
                )
                if recomputed != committee["cache_key"]:
                    committee = {"abstention": "invalid_committee_cache_bundle"}
        if "abstention" not in committee and len(committee["reuse_chain"]) > 1:
            try:
                committee["origin"] = _origin_bindings(conn, origin, raw_ticker, ai)
            except TierBError:
                committee = {"abstention": "unbound_committee_origin"}
        bundles = {
            channel: _bundle([ai[analysis_type]]) if "abstention" not in ai[analysis_type] else NO_EVIDENCE
            for channel, analysis_type in AI_TYPES.items()
        }
        committee_bundle = NO_EVIDENCE
        if "abstention" not in committee:
            committee_bundle = committee["origin"]["evidence_bundle"] if "origin" in committee else _bundle(ai.values())
        bundles.update(dict.fromkeys(PERSONAS, committee_bundle))
        result[company] = {"database_ticker": raw_ticker, "analysis": ai, "committee": committee, "bundles": bundles}
    return {"version": "tier-b-evidence-v1", "runs": runs, "companies": result}


def evidence_for_review(indexes: dict, themes: list[dict]) -> dict:
    """Opaque evidence aliases and ordered document descriptors without Moat output."""
    from .contracts import THEME_SECTION

    theme_ids = {(theme["ticker"], theme["section"]) for theme in themes}
    result = {}
    for index in indexes.values():
        for company, row in index["companies"].items():
            for channel in CHANNELS:
                if (company, THEME_SECTION[channel]) not in theme_ids:
                    continue
                bundle = row["bundles"][channel]
                docs = {}
                if bundle != NO_EVIDENCE:
                    if channel in AI_TYPES:
                        analyses = [row["analysis"][AI_TYPES[channel]]]
                    else:
                        analyses = row["committee"].get("origin", row)["analysis"].values()
                    for analysis in analyses:
                        for doc in analysis["documents"]:
                            item = {key: value for key, value in doc.items()
                                    if key not in {"index", "filing_document_id", "local_path"}}
                            docs[digest(item)] = item
                result.setdefault(bundle, [docs[key] for key in sorted(docs)])
    return result


def read_normalized_filing(path, document):
    raw = read_bytes(path, document["doc_sha256"])
    try:
        prose = raw.decode("utf-8")
    except UnicodeError:
        raise TierBError("invalid Tier B filing text encoding") from None
    require(len(prose) == document["char_length"], "Tier B normalized filing length mismatch")
    return prose


def read_review_filings(indexes, expected, repo):
    """Load normalized filing evidence only, under digest and size checks."""
    requested = {doc["doc_sha256"]: doc for documents in expected.values() for doc in documents}
    sources = {}
    for index in indexes.values():
        for company in index["companies"].values():
            origin = company["committee"].get("origin", {})
            for analyses in (company["analysis"], origin.get("analysis", {})):
                for analysis in analyses.values():
                    for doc in analysis.get("documents", []):
                        if doc["doc_sha256"] in requested:
                            sources.setdefault(doc["doc_sha256"], set()).add(repo / Path(doc["local_path"]))
    result = {}
    for document_hash, doc in sorted(requested.items()):
        candidates = sorted(path for path in sources.get(document_hash, ()) if path.is_file())
        require(candidates, "Tier B normalized filing file is missing")
        result[document_hash] = read_normalized_filing(candidates[0], doc)
    return result
