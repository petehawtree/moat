"""Synthetic fixtures exercise the isolated Tier B phases end to end."""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from moat.analysis.persist import compute_bundle_key
from moat.evals.constants import RUN_IDS
from moat.evals.database import ImmutableDatabase
from moat.evals.manifest import build_manifest as mechanical_manifest
from moat.evals.tier_b import cli, manifest as tier_b_manifest, workflow
from moat.evals.tier_b.benchmark import VERSION as PROFILE_VERSION, cohort_file, freeze_themes, inventory, normalize_record
from moat.evals.tier_b.contracts import RUNS, SECONDARY
from moat.evals.tier_b.contracts import CHANNELS, TierBError, decode_json, digest, identifier, read_json
from moat.evals.tier_b.evidence import NO_EVIDENCE, evidence_for_review, index_documents, index_run
from moat.evals.tier_b.judging import REASONS, _check_attempts, blind_exchange, import_judge, reconcile, validate_output
from moat.evals.tier_b.manifest import bind, build_manifest, file_hash, support_ref, validate_manifest
from moat.evals.tier_b.packets import (
    SEGMENTATION_VERSION, blind_text, build_packets, packet_plan, provenance_redactions, redactions,
    split_thesis, validate_packets,
)
from moat.evals.tier_b.report import (
    aggregate, audit_sample, company_rows, public_report, verify_expansion_cohort, verify_human_expansion,
    verify_initial_human,
)
from moat.evals.tier_b.reviews import source_consensus
from moat.evals.tier_b.workflow import execute, prepare, verify_review_freeze, write_once
from moat.evals.util import sha256_text
from tests.test_eval_harness import REPO_ROOT, synthetic_inputs

COHORT = ("AAA", "BBB", *(f"ZZ{chr(65 + index)}" for index in range(22)))
EXCLUSIONS = ("QAA", "QBB")
HUMAN = COHORT[:8]
START = "2026-01-01T00:00:00+00:00"
FINISH = "2026-01-01T00:02:30+00:00"
PROMPT_HASH = "a" * 64
NO_MATCH = ("No match", "different_proposition")
MATCH = ("Match", "equivalent_wording")
NAMES = {"AAA": ["Synthetic AAA"], "BBB": ["Synthetic BBB"]}
RESTRICTED = ("Captured price marker", "Analyst metadata marker", "Committee conclusion marker", "Persona verdict marker")


def _source_record(company, index):
    def theme(text):
        return [{"id": "synthetic-1", "label": "synthetic", "theme": text}]

    result = {
        "ticker": company, "company_name": f"Synthetic {company}",
        "_note": "Excluded provenance note", "provenance": {"analyst": "Analyst metadata marker"},
        "captured_values": {"price": "Captured price marker"}, "fve_assumptions": {},
        "tier_c_crosschecks": {}, "scoring": {"_status": None},
        "derived_labels": {
            "moat": {"rating": "Wide rating marker", "assigned_sources": ["Synthetic distribution network"],
                     "mentioned_but_not_assigned": ["Excluded unassigned source"],
                     "explicitly_ruled_out": ["Synthetic licensing moat"],
                     "reasoning_summary": theme(f"Synthetic {company} locks in repeat demand.")},
            "capital_allocation": {"rating": "Exemplary rating marker", "components": ["Component grade marker"],
                                   "summary": theme("Disciplined investment."), "leadership_transition": None},
            "bears": theme("Switching demand could fall."), "bulls": theme("Repeat demand expands."),
            "risks": theme("Industry input exposure."),
        },
    }
    if index % 3 == 0:
        result["analyst_note"] = {"derived_labels": "Analyst metadata marker"}
        result["_derived_labels_note"] = "Excluded note"
    elif index % 3 == 1:
        result["analyst_notes"] = [{"note": "Analyst metadata marker"}]
    if index == 1:
        result["scoring"] = {"status": None, "moat_source_PRECISION": None}
        result["derived_labels"]["moat"].pop("mentioned_but_not_assigned")
    elif index == 2:
        result["derived_labels"]["moat"].update({
            "_source_note": "metadata", "explicit_moat_test": "metadata", "primary_source": "metadata",
            "industry_cap": "metadata", "company_specific_vs_template": {}, "why_not_wide": "metadata",
            "segment_differentiated_switching_costs": {}, "sector_template_warning": "metadata",
        })
        result["derived_labels"]["capital_allocation"].update(dict.fromkeys(("_note", "_tension", "_governance_note"), "metadata"))
    if company in EXCLUSIONS:
        result["derived_labels"] = None
    return result


def _add_tier_b_tables(path, run):
    runs = RUN_IDS[run]
    path.chmod(0o644)
    schema = (REPO_ROOT / "moat/db/schema.sql").read_text()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("DROP TABLE ai_analysis")
    for name in ("ai_analysis", "analysis_claims", "analysis_attempts", "citations", "filings", "filing_documents"):
        conn.execute(re.search(rf"CREATE TABLE IF NOT EXISTS {name} \([\s\S]*?\n\);", schema)[0])
    conn.execute("ALTER TABLE filings ADD COLUMN primary_document_url TEXT")
    protocol = "synthetic-protocol"
    model = "synthetic-model"
    norm = "synthetic-norm"
    filing_texts = ("first section", "second section", "not bound")
    doc_hashes = [sha256_text(text) for text in filing_texts]
    cache = compute_bundle_key(doc_hashes[:2], PROMPT_HASH, model, norm, protocol)
    for doc_id, accession, section, form, content_hash in (
        (1, "filing-old", "item_1", "10-K", doc_hashes[0]),
        (2, "filing-old", "item_1a", "10-K", doc_hashes[1]),
        (3, "filing-amendment", "full", "10-K/A", doc_hashes[2]),
    ):
        conn.execute("INSERT OR IGNORE INTO filings VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (accession, "AAA", form, "2025-11-01", "2025-09-30", "synthetic", None, None, START, None))
        source = path.parent / f"synthetic-filing-{doc_id}.txt"
        text = filing_texts[doc_id - 1]
        source.write_text(text)
        conn.execute("INSERT INTO filing_documents VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (doc_id, accession, section, norm, content_hash, len(text), "sections", "high", str(source), None, START))
    conn.execute(
        "INSERT INTO analysis_attempts (run_id,ticker,accession_number,model_id,prompt_sha256,protocol_version,"
        "document_map,outcome,created_at) VALUES (?,?,?,?,?,?,?,'persisted',?)",
        ("root", "AAA", "filing-old", model, PROMPT_HASH, protocol, '{"0":1,"1":2}', START),
    )
    for analysis_type in ("moat", "management", "risk", "business_quality"):
        content = "CLAIM: Synthetic AAA locks in repeat demand.\nINSUFFICIENT EVIDENCE: Excluded uncertainty text."
        for rid, source, created, current in (("root", None, START, 0),
                                             ("reused-1", "root", "2026-01-01T00:01:10+00:00", 0),
                                             ("reused-2", "reused-1", "2026-01-01T00:01:20+00:00", 1)):
            conn.execute(
                "INSERT INTO ai_analysis (run_id,ticker,analysis_type,content,citations,model,prompt_version,cache_key,"
                "is_current,reused_from_run_id,claim_coverage,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,1,?)",
                (rid, "AAA", analysis_type, content, "[]", model, protocol, cache, current, source, created),
            )
        for order, (claim, status) in enumerate((("Synthetic AAA locks in repeat demand.", "asserted"),
                                                ("Excluded uncertainty text.", "insufficient_evidence")), 1):
            inserted = conn.execute(
                "INSERT INTO analysis_claims(run_id,ticker,analysis_type,claim_order,claim_text,assertion_status) "
                "VALUES ('root','AAA',?,?,?,?)", (analysis_type, order, claim, status),
            )
            if status == "asserted":
                conn.execute(
                    "INSERT INTO citations (claim_id,accession_number,section_id,doc_sha256,norm_version,start_char,"
                    "end_char,quote,quote_sha256,prefix,suffix,created_at) VALUES (?,?,?,?,?,0,1,'f',?,'','',?)",
                    (inserted.lastrowid, "filing-old", "item_1", doc_hashes[0], norm, sha256_text("f"), START),
                )
    db = ImmutableDatabase(path, f"{run}-v1")
    db._conn = conn
    committee_cache = db.recompute_committee_bundle_key("AAA", runs["valuation"], runs["screen"])
    bear = "## VERDICT\nPersona verdict marker\n## SCORES\nSEVERITY: high\n## STATEMENTS\nSTATEMENT: Demand might fall. [refs: 1]"
    quality = "## VERDICT\nPersona verdict marker\n## SCORES\nMANAGEMENT_SCORE: 97\n## STATEMENTS\nSTATEMENT: Reinvestment continues. [refs: 1]"
    thesis = "U.S. volume expands 2.5% annually. Repeat demand rises.\n\nA new product adds choice. [refs: 1]"
    claims = json.dumps(dict.fromkeys(("moat", "management", "risk", "business_quality"), "root"))
    conn.execute(
        "UPDATE committee_verdicts SET bear_analyst_view=?,quality_analyst_view=?,investment_thesis=?,ai_conclusion=?,"
        "cache_key=?,ai_claims_run_ids=?,created_at=?,reused_from_run_id=?",
        (bear, quality, thesis, "Committee conclusion marker", committee_cache, claims, FINISH, "prior-committee"),
    )
    conn.execute(
        "INSERT INTO committee_verdicts (run_id,ticker,bear_analyst_view,quality_analyst_view,investment_thesis,"
        "cache_key,created_at,ai_claims_run_ids) VALUES ('prior-committee','AAA',?,?,?,?,?,?)",
        (bear, quality, thesis, committee_cache, START, claims),
    )
    if run == "candidate":
        conn.execute("ALTER TABLE ai_analysis DROP COLUMN citations")
    conn.commit()
    conn.close()
    path.chmod(0o444)


@pytest.fixture
def synthetic_tier_b(tmp_path, synthetic_inputs):
    baseline, candidate, tier_a, _ = synthetic_inputs
    for name, database in zip(RUNS, (baseline, candidate)):
        _add_tier_b_tables(database, name)
    accepted = tmp_path / "mechanical" / "manifest.json"
    write_once(accepted, mechanical_manifest(repo_root=REPO_ROOT, baseline_db=baseline, candidate_db=candidate,
                                             benchmark_dir=tier_a))
    source = tmp_path / "tier-b-source"
    source.mkdir()
    (source / ".DS_Store").touch()
    (source / "README.md").touch()
    (source / "raw").mkdir()
    for index, company in enumerate((*COHORT, *EXCLUSIONS)):
        write_once(source / f"{company}.json", _source_record(company, index))
    private = tmp_path / "tier-b-output"
    accepted_outputs = tmp_path / "accepted-outputs"
    accepted_outputs.mkdir()
    config = {"mode": "development", "mechanical": str(accepted), "benchmark_directory": str(source),
              "mechanical_output_roots": [str(accepted_outputs)],
              "baseline_db": str(baseline), "candidate_db": str(candidate),
              "outputs": {"private_directory": str(private), "public_report": str(tmp_path / "public.json")}}
    selections = {}
    for key, companies in (("cohort", COHORT), ("human_cohort", HUMAN), ("exclusions", EXCLUSIONS)):
        file = tmp_path / f"{key}.txt"
        file.write_text("\n".join(companies) + "\n")
        selections[key] = str(file)
    approval = tmp_path / "approval.json"
    write_once(approval, {"approved_by": "Pete", "profile_sha256": support_ref(REPO_ROOT, "profile")["sha256"]})
    selections["profile_approval"] = str(approval)
    return config, selections, private


def _freeze(config, artifacts, home, status, previous=None, judging=None):
    manifest = build_manifest({**config, "status": status, "artifacts": artifacts, "judging": judging,
                               "previous": str(previous) if previous else None}, REPO_ROOT)
    path = home / f"{status}-manifest.json"
    write_once(path, manifest)
    return manifest, path


def _prepare(synthetic_tier_b):
    config, selections, private = synthetic_tier_b
    prepare({**config, **selections}, REPO_ROOT)
    artifacts = {**selections, **{key: str(private / f"{key.replace('_', '-')}.json")
                                for key in ("initial_themes", "inventory", "evidence_baseline", "evidence_candidate")}}
    data, path = _freeze(config, artifacts, private, "inputs_frozen")
    return config, artifacts, private, data, path


def _judge_config():
    runtime = {"client": "Codex", "client_version": "synthetic", "transport": "fixture"}
    return {"sessions": {f"judge_{index}": {"session": f"synthetic-judge-{index}", "model": "frozen-model",
                                            "runtime": runtime} for index in (1, 2)},
            "shuffle_seeds": {"judge_1": "1" * 64, "judge_2": "2" * 64}, "human_sampling_seed": "3" * 64}


def _output(packet, decision=NO_MATCH):
    name, reason = decision
    used = packet["claims"][0]["id"] if packet["claims"] and name == "Match" else None
    results = [{"theme_id": theme["id"], "claim_id": used if index == 0 else None,
                "decision": name if index == 0 else NO_MATCH[0], "reason": reason if index == 0 else NO_MATCH[1]}
               for index, theme in enumerate(packet["themes"])]
    return {"decisions": results, "unmatched_claim_ids": [claim["id"] for claim in packet["claims"] if claim["id"] != used]}


def _attempt(packet, judge, prompt, index, outcome, response):
    return {**{key: judge[key] for key in ("model", "runtime")}, "attempt": index, "timestamp": FINISH,
            "packet_sha256": digest(packet), "prompt_sha256": prompt, "outcome": outcome,
            "request_id": f"synthetic-{digest(packet)}-{index}", "response": response}


@pytest.fixture
def scoped_packet_setup(synthetic_tier_b):
    config, artifacts, private, data, previous = _prepare(synthetic_tier_b)
    execute("review-documents", data, REPO_ROOT)
    assert set(read_json(private / "review-filings.json").values()) == {"first section", "second section"}
    parents = read_json(private / "initial-themes.json")
    log = {"version": "tier-b-atomicity-v1", "source_sha256": file_hash(private / "initial-themes.json"),
           "auditor": "synthetic auditor", "session": "atomic", "entries": [
               {"parent_id": parent["id"], "action": "keep", "children": [], "reason": "Synthetic input"}
               for parent in parents]}
    selected = next(item for item in log["entries"] if next(parent for parent in parents if
                    parent["id"] == item["parent_id"])["section"] == "risk")
    selected.update(action="split", children=["Exposure to input swings.", "Exposure to end-market swings."])
    log_path = private / "atomicity-log.json"
    write_once(log_path, log)
    execute("freeze-themes", data, REPO_ROOT, str(log_path))
    artifacts.update(atomicity_log=str(log_path), atomic_themes=str(private / "atomic-themes.json"))
    data, previous = _freeze(config, artifacts, private, "themes_frozen", previous)
    verify_review_freeze(data, REPO_ROOT)
    atomic = read_json(private / "atomic-themes.json")
    assert len(atomic) == len(parents) + 1
    assert len([theme for theme in atomic if theme["parent_id"] == selected["parent_id"]]) == 2
    execute("review-input", data, REPO_ROOT)
    review_input = read_json(private / "review-input.json")
    assert all(name not in json.dumps(review_input) for name in ("baseline", "candidate", "cache_key", *RESTRICTED))
    reviews_ref = {}
    for slot in (1, 2):
        decisions = [
            {"theme_id": theme["id"], "bundle_id": bundle,
             "decision": "source_unclear" if bundle == NO_EVIDENCE else "available_from_10k",
             "reason": "insufficient_source_evidence" if bundle == NO_EVIDENCE else "explicit_in_frozen_filing"}
            for theme in review_input["themes"] for bundle in theme["bundle_ids"]
        ]
        review = {key: review_input[key] for key in ("theme_sha256", "evidence_sha256")}
        review.update(version="tier-b-source-review-v1", reviewer=f"reviewer-{slot}", session=f"review-{slot}",
                      decisions=decisions)
        path = private / f"source-{slot}.json"
        write_once(path, review)
        reviews_ref[f"scope_{slot}"] = str(path)
    binding = private / "scope-bindings.json"
    write_once(binding, reviews_ref)
    execute("scope-consensus", data, REPO_ROOT, str(binding))
    artifacts.update(**reviews_ref, scope_consensus=str(private / "scope-consensus.json"))
    data, previous = _freeze(config, artifacts, private, "scope_frozen", previous)
    verify_review_freeze(data, REPO_ROOT)
    execute("packets", data, REPO_ROOT)
    artifacts.update({f"packet_{run}": str(private / f"packet-{run}.json") for run in RUNS})
    return config, artifacts, private, previous


@pytest.mark.parametrize("edit", ("abstention", "claim_text"))
def test_judge_exchange_rejects_packet_edits_bound_by_ready_manifest(scoped_packet_setup, edit):
    config, artifacts, private, previous = scoped_packet_setup
    path = Path(artifacts["packet_baseline"])
    packets = read_json(path)
    sections = packets["companies"]["AAA"]
    original = sections["bull_thesis"]
    if edit == "abstention":
        sections["bull_thesis"] = {"bundle_id": original["bundle_id"], "abstention": "restricted_text"}
    else:
        original["claims"][0]["text"] = "Edited synthetic claim."
    path.write_text(json.dumps(packets), encoding="utf-8")

    ready, _ = _freeze(config, artifacts, private, "ready", previous, _judge_config())
    assert ready["artifacts"]["packet_baseline"]["sha256"] == file_hash(path)
    with pytest.raises(TierBError, match="packet content differs from immutable snapshot"):
        execute("judge-exchange", ready, REPO_ROOT, "judge_1")
    assert not (private / "judge-1-exchange.json").exists()


@pytest.fixture
def sampled_packet_setup(scoped_packet_setup):
    config, artifacts, private, previous = scoped_packet_setup
    judging = _judge_config()
    data, previous = _freeze(config, artifacts, private, "ready", previous, judging)
    with pytest.raises(TierBError, match="out of phase"):
        execute("report", data, REPO_ROOT)
    exchanges = []
    for index in (1, 2):
        slot = f"judge_{index}"
        execute("judge-exchange", data, REPO_ROOT, slot)
        exchange = read_json(private / f"judge-{index}-exchange.json")
        exchanges.append(exchange)
        serialized = json.dumps([{key: value for key, value in packet.items() if key != "output_schema"}
                                 for packet in exchange])
        assert all(marker not in serialized for marker in (*RESTRICTED, "Synthetic AAA", "AAA", "baseline", "candidate",
                                                            "Wide rating marker", "Component grade marker", "refs:",
                                                            "/synthetic/private", "scope_consensus", "ai_conclusion"))
        # Five AI assignments plus three independently evaluated committee channels per available run.
        assert len(exchange) == 11
        judge = judging["sessions"][slot]
        packet_records = [{"packet_sha256": digest(packet), "attempts": [
            _attempt(packet, judge, data["judging"]["prompt"]["sha256"], 1, "valid", json.dumps(_output(packet)))]}
            for packet in exchange]
        receipts = {"version": "tier-b-judge-receipts-v1", "judge_slot": slot, **judge, "exchange_sha256": digest(exchange), "entries": packet_records}
        file = private / f"{slot}-receipts.json"
        write_once(file, receipts)
        artifacts[slot] = str(file)
    assert exchanges[0] != exchanges[1]
    data, previous = _freeze(config, artifacts, private, "judged", previous, judging)
    execute("reconcile", data, REPO_ROOT)
    assert not (private / "company-summary.json").exists()
    assert not Path(config["outputs"]["public_report"]).exists()
    artifacts.update(consensus=str(private / "consensus.json"), sample=str(private / "sample.json"))
    data, previous = _freeze(config, artifacts, private, "sampled", previous, judging)
    execute("human-input", data, REPO_ROOT)
    cases = read_json(private / "human-input.json")
    assert all("category" not in case and "decision" not in case for case in cases)
    sample = read_json(private / "sample.json")
    stable = {item["id"]: item["theme_id"] for item in sample["decisions"]}
    for case in (item for item in cases if item["kind"] == "match"):
        assert case["theme_id"] in {item["id"] for item in case["packet"]["themes"]}
        assert case["theme_id"] != stable[case["id"]]
    consensus = read_json(private / "consensus.json")["units"]
    scope = {(row["theme_id"], row["bundle_id"]): row["decision"]
             for row in read_json(private / "scope-consensus.json")["decisions"]}
    return config, artifacts, private, data, previous, sample, consensus, scope


def _initial_review(private, sample, consensus, scope, *, systematic_defect=False):
    records = []
    for item in sample["decisions"]:
        action = (scope[(item["theme_id"], item["scope_id"])] if item["kind"] == "source_scope" else
                  next(row["decision"] for row in consensus[item["scope_id"]]["decisions"]
                       if row["theme_id"] == item["theme_id"]))
        records.append({"id": item["id"], "decision": action, "reason": "Synthetic agreement.", "claim_id": None})
    return {"version": "tier-b-human-review-v1", "reviewer": "synthetic human",
            "session": "human", "sample_sha256": file_hash(private / "sample.json"),
            "systematic_defect": systematic_defect, "decisions": records}


def test_synthetic_end_to_end_respects_order_and_roles(sampled_packet_setup):
    config, artifacts, private, _, previous, sample, consensus, scope = sampled_packet_setup
    judging = _judge_config()
    human_path = private / "human-decisions.json"
    write_once(human_path, _initial_review(private, sample, consensus, scope))
    artifacts["human_decisions"] = str(human_path)
    _, previous = _freeze(config, artifacts, private, "human_frozen", previous, judging)
    expansion = private / "human-expansion.json"
    write_once(expansion, {"version": "tier-b-human-expansion-v1", "initial_sha256": file_hash(human_path),
                           "expansion_cohort": [], "decisions": []})
    artifacts["human_expansion"] = str(expansion)
    data, _ = _freeze(config, artifacts, private, "validated", previous, judging)
    execute("report", data, REPO_ROOT)
    report = read_json(private / "summary.json")
    assert report["sections"]["moat"]["runs"]["baseline"]["full_benchmark"]["scored_companies"] == 1
    assert report["sections"]["management_quality"]["classification"] == "secondary"
    assert report["sections"]["moat_contradictions"]["classification"] == "diagnostic"
    assert report["sections"]["bear"]["runs"]["candidate"]["reused_committee_packets"] == 1
    public = read_json(Path(config["outputs"]["public_report"]))
    assert "suppressed_lt_5" in json.dumps(public) and "AAA" not in json.dumps(public)
    assert file_hash(Path(config["mechanical"])) == data["mechanical"]["sha256"]
    assert (private / "receipt.json").is_file()


def test_inventory_uses_cohort_and_preserves_shape_variants(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    inv, records = inventory(Path(config["benchmark_directory"]), COHORT, EXCLUSIONS)
    assert len(inv["records"]) == 26
    assert [row["ticker"] for row in inv["records"]] == sorted((*COHORT, *EXCLUSIONS))
    assert sum(row["coverage"] == "quantitative_only" for row in inv["records"]) == 2
    assert all(row["scoring"]["status"] is None for row in records.values())
    assert "analyst_note" not in records["AAA"] and len(records["AAA"]["analyst_notes"]) == 1
    assert records["AAA"]["captured_values"] == {"price": RESTRICTED[0]}
    assert RESTRICTED[0] not in json.dumps(inv)
    bad = _source_record("AAA", 0)
    bad["scoring"]["status"] = None
    with pytest.raises(TierBError, match="ambiguous"):
        normalize_record(bad)
    bad["surprise"] = "Private arbitrary value"
    with pytest.raises(TierBError, match="shape") as error:
        normalize_record(bad)
    assert "arbitrary" not in str(error.value)


@pytest.mark.parametrize("mutate", [
    lambda item: item.update(extra="hidden"),
    lambda item: item["specs"]["base"].update(extra="hidden"),
    lambda item: item["specs"]["amendment_2"].update(status="draft"),
    lambda item: item["specs"]["tier_b"]["checksum"].update(sha256="a" * 64),
    lambda item: item["mechanical"].update(sha256="A" * 64),
    lambda item: item["artifacts"]["cohort"].update(path="relative"),
    lambda item: item["artifacts"].pop("inventory"),
    lambda item: item["artifacts"].update(packet_baseline={}),
    lambda item: item.update(status="scope_frozen"),
    lambda item: item.update(judging={}),
    lambda item: item.update(previous={}),
    lambda item: item["run_sets"]["baseline"]["runs"].update(screen="different"),
    lambda item: item["run_sets"]["baseline"]["database"].update(path="/tmp/moat.db"),
    lambda item: item["run_sets"]["candidate"].update(unknown=1),
    lambda item: item["profile"].update(sha256="1" * 64),
    lambda item: item["harness"].update(git_commit="malformed"),
    lambda item: item["harness"]["runtime"].update(extra="hidden"),
    lambda item: item["outputs"].update(private_directory=str(REPO_ROOT / "private-output")),
    lambda item: item["outputs"].update(public_report=item["mechanical"]["path"]),
])
def test_manifest_rejects_invalid_structure(synthetic_tier_b, mutate):
    _, _, _, valid, _ = _prepare(synthetic_tier_b)
    invalid = deepcopy(valid)
    mutate(invalid)
    with pytest.raises(TierBError):
        validate_manifest(invalid, REPO_ROOT)


def test_manifest_detects_snapshot_sidecars_mutability_hash_and_cohort_line_endings(synthetic_tier_b):
    _, _, _, manifest, _ = _prepare(synthetic_tier_b)
    database = Path(manifest["run_sets"]["baseline"]["database"]["path"])
    database.chmod(0o644)
    with pytest.raises(TierBError, match="mutable"):
        validate_manifest(manifest, REPO_ROOT)
    database.chmod(0o444)
    journal = Path(str(database) + "-journal")
    journal.touch()
    with pytest.raises(TierBError, match="sidecars"):
        validate_manifest(manifest, REPO_ROOT)
    journal.unlink()
    cohort = Path(manifest["artifacts"]["cohort"]["path"])
    cohort.write_text("\n".join(reversed(COHORT)) + "\n")
    with pytest.raises(TierBError, match="hash mismatch"):
        validate_manifest(manifest, REPO_ROOT)
    for raw in (b"AAA\r\n", b"AAA", b"AAA\nBBB\n", b"aaa\n"):
        with pytest.raises(TierBError):
            cohort_file(raw, 1)


def test_lineage_packets_deduplicate_and_use_only_selected_statement_text(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    packets = {}
    patterns = redactions(NAMES)
    for run in RUNS:
        with ImmutableDatabase(Path(config[f"{run}_db"]), f"{run}-v1") as db:
            evidence = index_run(db, run, COHORT)
            row = evidence["companies"]["AAA"]
            assert row["analysis"]["moat"]["reuse_chain"] == ["reused-2", "reused-1", "root"]
            assert row["analysis"]["moat"]["claims_run_id"] == "root"
            assert [d["filing_document_id"] for d in row["analysis"]["moat"]["documents"]] == [1, 2]
            assert {d["form_type"] for d in row["analysis"]["moat"]["documents"]} == {"10-K"}
            packets[run] = build_packets(db.conn, evidence, patterns, repo=REPO_ROOT)
            assert packets[run] == build_packets(db.conn, evidence, patterns, repo=REPO_ROOT)
            validate_packets(packets[run], evidence, COHORT)
            channels = packets[run]["companies"]["AAA"]
            assert channels["moat"]["claims"][0]["text"] == "[company] locks in repeat demand."
            assert channels["moat"]["insufficient_evidence"] == 1
            assert channels["bear"]["claims"][0]["text"] == "Demand might fall."
            assert channels["management_quality"]["claims"][0]["text"] == "Reinvestment continues."
            assert channels["bull_thesis"]["claims"][0]["text"] == "U.S. volume expands 2.5% annually."
            assert channels["bear"]["lineage"]["reuse_chain"][1] == "prior-committee"
            assert packets[run]["companies"]["BBB"]["bear"]["abstention"] == "missing_verdict"
            assert "Excluded uncertainty text" not in json.dumps(packets[run])
            broken = deepcopy(packets[run])
            broken["companies"]["AAA"]["bear"]["claims"][0]["severity"] = "high"
            with pytest.raises(TierBError, match="fields"):
                validate_packets(broken, evidence, COHORT)
    themes = [{"ticker": "AAA", "section": "moat", "id": digest("theme"), "text": "Synthetic AAA has repeat demand."}]
    units, links = packet_plan(packets, themes, patterns)
    assert len(units) == 1 and links[0]["unit"] == links[1]["unit"]
    assert packets["baseline"]["companies"]["AAA"]["bear"]["claims"][0]["id"] != (
        packets["candidate"]["companies"]["AAA"]["bear"]["claims"][0]["id"]
    )


@pytest.mark.parametrize("text", ["## VERDICT\ntext", "Overall score: 90/100", "SEVERITY: high", "STATUS: Reject",
                                 "captured_values", "ai_conclusion", "raw_persona_response", "/home/synthetic/private.json"])
def test_text_boundary_rejects_control_and_private_paths(text):
    with pytest.raises(TierBError, match="restricted metadata"):
        blind_text(text, "AAA", redactions(NAMES))


def test_statement_segmentation_is_versioned_and_deterministic():
    assert split_thesis("U.S. volume rose 2.5% annually. Demand rose.\n- Third point. [refs: 3]") == [
        "U.S. volume rose 2.5% annually.", "Demand rose.", "Third point.",
    ]


def _blinded_fixture():
    units = {digest(["unit", index]): {
        "company": "AAA", "channel": "moat",
        "claims": [{"id": digest(["claim", pos]), "text": "Claim wording"} for pos in range(10)],
        "themes": [{"id": digest(["theme", pos]), "text": "Theme wording"} for pos in range(10)],
    } for index in range(10)}
    return units


def test_blinding_is_deterministic_and_independent():
    units = _blinded_fixture()
    first, first_keys = blind_exchange(units, "1" * 64)
    second, second_keys = blind_exchange(units, "2" * 64)
    assert (first, first_keys) == blind_exchange(dict(reversed(list(units.items()))), "1" * 64)
    first_order = [binding.unit_id for binding in first_keys.values()]
    second_order = [binding.unit_id for binding in second_keys.values()]
    assert set(first_order) == set(second_order) == set(units)
    assert first_order != second_order
    left = first_keys[digest(first[0])]
    same_unit = next(packet for packet in second if second_keys[digest(packet)].unit_id == left.unit_id)
    right = second_keys[digest(same_unit)]
    assert list(left.theme_ids.values()) != list(right.theme_ids.values())
    assert list(left.claim_ids.values()) != list(right.claim_ids.values())
    assert not (left.theme_ids.keys() & right.theme_ids.keys() or left.claim_ids.keys() & right.claim_ids.keys())
    assert first[0]["company_alias"] != same_unit["company_alias"]
    assert first[0]["run_alias"] != same_unit["run_alias"]


@pytest.mark.parametrize("mutate", [
    lambda out, p: out.update(confidence=0.9),
    lambda out, p: out["decisions"][0].update(confidence=0.9),
    lambda out, p: out["decisions"].pop(),
    lambda out, p: out["decisions"][1].update(theme_id=p["themes"][0]["id"]),
    lambda out, p: out["decisions"][0].update(theme_id=digest("alien")),
    lambda out, p: out["decisions"][0].update(claim_id=digest("alien")),
    lambda out, p: out["decisions"][0].update(claim_id=None),
    lambda out, p: out["decisions"][0].update(reason="topic_overlap_only"),
    lambda out, p: out["decisions"][1].update(reason="contradicts_benchmark_theme"),
    lambda out, p: out["decisions"][1].update(claim_id=p["claims"][0]["id"], decision="Match", reason="equivalent_wording"),
    lambda out, p: out["unmatched_claim_ids"].append(p["claims"][0]["id"]),
    lambda out, p: out["unmatched_claim_ids"].append(out["unmatched_claim_ids"][0]),
    lambda out, p: out["unmatched_claim_ids"].pop(),
])
def test_strict_judge_output_validation(mutate):
    packet = blind_exchange(_blinded_fixture(), "1" * 64)[0][0]
    output = _output(packet, MATCH)
    assert validate_output(output, packet) == output
    mutate(output, packet)
    with pytest.raises(TierBError):
        validate_output(output, packet)


@pytest.mark.parametrize("first,second", list(itertools.product(REASONS, repeat=2)))
def test_all_consensus_decision_combinations(first, second):
    claim = digest("synthetic claim")
    theme = digest("synthetic theme")

    def result(decision):
        return {"decision": {"decisions": [{"theme_id": theme, "claim_id": claim if decision == "Match" else None,
                                           "decision": decision, "reason": REASONS[decision][0]}],
                             "unmatched_claim_ids": [] if decision == "Match" else [claim]}}

    outcome = reconcile({"unit": result(first)}, {"unit": result(second)})["unit"]
    expected = first if first == second and first != "Unclear" else "Unresolved"
    assert outcome["decisions"][0]["decision"] == expected
    assert outcome["unmatched_claim_ids"] == ([] if expected == "Match" else [claim])


def test_different_match_edges_are_unresolved_and_contradictions_are_diagnostic():
    packet = blind_exchange(_blinded_fixture(), "1" * 64)[0][0]
    first = _output(packet, MATCH)
    second = deepcopy(first)
    second["decisions"][0]["claim_id"] = packet["claims"][1]["id"]
    second["unmatched_claim_ids"][0] = packet["claims"][0]["id"]
    one = reconcile({"unit": {"decision": first}}, {"unit": {"decision": second}})["unit"]
    theme = first["decisions"][0]["theme_id"]
    assert next(row for row in one["decisions"] if row["theme_id"] == theme)["decision"] == "Unresolved"
    contradiction = _output(packet)
    contradiction["decisions"][0].update(reason="contradicts_benchmark_theme", claim_id=packet["claims"][0]["id"])
    validate_output(contradiction, packet)
    two = reconcile(*({"unit": {"decision": contradiction}} for _ in range(2)))["unit"]
    row = next(result for result in two["decisions"] if result["theme_id"] == theme)
    assert row["decision"] == "No match" and row["contradictions"] == [packet["claims"][0]["id"]] * 2
    assert len(two["unmatched_claim_ids"]) == len(packet["claims"])
    failure = reconcile({"unit": {"decision": None}}, {"unit": {"decision": second}})["unit"]
    assert failure["status"] == "abstain_judge_failure"


def test_retry_permits_same_input_only_and_stops_on_first_valid_output():
    packet = blind_exchange(_blinded_fixture(), "1" * 64)[0][0]
    judge = _judge_config()["sessions"]["judge_1"]
    config = {"prompt": {"sha256": PROMPT_HASH}}
    transport = _attempt(packet, judge, PROMPT_HASH, 1, "transport_failure", None)
    malformed = _attempt(packet, judge, PROMPT_HASH, 1, "schema_invalid", '{"private":"marker"}')
    invalid_second = _attempt(packet, judge, PROMPT_HASH, 2, "schema_invalid", "{")
    valid_response = json.dumps(_output(packet))
    valid = _attempt(packet, judge, PROMPT_HASH, 2, "valid", valid_response)
    for first in (transport, malformed):
        result, audit = _check_attempts([first, valid], packet, judge, config)
        assert result == json.loads(valid_response)
        assert "response" not in audit[0] and "response_sha256" in audit[0]
    assert _check_attempts([transport, invalid_second], packet, judge, config)[0] is None
    for value in ([], [transport], [transport, valid, valid],
                  [{**valid, "attempt": 1}, valid], [transport, {**valid, "model": "other"}],
                  [transport, {**valid, "prompt_sha256": "b" * 64}],
                  [transport, {**valid, "packet_sha256": "b" * 64}],
                  [transport, {**valid, "outcome": "schema_invalid"}]):
        with pytest.raises(TierBError):
            _check_attempts(value, packet, judge, config)


def test_source_scope_agreement_disagreement_mixed_and_reasons():
    theme, bundle, thash, ehash = (digest(label) for label in ("theme", "bundle", "themes", "evidence"))

    def review(index, decision, reason):
        return {"version": "tier-b-source-review-v1", "reviewer": f"synthetic reviewer {index}",
                "session": f"synthetic session {index}", "theme_sha256": thash, "evidence_sha256": ehash,
                "decisions": [{"theme_id": theme, "bundle_id": bundle, "decision": decision, "reason": reason}]}

    available = ("available_from_10k", "explicit_in_frozen_filing")
    other = ("available_from_10k", "reasonably_inferable_from_frozen_filing")
    unavailable = ("not_available_from_10k", "requires_later_event")
    mixed = ("mixed", "compound_source_boundary")
    for first, second, expected in ((available, other, "available_from_10k"), (unavailable, unavailable, unavailable[0]),
                                     (available, unavailable, "source_unclear"), (mixed, mixed, "source_unclear")):
        result = source_consensus({(theme, bundle)}, [review(1, *first), review(2, *second)], thash, ehash)
        assert result["decisions"][0]["decision"] == expected
        assert result["decisions"][0]["reviews"] == [list(first), list(second)]
    for reviews in ([review(1, *available), review(1, *available)],
                    [review(1, *available), review(2, available[0], unavailable[1])],
                    [review(1, *available), {**review(2, *available), "decisions": []}]):
        with pytest.raises(TierBError):
            source_consensus({(theme, bundle)}, reviews, thash, ehash)


def _scoring_example():
    theme_ids = [digest(name) for name in ("matched", "unavailable", "unclear")]
    bundle = digest("10-K")
    link = {"run": "baseline", "company": "AAA", "channel": "moat", "bundle_id": bundle,
            "unit": "one", "theme_ids": theme_ids, "abstention": None, "insufficient_evidence": 1, "committee_reused": None}
    outcomes = [
        {"theme_id": theme, "decision": status, "contradictions": [],
         "claim_id": digest("synthetic human match") if status == "Match" else None}
        for theme, status in zip(theme_ids, ("Match", "No match", "Unresolved"))
    ]
    scope = {(theme, bundle): code for theme, code in
             zip(theme_ids, ("available_from_10k", "not_available_from_10k", "available_from_10k"))}
    consensus = {"one": {"status": "scored", "decisions": outcomes, "unmatched_claim_ids": ["ghost"]}}
    return link, consensus, scope


def test_recall_bounds_unmatched_abstentions_and_paired_cohorts():
    link, consensus, scope = _scoring_example()
    links = [link, {**link, "run": "candidate", "unit": None, "abstention": "missing_analysis"},
             {**link, "channel": "management_quality"}]
    rows = company_rows(links, consensus, scope)
    assert rows[0]["full_benchmark"]["lower"] == pytest.approx(1 / 3)
    assert rows[0]["full_benchmark"]["upper"] == pytest.approx(2 / 3)
    assert rows[0]["addressable_10k"]["lower"] == 0.5
    assert rows[0]["addressable_10k"]["upper"] == 1
    assert rows[0]["scope_counts"]["Not available from the 10-K"] == 1
    assert rows[0]["unmatched_moat_claims"] == 1
    assert rows[1]["full_benchmark"]["eligible_themes"] == 3 and rows[1]["full_benchmark"]["lower"] is None
    summary = aggregate(rows, EXCLUSIONS)
    assert summary["sections"]["moat"]["exits"] == 1
    assert summary["sections"]["moat"]["paired"]["baseline"]["companies"] == 0
    assert summary["sections"]["management_quality"]["runs"]["baseline"]["full_benchmark"]["scored_themes"] == 3
    assert summary["quantitative_only_exclusions"] == 2


def test_sampling_deduplicates_ai_units_and_selects_ten_percent_before_report():
    link, consensus, scope = _scoring_example()
    links = []
    all_results = {}
    for index in range(1, 13):
        results = deepcopy(consensus["one"])
        results["decisions"] = [{**row, "theme_id": digest([row["theme_id"], index])} for row in results["decisions"]]
        unit = f"unit-{index}"
        all_results[unit] = results
        for old, new in zip(link["theme_ids"], (row["theme_id"] for row in results["decisions"])):
            scope[(new, link["bundle_id"])] = scope[(old, link["bundle_id"])]
        for run in RUNS:
            links.append({**link, "run": run, "unit": unit, "company": f"Synthetic-{index}",
                          "theme_ids": [row["theme_id"] for row in results["decisions"]]})
    sample = audit_sample(links, all_results, scope, ["Synthetic-1"], "3" * 64)
    assert sample == audit_sample(list(reversed(links)), all_results, scope, ["Synthetic-1"], "3" * 64)
    counts = {kind: sum(row["category"] == kind for row in sample["decisions"])
              for kind in ("full_company", "unresolved", "random_consensus")}
    assert counts == {"full_company": 6, "unresolved": 11, "random_consensus": 3}


def test_public_projection_secondary_suppression_and_allowlist():
    link, consensus, scope = _scoring_example()
    rows = company_rows([{**link, "company": company} for company in COHORT[:5]], consensus, scope)
    summary = aggregate(rows, EXCLUSIONS)
    summary["unexpected"] = "proprietary marker"
    summary["sections"]["moat"]["runs"]["baseline"]["secret"] = "other private marker"
    out = public_report(summary, rows)
    serialized = json.dumps(out)
    assert "proprietary marker" not in serialized and "other private marker" not in serialized
    assert out["sections"]["moat"]["baseline"]["full_benchmark"]["macro_lower"] == "withheld_secondary_suppression"
    assert out["sections"]["moat"]["baseline"]["addressable_10k"]["macro_upper"] == "suppressed_lt_5"


def test_atomic_write_is_repeatable_and_disclosure_safe(tmp_path, monkeypatch, capsys):
    path = tmp_path / "private-marker.json"
    payload = {"field": "synthetic-private-text"}
    write_once(path, payload)
    write_once(path, payload)
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(TierBError, match="already frozen"):
        write_once(path, {"field": "another private value"})
    assert read_json(path) == payload
    binary = tmp_path / "another-private-artifact.json"

    def denied(*args):
        raise OSError("sensitive input path")

    monkeypatch.setattr("moat.evals.tier_b.workflow.os.link", denied)
    assert cli._run(lambda: write_once(binary, payload)) == 1
    output = capsys.readouterr()
    assert "sensitive" not in output.err and "private-marker" not in output.err
    assert not binary.exists()
    assert not list(tmp_path.glob(".tier-b-*.tmp"))
    for raw in (b'{"private":1,"private":2}', b'{"other":NaN}', b'{"secret":broken}'):
        with pytest.raises(TierBError) as failure:
            decode_json(raw)
        assert "private" not in str(failure.value)


def test_filing_index_uses_bound_amendment_only_and_checks_request_digest(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    db = Path(config["baseline_db"])
    db.chmod(0o644)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("UPDATE analysis_attempts SET document_map = '{\"0\":3}', accession_number = 'filing-amendment'")
        root = dict(conn.execute("SELECT * FROM ai_analysis WHERE run_id='root' AND analysis_type='moat'").fetchone())
        assert root["cache_key"] != PROMPT_HASH
        with pytest.raises(TierBError, match="no verifiable"):
            index_documents(conn, root)
        root["cache_key"] = compute_bundle_key([sha256_text("not bound")], PROMPT_HASH, root["model"],
                                              "synthetic-norm", root["prompt_version"])
        indexed = index_documents(conn, root)
        assert [document["form_type"] for document in indexed["documents"]] == ["10-K/A"]
        assert indexed["request_attempts"][0]["accession_number"] == "filing-amendment"


def test_as_of_binding_uses_historical_ai_instead_of_current(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    database = Path(config["baseline_db"])
    database.chmod(0o644)
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE ai_analysis SET is_current=0")
        conn.execute(
            "INSERT INTO ai_analysis (run_id,ticker,analysis_type,content,citations,model,prompt_version,"
            "cache_key,claim_coverage,created_at) SELECT 'later',ticker,analysis_type,content,citations,model,"
            "prompt_version,?,1,? FROM ai_analysis WHERE run_id='root'", ("f" * 64, "2026-02-01T00:00:00Z"),
        )
    database.chmod(0o444)
    with ImmutableDatabase(database, "baseline-v1") as db:
        idx = index_run(db, "baseline", COHORT)["companies"]["AAA"]
    assert idx["analysis"]["moat"]["analysis_run_id"] == "reused-2"
    assert idx["committee"]["reuse_chain"][1] == "prior-committee"


def test_human_expansion_preserves_machine_records():
    link, consensus, scope = _scoring_example()
    alias = digest("synthetic review alias")
    claim_aliases = {"one": {alias: digest("synthetic human match")}}
    sample = audit_sample([link], consensus, scope, ["AAA"], "3" * 64)
    match_by_id = {row["theme_id"]: row["decision"] for row in consensus["one"]["decisions"]}
    observed = []
    for item in sample["decisions"]:
        decision = scope[(item["theme_id"], item["scope_id"])] if item["kind"] == "source_scope" else match_by_id[item["theme_id"]]
        observed.append({"id": item["id"], "decision": decision, "reason": "synthetic",
                         "claim_id": alias if decision == "Match" else None})
    record = {"version": "tier-b-human-review-v1", "reviewer": "synthetic", "session": "human-synthetic",
              "sample_sha256": PROMPT_HASH, "systematic_defect": True, "decisions": observed}
    initial, needed = verify_initial_human(record, sample, consensus, scope, PROMPT_HASH, claim_aliases)
    assert needed
    with pytest.raises(TierBError, match="expansion"):
        verify_expansion_cohort([], needed, COHORT, ("AAA",))
    companies = list(COHORT[1:9])
    verify_expansion_cohort(companies, needed, COHORT, ("AAA",))
    expansion = {"version": "tier-b-human-expansion-v1", "initial_sha256": digest(record),
                 "expansion_cohort": companies, "decisions": []}
    baseline = deepcopy(consensus)
    audited = verify_human_expansion(expansion, digest(record), initial, [], consensus, scope, claim_aliases)
    assert audited["expanded"] and audited["counts"]["match"]["audited"] == 3
    assert consensus == baseline
    match = next(item for item in observed if item["decision"] == "Match")
    match["claim_id"] = digest("synthetic human match")
    with pytest.raises(TierBError, match="unknown Tier B human claim alias"):
        verify_initial_human(record, sample, consensus, scope, PROMPT_HASH, claim_aliases)


def test_exchange_ids_are_opaque_to_public_cohort_and_run_inputs():
    text = "Repeat demand rises."
    item = "synthetic-1"
    stable_claim = identifier([SEGMENTATION_VERSION, COHORT[0], RUN_IDS["candidate"]["committee"], "bear", 2, digest(text)])
    stable_theme = identifier([PROFILE_VERSION, COHORT[0], "bear", item])
    unit = {"company": COHORT[0], "channel": "bear",
            "claims": [{"id": stable_claim, "text": text}], "themes": [{"id": stable_theme, "text": text}]}
    output, bindings = blind_exchange({digest("synthetic packet"): unit}, "1" * 64)
    packet = output[0]
    guessed_claims = {
        identifier([SEGMENTATION_VERSION, company, runs["committee"], "bear", order, digest(text)])
        for company, runs, order in itertools.product(COHORT, RUN_IDS.values(), range(1, 9))
    }
    guessed_themes = {identifier([PROFILE_VERSION, company, "bear", item]) for company in COHORT}
    assert stable_claim in guessed_claims and stable_theme in guessed_themes
    assert packet["claims"][0]["id"] not in guessed_claims
    assert packet["themes"][0]["id"] not in guessed_themes
    binding = bindings[digest(packet)]
    assert binding.claim_ids == {packet["claims"][0]["id"]: stable_claim}
    assert binding.theme_ids == {packet["themes"][0]["id"]: stable_theme}


def test_independent_ids_translate_match_contradiction_and_unmatched_for_consensus():
    unit_id = digest("match unit")
    matched_claim, opposing_claim = digest("match claim"), digest("opposing claim")
    matched_theme, opposed_theme = digest("match theme"), digest("opposed theme")
    units = {unit_id: {"company": "AAA", "channel": "moat",
                       "themes": [{"id": key, "text": "Theme"} for key in (matched_theme, opposed_theme)],
                       "claims": [{"id": key, "text": "Claim"} for key in (matched_claim, opposing_claim)]}}
    configuration = {**_judge_config(), "prompt": {"sha256": PROMPT_HASH}}
    imported = []
    for slot, judge in configuration["sessions"].items():
        packets, crosswalk = blind_exchange(units, configuration["shuffle_seeds"][slot])
        packet = packets[0]
        packet_hash = digest(packet)
        aliases = crosswalk[packet_hash]
        themes = {stable: alias for alias, stable in aliases.theme_ids.items()}
        claims = {stable: alias for alias, stable in aliases.claim_ids.items()}
        wire = {"decisions": [
            {"theme_id": themes[matched_theme], "claim_id": claims[matched_claim],
             "decision": "Match", "reason": "equivalent_wording"},
            {"theme_id": themes[opposed_theme], "claim_id": claims[opposing_claim],
             "decision": "No match", "reason": "contradicts_benchmark_theme"},
        ], "unmatched_claim_ids": [claims[opposing_claim]]}
        bad_wire = deepcopy(wire)
        bad_wire["decisions"][0]["theme_id"] = matched_theme
        receipt = {"version": "tier-b-judge-receipts-v1", "judge_slot": slot, **judge, "exchange_sha256": digest(packets), "entries": [
            {"packet_sha256": packet_hash, "attempts": [
                _attempt(packet, judge, PROMPT_HASH, 1, "schema_invalid", json.dumps(bad_wire)),
                _attempt(packet, judge, PROMPT_HASH, 2, "valid", json.dumps(wire)),
            ]}
        ]}
        result = import_judge(receipt, packets, crosswalk, configuration, slot)
        assert [attempt["outcome"] for attempt in result[unit_id]["attempts"]] == ["schema_invalid", "valid"]
        imported.append(result)
    merged = reconcile(*imported)[unit_id]
    decisions = {row["theme_id"]: row for row in merged["decisions"]}
    assert decisions[matched_theme]["decision"] == "Match"
    assert decisions[matched_theme]["claim_id"] == matched_claim
    assert decisions[opposed_theme]["contradictions"] == [opposing_claim, opposing_claim]
    assert merged["unmatched_claim_ids"] == [opposing_claim]


def test_redaction_preserves_ordinary_words_and_masks_contextual_short_tickers():
    patterns = redactions({"A": ["Agilent Technologies, Inc."], "IT": ["Synthetic Two"],
                           "TGT": ["Target Corporation"], "ZZZ": ["Synthetic ZZZ"]})
    text = "A new product lifts the price target. IT spending may rise."
    assert blind_text(text, "ZZZ", patterns) == text
    assert blind_text("A new product lifts the price target for ZZZ.", "ZZZ", patterns) == (
        "A new product lifts the price target for [company]."
    )
    assert blind_text("Target Corporation met Target's goals. NYSE: A. ticker:IT, $A.", "ZZZ", patterns) == (
        "[other company] met [other company]'s goals. [other company]. [other company], [other company]."
    )


def test_snapshot_staleness_is_private_metadata_not_a_historical_gate(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    db_path = Path(config["baseline_db"])
    db_path.chmod(0o644)
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE ai_analysis SET stale_analysis = 1 WHERE run_id = 'reused-2'")
    db_path.chmod(0o444)
    with ImmutableDatabase(db_path, "baseline-v1") as db:
        index = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, index, redactions(NAMES), repo=REPO_ROOT)
    ai = index["companies"]["AAA"]["analysis"]["moat"]
    assert ai["analysis_run_id"] == "reused-2"
    assert ai["stale_at_snapshot"] == {"reused-2": True, "reused-1": False, "root": False}
    assert "abstention" not in index["companies"]["AAA"]["committee"]
    assert packets["companies"]["AAA"]["bear"]["claims"]


@pytest.mark.parametrize(("update", "expected"), [
    ("UPDATE committee_verdicts SET quality_run_id = 'bad-quality' WHERE reused_from_run_id IS NOT NULL",
     "invalid_committee_provenance"),
    ("UPDATE committee_verdicts SET reused_from_run_id = run_id WHERE reused_from_run_id IS NOT NULL",
     "invalid_committee_provenance"),
    ("UPDATE committee_verdicts SET cache_key = :different_key", "invalid_committee_cache_bundle"),
    ("UPDATE committee_verdicts SET ai_claims_run_ids = :wrong_claims WHERE reused_from_run_id IS NOT NULL",
     "unbound_committee_analysis"),
])
def test_committee_provenance_abstentions_preserve_independent_ai(synthetic_tier_b, update, expected):
    config, _, _ = synthetic_tier_b
    db_path = Path(config["baseline_db"])
    db_path.chmod(0o644)
    with sqlite3.connect(db_path) as conn:
        conn.execute(update, {"different_key": "e" * 64,
                             "wrong_claims": json.dumps(dict.fromkeys(("moat", "management", "risk", "business_quality"),
                                                                      "different-claim-run"))})
    db_path.chmod(0o444)
    with ImmutableDatabase(db_path, "baseline-v1") as db:
        index = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, index, redactions(NAMES), repo=REPO_ROOT)
    candidate = packets["companies"]["AAA"]
    assert all(candidate[channel]["abstention"] == expected for channel in ("bear", "management_quality", "bull_thesis"))
    assert candidate["moat"]["claims"] and candidate["moat"]["lineage"]["claims_run_id"] == "root"


@pytest.mark.parametrize(("update", "expected"), [
    ("UPDATE committee_verdicts SET investment_thesis = 'Overall score: 90/100 — synthetic'", "restricted_text"),
    ("UPDATE committee_verdicts SET investment_thesis = NULL", "missing_statement_text"),
    ("UPDATE committee_verdicts SET investment_thesis = 'Source differs.' WHERE run_id = 'prior-committee'",
     "invalid_statement_provenance"),
])
def test_bad_thesis_abstains_without_suppressing_other_channels(synthetic_tier_b, update, expected):
    config, _, _ = synthetic_tier_b
    db_path = Path(config["candidate_db"])
    db_path.chmod(0o644)
    with sqlite3.connect(db_path) as conn:
        conn.execute(update)
        _add_bbb_ai(conn, RUN_IDS["candidate"]["committee"], combined=False)
    db_path.chmod(0o444)
    with ImmutableDatabase(db_path, "candidate-v1") as db:
        evidence = index_run(db, "candidate", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)
        validate_packets(packets, evidence, COHORT)
    company = packets["companies"]["AAA"]
    assert company["bull_thesis"]["abstention"] == expected
    assert company["bull_thesis"]["bundle_id"] != NO_EVIDENCE
    assert all(company[channel]["claims"] for channel in ("bear", "management_quality", "moat", "bull"))
    assert packets["companies"]["BBB"]["moat"]["claims"]


@pytest.mark.parametrize("update", [
    "DELETE FROM citations WHERE claim_id IN (SELECT claim_id FROM analysis_claims WHERE analysis_type = 'moat')",
    "UPDATE ai_analysis SET content = 'Different content.' WHERE analysis_type = 'moat' AND run_id = 'reused-2'",
])
def test_bad_ai_claim_packet_abstains_without_aborting_other_channels(synthetic_tier_b, update):
    config, _, _ = synthetic_tier_b
    db_path = Path(config["baseline_db"])
    db_path.chmod(0o644)
    with sqlite3.connect(db_path) as conn:
        conn.execute(update)
    db_path.chmod(0o444)
    with ImmutableDatabase(db_path, "baseline-v1") as db:
        evidence = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)
        validate_packets(packets, evidence, COHORT)
    company = packets["companies"]["AAA"]
    assert all(company[channel]["abstention"] == "invalid_claim_provenance"
               for channel in ("moat", "moat_sources", "moat_contradictions"))
    assert all(company[channel]["claims"] for channel in ("risk", "management", "bear", "bull_thesis"))


def _add_bbb_ai(conn, committee_run, combined):
    conn.execute(
        "INSERT INTO filings (accession_number,ticker,form_type,filing_date,period_of_report,document_url,retrieved_at) "
        "SELECT 'filing-bbb', 'BBB', form_type, filing_date, period_of_report, document_url, retrieved_at "
        "FROM filings WHERE accession_number='filing-old'"
    )
    conn.execute(
        "INSERT INTO filing_documents (filing_document_id,accession_number,section_id,norm_version,doc_sha256,"
        "char_length,extraction_method,section_confidence,local_path,created_at) "
        "SELECT filing_document_id + 3,'filing-bbb',section_id,norm_version,doc_sha256,char_length,extraction_method,"
        "section_confidence,local_path,created_at FROM filing_documents WHERE filing_document_id IN (1,2)"
    )
    source_text = "Synthetic BBB has repeat demand."
    conn.execute(
        "INSERT INTO ai_analysis (run_id,ticker,analysis_type,content,model,prompt_version,cache_key,"
        "claim_coverage,created_at) SELECT 'bbb-original','BBB',analysis_type,?,model,prompt_version,cache_key,1,? "
        "FROM ai_analysis WHERE ticker='AAA' AND run_id='root' AND analysis_type='moat'",
        (f"CLAIM: {source_text}", START),
    )
    inserted = conn.execute(
        "INSERT INTO analysis_claims (run_id,ticker,analysis_type,claim_order,claim_text,assertion_status) "
        "VALUES('bbb-original','BBB','moat',1,?,'asserted')", (source_text,),
    )
    conn.execute(
        "INSERT INTO citations (claim_id,accession_number,section_id,doc_sha256,norm_version,start_char,end_char,"
        "quote,quote_sha256,prefix,suffix,created_at) SELECT ?,'filing-bbb',section_id,doc_sha256,norm_version,"
        "0,1,'f',?,'','',? FROM filing_documents WHERE filing_document_id=4",
        (inserted.lastrowid, sha256_text("f"), START),
    )
    conn.execute(
        "INSERT INTO analysis_attempts (run_id,ticker,accession_number,model_id,prompt_sha256,protocol_version,"
        "document_map,outcome,created_at) SELECT 'bbb-original','BBB','filing-bbb',model_id,prompt_sha256,protocol_version,"
        "'{\"0\":4,\"1\":5}','persisted',? FROM analysis_attempts WHERE run_id='root'",
        (START,),
    )
    copies = [("bbb-copy", "2026-01-01T00:01:50Z")]
    if combined:
        copies.extend(((committee_run, "2026-01-01T00:02:10Z"), ("other-ai", "2026-01-01T00:02:20Z")))
    for run_id, created_at in copies:
        conn.execute(
            "INSERT INTO ai_analysis (run_id,ticker,analysis_type,content,model,prompt_version,cache_key,"
            "reused_from_run_id,claim_coverage,created_at) SELECT ?,ticker,analysis_type,content,model,prompt_version,"
            "cache_key,run_id,1,? FROM ai_analysis WHERE run_id='bbb-original'", (run_id, created_at),
        )
        conn.execute(
            "INSERT INTO analysis_attempts (run_id,ticker,accession_number,model_id,prompt_sha256,protocol_version,"
            "document_map,outcome,created_at) SELECT ?,ticker,accession_number,model_id,prompt_sha256,protocol_version,"
            "'{}','persisted',? FROM analysis_attempts WHERE run_id='bbb-original'", (run_id, created_at),
        )


@pytest.mark.parametrize("combined", (False, True))
def test_missing_verdict_preserves_ai_from_production_shaped_cache(synthetic_tier_b, combined):
    config, _, _ = synthetic_tier_b
    db_path = Path(config["candidate_db"])
    committee_run = RUN_IDS["candidate"]["committee"]
    db_path.chmod(0o644)
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE pipeline_runs SET completed_at = ? WHERE run_id = ?", (FINISH, committee_run))
        _add_bbb_ai(conn, committee_run, combined)
    db_path.chmod(0o444)
    with ImmutableDatabase(db_path, "candidate-v1") as db:
        evidence = index_run(db, "candidate", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)
    company = packets["companies"]["BBB"]
    assert company["bear"]["abstention"] == "missing_verdict"
    assert company["moat"]["claims"][0]["text"] == "[company] has repeat demand."
    ai = company["moat"]["lineage"]
    assert ai["reuse_chain"] == [committee_run if combined else "bbb-copy", "bbb-original"]
    assert [doc["filing_document_id"] for doc in ai["documents"]] == [4, 5]


def test_reconciliation_rejects_receipts_for_edited_packets(scoped_packet_setup):
    config, artifacts, private, previous = scoped_packet_setup
    path = Path(artifacts["packet_baseline"])
    altered = read_json(path)
    altered["companies"]["AAA"]["bull_thesis"]["claims"][0]["text"] = "Edited synthetic statement."
    path.write_text(json.dumps(altered), encoding="utf-8")
    judging = _judge_config()
    ready, previous = _freeze(config, artifacts, private, "ready", previous, judging)
    with pytest.raises(TierBError, match="packet content differs"):
        execute("judge-exchange", ready, REPO_ROOT, "judge_1")
    packets = {run: read_json(Path(artifacts[f"packet_{run}"])) for run in RUNS}
    themes = read_json(Path(artifacts["atomic_themes"]))
    units, _ = packet_plan(packets, themes, redactions({company: [f"Synthetic {company}"] for company in COHORT}))
    for slot, judge in judging["sessions"].items():
        exchange, _ = blind_exchange(units, judging["shuffle_seeds"][slot])
        write_once(private / f"{slot.replace('_', '-')}-exchange.json", exchange)
        receipts = private / f"{slot}-receipts.json"
        write_once(receipts, {"version": "tier-b-judge-receipts-v1", "judge_slot": slot, **judge,
                              "exchange_sha256": digest(exchange), "entries": [
            {"packet_sha256": digest(packet), "attempts": [
                _attempt(packet, judge, ready["judging"]["prompt"]["sha256"], 1, "valid", json.dumps(_output(packet)))
            ]} for packet in exchange
        ]})
        artifacts[slot] = str(receipts)
    judged, _ = _freeze(config, artifacts, private, "judged", previous, judging)
    with pytest.raises(TierBError, match="packet content differs"):
        execute("reconcile", judged, REPO_ROOT)
    assert not (private / "consensus.json").exists()
    assert not (private / "sample.json").exists()


def test_both_review_exports_reject_substituted_filing_before_publication(synthetic_tier_b):
    config, selections, private = synthetic_tier_b
    prepare({**config, **selections}, REPO_ROOT)
    artifacts = {**selections, **{key: str(private / f"{key.replace('_', '-')}.json")
                                for key in ("initial_themes", "inventory", "evidence_baseline", "evidence_candidate")}}
    evidence_path = Path(artifacts["evidence_baseline"])
    forged = read_json(evidence_path)
    doc = forged["companies"]["AAA"]["analysis"]["moat"]["documents"][0]
    non_filing = private / "synthetic-non-filing.txt"
    secret = "Synthetic text outside the filing evidence."
    non_filing.write_text(secret, encoding="utf-8")
    doc.update(local_path=str(non_filing), doc_sha256=sha256_text(secret), char_length=len(secret))
    evidence_path.write_text(json.dumps(forged), encoding="utf-8")

    initial, previous = _freeze(config, artifacts, private, "inputs_frozen")
    with pytest.raises(TierBError, match="evidence lineage differs"):
        execute("review-documents", initial, REPO_ROOT)
    assert not (private / "review-filings.json").exists()

    parents = read_json(Path(artifacts["initial_themes"]))
    source_hash = file_hash(Path(artifacts["initial_themes"]))
    log = {"version": "tier-b-atomicity-v1", "source_sha256": source_hash, "auditor": "reviewer",
           "session": "synthetic", "entries": [
               {"parent_id": row["id"], "action": "keep", "children": [], "reason": "Synthetic"}
               for row in parents]}
    frozen = freeze_themes(parents, log, source_hash)
    write_once(private / "atomicity-log.json", log)
    write_once(private / "atomic-themes.json", frozen)
    artifacts.update(atomicity_log=str(private / "atomicity-log.json"), atomic_themes=str(private / "atomic-themes.json"))
    themes, _ = _freeze(config, artifacts, private, "themes_frozen", previous)
    with pytest.raises(TierBError, match="evidence lineage differs"):
        execute("review-input", themes, REPO_ROOT)
    assert not (private / "review-input.json").exists()


def test_both_judge_exchanges_mask_free_form_identity_and_preserve_ordinary_words(scoped_packet_setup):
    _, artifacts, _, _ = scoped_packet_setup
    packets = {run: read_json(Path(artifacts[f"packet_{run}"])) for run in RUNS}
    themes = read_json(Path(artifacts["atomic_themes"]))
    theme = next(row for row in themes if row["ticker"] == "AAA" and row["section"] == "bull")
    public_run = RUN_IDS["candidate"]["committee"]
    theme["text"] = f"A new product lifts the price target. Retailer target reported volume in {public_run.lower()}."
    claim = packets["candidate"]["companies"]["AAA"]["bull_thesis"]["claims"][0]
    claim["text"] = f"TARGET announced a volume increase in {public_run}. A new product lifts the price target."
    patterns = redactions({"AAA": ["Target Corporation"], "A": ["Synthetic One"]})
    units, _ = packet_plan(packets, themes, patterns)
    for digit in ("1", "2"):
        exchange, _ = blind_exchange(units, digit * 64)
        serialized = json.dumps(exchange)
        assert public_run.lower() not in serialized.lower() and "Retailer target" not in serialized and "TARGET" not in serialized
        assert "A new product lifts the price target." in serialized
        assert "[company] announced a volume increase in [run]" in serialized

    theme["text"] = "There was considerable discussion involving target."
    _, links = packet_plan(packets, themes, patterns)
    affected = [row for row in links if row["company"] == "AAA" and row["channel"] in {"bull", "bull_thesis"}]
    assert affected and all(row["abstention"] == "restricted_text" and row["unit"] is None for row in affected)
    assert any(row["unit"] is not None and row["channel"] == "bear" for row in links)


def test_cohort_replacement_after_hash_is_rejected(synthetic_tier_b, monkeypatch):
    _, artifacts, _, manifest, _ = _prepare(synthetic_tier_b)
    target = Path(artifacts["cohort"])
    replacement = target.with_suffix(".replacement")
    replacement.write_text("\n".join(sorted((*COHORT[:-1], "ZZZ"))) + "\n", encoding="utf-8")
    original = tier_b_manifest.verified_ref

    def swap(ref):
        path = original(ref)
        if path == target:
            replacement.replace(target)
        return path

    monkeypatch.setattr(tier_b_manifest, "verified_ref", swap)
    with pytest.raises(TierBError, match="hash mismatch"):
        validate_manifest(manifest, REPO_ROOT)


def test_sqlite_uses_pinned_bytes_after_hash(synthetic_tier_b, monkeypatch):
    config, _, private = synthetic_tier_b
    original = Path(config["baseline_db"])
    binding = {**bind(original), "profile": "baseline-v1"}
    replacement = private.parent / "different.db"
    replacement.write_bytes(original.read_bytes())
    with sqlite3.connect(replacement) as conn:
        conn.execute("UPDATE companies SET name = 'Replacement' WHERE ticker = 'AAA'")
    replacement.chmod(0o444)

    def swap_after_hash(path):
        verified = file_hash(path)
        replacement.replace(original)
        return verified

    monkeypatch.setattr(workflow, "file_hash", swap_after_hash)
    with workflow._open_run(binding) as db:
        assert db.conn.execute("SELECT name FROM companies WHERE ticker = 'AAA'").fetchone()[0] == "Synthetic AAA"
    assert file_hash(original) != binding["sha256"]


def test_copied_committee_abstains_when_only_origins_claim_binding_is_broken(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    path = Path(config["baseline_db"])
    path.chmod(0o644)
    with sqlite3.connect(path) as conn:
        original = conn.execute("SELECT ai_claims_run_ids FROM committee_verdicts WHERE run_id='prior-committee'")
        claims = json.loads(original.fetchone()[0])
        claims["moat"] = "nonexistent-origin-claim-run"
        conn.execute("UPDATE committee_verdicts SET ai_claims_run_ids=? WHERE run_id='prior-committee'",
                     (json.dumps(claims),))
    path.chmod(0o444)
    with ImmutableDatabase(path, "baseline-v1") as db:
        evidence = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)["companies"]["AAA"]
    assert all(packets[channel]["abstention"] == "unbound_committee_origin"
               for channel in ("bear", "management_quality", "bull_thesis"))
    assert all(packets[channel]["claims"] for channel in ("moat", "management", "risk", "bull"))


@pytest.mark.parametrize(("change", "message"), [
    ("accession_number='filing-amendment'", "accession"),
    ("""document_map='{"0":2,"1":1}'""", "document order"),
])
def test_filing_request_checks_accession_and_order_even_if_the_digest_matches(synthetic_tier_b, change, message):
    config, _, _ = synthetic_tier_b
    path = Path(config["baseline_db"])
    path.chmod(0o644)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        root = conn.execute("SELECT * FROM ai_analysis WHERE run_id='root' AND analysis_type='moat'").fetchone()
        fallback = index_documents(conn, root)
        assert [row["accession_number"] for row in fallback["documents"]] == ["filing-old"] * 2
        assert [row["section_id"] for row in fallback["documents"]] == ["item_1", "item_1a"]
        conn.execute(f"UPDATE analysis_attempts SET {change} WHERE run_id='root'")
        with pytest.raises(TierBError, match=message):
            index_documents(conn, root)


@pytest.mark.parametrize("corruption", ("start_char = 1, end_char = 2", "quote_sha256 = :bad"))
def test_invalid_asserted_anchor_only_abstains_affected_packet(synthetic_tier_b, corruption):
    config, _, _ = synthetic_tier_b
    path = Path(config["baseline_db"])
    path.chmod(0o644)
    with sqlite3.connect(path) as conn:
        conn.execute(f"UPDATE citations SET {corruption} WHERE claim_id IN "
                     "(SELECT claim_id FROM analysis_claims WHERE analysis_type='risk')", {"bad": "0" * 64})
    path.chmod(0o444)
    with ImmutableDatabase(path, "baseline-v1") as db:
        evidence = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)["companies"]["AAA"]
    assert packets["risk"]["abstention"] == "invalid_claim_provenance"
    assert packets["moat"]["claims"]


def test_receipts_require_exchange_order_and_session_wide_request_ids():
    configuration = {**_judge_config(), "prompt": {"sha256": PROMPT_HASH}}
    slot = "judge_1"
    judge = configuration["sessions"][slot]
    packets, crosswalk = blind_exchange(_blinded_fixture(), configuration["shuffle_seeds"][slot])
    entries = []
    for index, packet in enumerate(packets):
        attempts = []
        if index == 0:
            attempts.append(_attempt(packet, judge, PROMPT_HASH, 1, "transport_failure", None))
        attempts.append(_attempt(packet, judge, PROMPT_HASH, len(attempts) + 1, "valid", json.dumps(_output(packet))))
        entries.append({"packet_sha256": digest(packet), "attempts": attempts})
    receipt = {"version": "tier-b-judge-receipts-v1", "judge_slot": slot, **judge,
               "exchange_sha256": digest(packets), "entries": entries}
    assert len(import_judge(receipt, packets, crosswalk, configuration, slot)) == len(packets)
    with pytest.raises(TierBError, match="exchange order"):
        import_judge({**receipt, "entries": list(reversed(entries))}, packets, crosswalk, configuration, slot)
    duplicate = deepcopy(receipt)
    duplicate["entries"][1]["attempts"][0]["request_id"] = entries[0]["attempts"][0]["request_id"]
    with pytest.raises(TierBError, match="duplicate Tier B judge request ID"):
        import_judge(duplicate, packets, crosswalk, configuration, slot)


def test_one_judge_failure_keeps_recorded_unresolved_in_audit_and_report():
    link, _, scope = _scoring_example()
    survivor = {"decisions": [{"theme_id": theme, "decision": "No match", "claim_id": None,
                              "reason": "no_candidate_claim"} for theme in link["theme_ids"]], "unmatched_claim_ids": []}
    consensus = reconcile({"one": {"decision": survivor}}, {"one": {"decision": None}})
    sample = audit_sample([link, {**link, "run": "candidate"}], consensus, scope, ["not-AAA"], "1" * 64)
    assert len(sample["decisions"]) == 3
    assert {row["theme_id"] for row in sample["decisions"]} == set(link["theme_ids"])
    assert all(row["category"] == "unresolved" for row in sample["decisions"])
    automatic = company_rows([link], consensus, scope)[0]
    assert automatic["abstention"] == "abstain_judge_failure"
    assert automatic["one_sided_unresolved"] == len(sample["decisions"])
    assert automatic["judge_unresolved"] == 0
    for view in ("full_benchmark", "addressable_10k"):
        assert automatic[view]["scored_themes"] == automatic[view]["unresolved"] == 0
        assert automatic[view]["lower"] is automatic[view]["upper"] is None
    summary = aggregate([automatic], EXCLUSIONS)["sections"][link["channel"]]["runs"]["baseline"]
    assert summary["one_sided_unresolved"] == 3
    assert summary["full_benchmark"]["macro_upper"] is None


def test_expansion_rejects_changes_to_bound_initial_judgments(sampled_packet_setup):
    config, artifacts, private, sampled, previous, sample, consensus, scope = sampled_packet_setup
    judging = _judge_config()
    initial = _initial_review(private, sample, consensus, scope, systematic_defect=True)
    path = private / "human-decisions.json"
    write_once(path, initial)
    artifacts["human_decisions"] = str(path)
    frozen, previous = _freeze(config, artifacts, private, "human_frozen", previous, judging)
    expansion_cohort = list(COHORT[8:16])
    cohort_path = private / "expansion-cohort.txt"
    cohort_path.write_text("\n".join(expansion_cohort) + "\n", encoding="utf-8")
    with pytest.raises(TierBError, match="requires frozen initial"):
        execute("human-input", sampled, REPO_ROOT, str(cohort_path))
    execute("human-input", frozen, REPO_ROOT, str(cohort_path))
    plan = read_json(private / "human-expansion-input.json")
    decisions = [{"id": case["id"], "decision": "source_unclear", "reason": "Synthetic", "claim_id": None}
                 for case in plan["cases"]]
    expansion = private / "human-expansion.json"
    write_once(expansion, {"version": "tier-b-human-expansion-v1", "initial_sha256": file_hash(path),
                           "expansion_cohort": expansion_cohort, "decisions": decisions})
    artifacts["human_expansion"] = str(expansion)
    final, _ = _freeze(config, artifacts, private, "validated", previous, judging)
    machine = (private / "consensus.json").read_bytes()
    original = path.read_bytes()
    initial["decisions"][0]["decision"] = "synthetic changed decision"
    path.write_text(json.dumps(initial), encoding="utf-8")
    with pytest.raises(TierBError, match="artifact hash mismatch"):
        execute("report", final, REPO_ROOT)
    assert not (private / "company-summary.json").exists()
    assert (private / "consensus.json").read_bytes() == machine
    path.write_bytes(original)
    execute("report", final, REPO_ROOT)
    assert read_json(private / "summary.json")["human_validation"]["expanded"]
    assert (private / "consensus.json").read_bytes() == machine


def test_atomicity_rejects_children_with_equal_normalized_text():
    parent = {"id": digest("synthetic-parent"), "text": "Synthetic compound theme."}
    log = {"version": "tier-b-atomicity-v1", "source_sha256": PROMPT_HASH, "auditor": "synthetic", "session": "fixture",
           "entries": [{"parent_id": parent["id"], "action": "split",
                        "children": ["First proposition.", " First proposition. "], "reason": "Synthetic"}]}
    with pytest.raises(TierBError, match="duplicate Tier B theme split text"):
        freeze_themes([parent], log, PROMPT_HASH)


def test_manifest_rejects_hard_linked_artifact_paths(synthetic_tier_b):
    _, artifacts, private, manifest, _ = _prepare(synthetic_tier_b)
    alias = private / "inventory-alias.json"
    alias.hardlink_to(artifacts["initial_themes"])
    manifest["artifacts"]["inventory"] = bind(alias)
    with pytest.raises(TierBError, match="artifact files must be distinct"):
        validate_manifest(manifest, REPO_ROOT)


@pytest.mark.parametrize("output", ("private_directory", "public_report"))
def test_manifest_protects_accepted_output_root_separate_from_its_manifest(synthetic_tier_b, output):
    config, _, _, manifest, _ = _prepare(synthetic_tier_b)
    alternative = Path(config["mechanical_output_roots"][0])
    manifest["outputs"][output] = str(alternative / "unexpected-tier-b-output")
    with pytest.raises(TierBError, match="protected storage"):
        validate_manifest(manifest, REPO_ROOT)


def _supported_public_rows(entrant_count):
    rows = []
    for channel in CHANNELS:
        for run in RUNS:
            for index in range(24):
                scored = (index < 9 or (run == "baseline" and 9 <= index < 14)
                          or (run == "candidate" and 14 <= index < 14 + entrant_count))
                diagnostic_index = index + int(run == "candidate" and index < 9)
                diagnostic = int(scored and diagnostic_index % 2 == 0)
                candidate = int(run == "candidate")
                if channel in SECONDARY:
                    # Vary each outcome across both runs, views, and linked sections.
                    available, unavailable = (6, 4) if run == "baseline" else (9, 2)
                    addressable_matches, addressable_unresolved = (2, 1) if run == "baseline" else (1, 7)
                    outside_matches = outside_unresolved = 4 if run == "baseline" else 1
                else:
                    available, unavailable = 9 + candidate, 3 + candidate
                    addressable_matches, addressable_unresolved = 3 + candidate, 2 + candidate
                    outside_matches = outside_unresolved = 1 + candidate
                unresolved_total = addressable_unresolved + outside_unresolved
                row = {"company": f"fixture-{index}", "run": run, "channel": channel,
                       "abstention": None if scored else "synthetic_abstention",
                       "frozen_themes": 15,
                       "scope_counts": {"available_from_10k": available, "Not available from the 10-K": unavailable,
                                        "source_unclear": 15 - available - unavailable},
                       "judge_agreement": 15 - unresolved_total if scored else 0,
                       "judge_unresolved": unresolved_total if scored else 0,
                       "one_sided_unresolved": 0,
                       "unmatched_moat_claims": diagnostic, "insufficient_evidence": diagnostic,
                       "possible_contradictions": 2 * diagnostic, "same_edge_contradictions": diagnostic,
                       "committee_reused": False}
                if channel != "moat_contradictions":
                    for view, eligible in (("full_benchmark", 15), ("addressable_10k", available)):
                        outside = int(view == "full_benchmark")
                        matched = (addressable_matches + outside * outside_matches) if scored else 0
                        unresolved = (addressable_unresolved + outside * outside_unresolved) if scored else 0
                        row[view] = {"eligible_themes": eligible, "scored_themes": eligible if scored else 0,
                                     "matches": matched, "no_matches": eligible - matched - unresolved if scored else 0,
                                     "unresolved": unresolved,
                                     "lower": matched / eligible if scored else None,
                                     "upper": (matched + unresolved) / eligible if scored else None}
                rows.append(row)
    return rows


def test_public_report_includes_interpretation_counts_when_fully_supported():
    rows = _supported_public_rows(5)
    sections = public_report(aggregate(rows, EXCLUSIONS), rows)["sections"]
    out = sections["moat"]
    assert out["baseline"]["full_benchmark"] == {
        "eligible_themes": 24 * 15, "scored_themes": 14 * 15, "matches": 14 * 4,
        "no_matches": 14 * 8, "unresolved": 14 * 3, "scored_companies": 14,
        "macro_lower": pytest.approx(4 / 15), "macro_upper": pytest.approx(7 / 15),
    }
    assert out["baseline"]["counts"]["judge_agreement"] == 14 * 12
    assert out["baseline"]["counts"]["judge_unresolved"] == 14 * 3
    assert out["candidate"]["scope_shares"]["Not available from the 10-K"] == pytest.approx(4 / 15)
    assert out["paired_margins"] == {"entrants": 5, "exits": 5, "both_scored": 9, "neither_scored": 5}
    assert out["paired"]["candidate"]["addressable_10k"]["scored_themes"] == 90
    assert out["paired_delta"]["addressable_10k"]["macro_lower"] == pytest.approx(1 / 15)
    label = "Not available from the 10-K"
    for primary, secondary in (("management", "management_quality"), ("bull", "bull_thesis")):
        primary_row = sections[primary]["paired"]["baseline"]
        secondary_row = sections[secondary]["paired"]["baseline"]
        assert [primary_row["counts"][label], secondary_row["counts"][label]] == [27, 36]
        assert secondary_row["scope_shares"][label] == pytest.approx(4 / 15)
        assert [primary_row["full_benchmark"]["matches"], secondary_row["full_benchmark"]["matches"]] == [36, 54]
        assert [primary_row["addressable_10k"]["matches"], secondary_row["addressable_10k"]["matches"]] == [27, 18]
        assert secondary_row["full_benchmark"]["macro_lower"] == pytest.approx(6 / 15)


def test_public_report_protects_linked_counts_when_a_paired_margin_is_small():
    rows = _supported_public_rows(4)
    report = public_report(aggregate(rows, EXCLUSIONS), rows)["sections"]
    moat = report["moat"]
    assert moat["paired_margins"]["entrants"] == "suppressed_lt_5"
    assert moat["paired_margins"]["both_scored"] == "withheld_secondary_suppression"
    assert moat["baseline"]["counts"]["judge_agreement"] == "withheld_secondary_suppression"
    assert moat["baseline"]["full_benchmark"]["eligible_themes"] == "withheld_secondary_suppression"
    assert moat["paired"]["candidate"]["addressable_10k"]["macro_lower"] == "withheld_secondary_suppression"
    assert report["bear"]["candidate"]["scope_shares"]["Not available from the 10-K"] == "withheld_secondary_suppression"


def test_copied_committee_uses_verified_origin_filing_provenance(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    path = Path(config["baseline_db"])
    path.chmod(0o644)
    later = "2026-01-01T00:01:50Z"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO filings (accession_number,ticker,form_type,filing_date,period_of_report,document_url,retrieved_at) "
            "SELECT 'filing-later',ticker,form_type,filing_date,period_of_report,document_url,retrieved_at "
            "FROM filings WHERE accession_number='filing-old'"
        )
        conn.execute(
            "INSERT INTO filing_documents (filing_document_id,accession_number,section_id,norm_version,doc_sha256,"
            "char_length,extraction_method,section_confidence,local_path,created_at) "
            "SELECT filing_document_id+3,'filing-later',section_id,norm_version,doc_sha256,char_length,extraction_method,"
            "section_confidence,local_path,? FROM filing_documents WHERE filing_document_id IN (1,2)", (later,)
        )
        conn.execute(
            "INSERT INTO ai_analysis (run_id,ticker,analysis_type,content,citations,model,prompt_version,cache_key,"
            "claim_coverage,created_at) SELECT 'later',ticker,analysis_type,content,citations,model,prompt_version,"
            "cache_key,claim_coverage,? FROM ai_analysis WHERE run_id='root'", (later,)
        )
        conn.execute(
            "INSERT INTO analysis_claims (run_id,ticker,analysis_type,claim_order,claim_text,assertion_status) "
            "SELECT 'later',ticker,analysis_type,claim_order,claim_text,assertion_status FROM analysis_claims WHERE run_id='root'"
        )
        conn.execute(
            "INSERT INTO analysis_attempts (run_id,ticker,accession_number,model_id,prompt_sha256,protocol_version,"
            "document_map,outcome,created_at) SELECT 'later',ticker,'filing-later',model_id,prompt_sha256,protocol_version,"
            """'{"0":4,"1":5}',outcome,? FROM analysis_attempts WHERE run_id='root'""", (later,)
        )
        conn.execute("UPDATE committee_verdicts SET ai_claims_run_ids=replace(ai_claims_run_ids, 'root', 'later') "
                     "WHERE reused_from_run_id IS NOT NULL")
    path.chmod(0o444)
    with ImmutableDatabase(path, "baseline-v1") as db:
        evidence = index_run(db, "baseline", COHORT)
    row = evidence["companies"]["AAA"]
    assert row["committee"]["origin"]["claims_run_ids"]["moat"] == "root"
    assert row["analysis"]["moat"]["claims_run_id"] == "later"
    assert row["bundles"]["moat"] != row["bundles"]["bear"]
    filing_sets = evidence_for_review({"baseline": evidence}, [
        {"ticker": "AAA", "section": "moat"}, {"ticker": "AAA", "section": "bear"},
    ])
    assert {doc["accession_number"] for doc in filing_sets[row["bundles"]["bear"]]} == {"filing-old"}
    assert {doc["accession_number"] for doc in filing_sets[row["bundles"]["moat"]]} == {"filing-later"}


def _set_match_count(row, view, matched):
    stats = row[view]
    denominator = stats["scored_themes"]
    stats.update(matches=matched, no_matches=denominator - matched - stats["unresolved"],
                 lower=matched / denominator, upper=(matched + stats["unresolved"]) / denominator)


def test_public_report_suppresses_subtraction_that_reveals_one_non_addressable_match():
    rows = _supported_public_rows(5)
    for row in rows:
        if row["channel"] == "moat" and row["abstention"] is None:
            if row["run"] == "baseline":
                matched = 7
            else:
                matched = 5 if row["company"] == "fixture-0" else 4
            _set_match_count(row, "full_benchmark", matched)

    private = aggregate(rows, EXCLUSIONS)
    candidate = private["sections"]["moat"]["runs"]["candidate"]
    assert candidate["full_benchmark"]["matches"] == 57
    assert candidate["addressable_10k"]["matches"] == 56
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    public = projection["sections"]["moat"]["candidate"]
    assert public["full_benchmark"]["matches"] == "withheld_secondary_suppression"
    assert public["addressable_10k"]["matches"] == "withheld_secondary_suppression"
    assert public["full_benchmark"]["macro_lower"] == "withheld_secondary_suppression"


def test_public_report_suppresses_subtraction_that_reveals_one_entrant_match():
    rows = _supported_public_rows(5)
    for row in rows:
        if row["channel"] != "moat" or row["abstention"] is not None:
            continue
        if row["run"] == "baseline":
            _set_match_count(row, "full_benchmark", 7)
            _set_match_count(row, "addressable_10k", 4)
        elif int(row["company"].split("-")[-1]) < 9:
            _set_match_count(row, "full_benchmark", 4)
            _set_match_count(row, "addressable_10k", 2)
        else:
            _set_match_count(row, "full_benchmark", int(row["company"] == "fixture-14"))
            _set_match_count(row, "addressable_10k", 0)

    private = aggregate(rows, EXCLUSIONS)
    section = private["sections"]["moat"]
    assert section["entrants"] == 5
    assert section["runs"]["candidate"]["full_benchmark"]["matches"] == 37
    assert section["paired"]["candidate"]["full_benchmark"]["matches"] == 36
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    public = projection["sections"]["moat"]
    assert public["candidate"]["full_benchmark"]["matches"] == "withheld_secondary_suppression"
    assert public["paired"]["candidate"]["full_benchmark"]["matches"] == "withheld_secondary_suppression"


def test_public_report_suppresses_paired_cross_run_difference_supported_by_one_company():
    rows = _supported_public_rows(5)
    paired_companies = {f"fixture-{index}" for index in range(9)}
    for row in rows:
        if row["channel"] != "moat" or row["run"] != "candidate" or row["company"] not in paired_companies:
            continue
        unresolved = 3 + int(row["company"] == "fixture-0")
        row["judge_unresolved"] = unresolved
        row["judge_agreement"] = 15 - unresolved
        for view, count in (("full_benchmark", unresolved), ("addressable_10k", unresolved - 1)):
            row[view]["unresolved"] = count
            _set_match_count(row, view, row[view]["matches"])

    private = aggregate(rows, EXCLUSIONS)
    paired = private["sections"]["moat"]["paired"]
    assert paired["baseline"]["full_benchmark"]["unresolved"] == 27
    assert paired["candidate"]["full_benchmark"]["unresolved"] == 28
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    for run in RUNS:
        published = projection["sections"]["moat"]["paired"][run]
        assert published["full_benchmark"]["unresolved"] == "withheld_secondary_suppression"
        assert published["counts"]["judge_unresolved"] == "withheld_secondary_suppression"
        assert published["full_benchmark"]["macro_upper"] == "withheld_secondary_suppression"


def test_public_report_suppresses_paired_source_scope_change_supported_by_one_company():
    rows = _supported_public_rows(5)
    paired_companies = {f"fixture-{index}" for index in range(9)}
    label = "Not available from the 10-K"
    for row in rows:
        if row["channel"] == "moat" and row["run"] == "candidate" and row["company"] in paired_companies:
            scope = row["scope_counts"]
            scope[label] = 3 + int(row["company"] == "fixture-0")
            scope["source_unclear"] = row["frozen_themes"] - scope["available_from_10k"] - scope[label]

    private = aggregate(rows, EXCLUSIONS)
    paired = private["sections"]["moat"]["paired"]
    assert [paired[run]["scope_counts"][label] for run in RUNS] == [27, 28]
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    for run in RUNS:
        section = projection["sections"]["moat"]
        assert section["paired"][run]["counts"][label] == "withheld_secondary_suppression"
        assert section["paired"][run]["scope_shares"][label] == "withheld_secondary_suppression"
        assert section[run]["scope_shares"][label] == "withheld_secondary_suppression"


@pytest.mark.parametrize(("primary", "secondary"), (
    ("management", "management_quality"), ("bull", "bull_thesis"),
))
def test_public_report_suppresses_one_company_source_scope_difference_between_linked_sections(primary, secondary):
    rows = _supported_public_rows(5)
    paired_companies = {f"fixture-{index}" for index in range(9)}
    label = "Not available from the 10-K"
    for row in rows:
        if row["channel"] == secondary and row["run"] == "baseline" and row["company"] in paired_companies:
            scope = row["scope_counts"]
            scope[label] = 3 + int(row["company"] == "fixture-0")
            scope["source_unclear"] = row["frozen_themes"] - scope["available_from_10k"] - scope[label]

    private = aggregate(rows, EXCLUSIONS)
    sections = private["sections"]
    assert [sections[channel]["paired"]["baseline"]["scope_counts"][label] for channel in (primary, secondary)] == [
        27, 28,
    ]
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    for channel in (primary, secondary):
        published = projection["sections"][channel]
        for group in (published, published["paired"]):
            for run in RUNS:
                assert group[run]["counts"][label] == "withheld_secondary_suppression"
                assert group[run]["scope_shares"][label] == "withheld_secondary_suppression"
                assert group[run]["full_benchmark"]["macro_lower"] == "withheld_secondary_suppression"


@pytest.mark.parametrize(("primary", "secondary"), (
    ("management", "management_quality"), ("bull", "bull_thesis"),
))
@pytest.mark.parametrize(("view", "expected"), (
    ("full_benchmark", [36, 37]), ("addressable_10k", [27, 28]),
))
def test_public_report_suppresses_one_company_linked_section_match_difference(primary, secondary, view, expected):
    rows = _supported_public_rows(5)
    paired_companies = {f"fixture-{index}" for index in range(9)}
    primary_matches = {row["company"]: row[view]["matches"] for row in rows
                       if row["channel"] == primary and row["run"] == "baseline"}
    original_scope = deepcopy([row["scope_counts"] for row in rows])
    paired_secondary = [row for row in rows if row["channel"] == secondary and row["run"] == "baseline"
                        and row["company"] in paired_companies]

    def set_matches(row, matched):
        if view == "addressable_10k":
            change = matched - row[view]["matches"]
            _set_match_count(row, "full_benchmark", row["full_benchmark"]["matches"] + change)
        _set_match_count(row, view, matched)

    for row in paired_secondary:
        set_matches(row, primary_matches[row["company"]])
    changed = next(row for row in paired_secondary if row["company"] == "fixture-0")
    set_matches(changed, changed[view]["matches"] + 1)

    assert [row["scope_counts"] for row in rows] == original_scope
    private = aggregate(rows, EXCLUSIONS)
    sections = private["sections"]
    assert [sections[channel]["paired"]["baseline"][view]["matches"] for channel in (primary, secondary)] == expected
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    for channel in (primary, secondary):
        paired = projection["sections"][channel]["paired"]["baseline"]
        for recall_view in ("full_benchmark", "addressable_10k"):
            for field in ("matches", "no_matches", "unresolved", "macro_lower", "macro_upper"):
                assert paired[recall_view][field] == "withheld_secondary_suppression"


def test_public_report_suppresses_one_contributor_to_paired_change_outside_addressable_view():
    rows = _supported_public_rows(5)
    paired_companies = {f"fixture-{index}" for index in range(9)}
    for row in rows:
        if row["channel"] == "moat" and row["run"] == "candidate" and row["company"] in paired_companies:
            _set_match_count(row, "full_benchmark", 5 + int(row["company"] == "fixture-0"))

    private = aggregate(rows, EXCLUSIONS)
    paired = private["sections"]["moat"]["paired"]
    views = ("full_benchmark", "addressable_10k")
    assert [[paired[run][view]["matches"] for view in views] for run in RUNS] == [[36, 27], [46, 36]]
    projection = public_report(private, rows)
    assert '"suppressed_lt_5"' not in json.dumps(projection)
    section = projection["sections"]["moat"]
    for view in views:
        for run in RUNS:
            assert section["paired"][run][view]["matches"] == "withheld_secondary_suppression"
            assert section["paired"][run][view]["macro_lower"] == "withheld_secondary_suppression"
        assert section["paired_delta"][view]["macro_lower"] == "withheld_secondary_suppression"


def test_both_judge_exchanges_mask_bound_filenames_and_lowercase_qualified_tickers(scoped_packet_setup):
    config, artifacts, private, previous = scoped_packet_setup
    ready, _ = _freeze(config, artifacts, private, "ready", previous, _judge_config())
    packets = {run: read_json(Path(artifacts[f"packet_{run}"])) for run in RUNS}
    inventory = read_json(Path(artifacts["inventory"]))
    assert any(row["filename"] == "AAA.json" for row in inventory["records"])
    theme = {"ticker": "AAA", "section": "bull", "id": digest("synthetic-filename-theme"),
             "text": "AAA.json records that NASDAQ: aaa expects repeat demand."}
    packets["candidate"]["companies"]["AAA"]["bull_thesis"]["claims"][0]["text"] = (
        "AAA.json lists NASDAQ: aaa and reports that IT spending rose."
    )
    patterns = redactions({"AAA": ["Synthetic AAA"], "IT": ["Synthetic IT"], "NDAQ": ["Nasdaq, Inc."]})
    provenance = workflow._packet_provenance(ready, "ready", inventory, packets)
    units, _ = packet_plan(packets, [theme], patterns, provenance=provenance)
    for seed in ("1" * 64, "2" * 64):
        exchange, _ = blind_exchange(units, seed)
        serialized = json.dumps(exchange)
        assert "aaa.json" not in serialized.lower()
        assert "nasdaq: aaa" not in serialized.lower()
        assert "[provenance] records that [company] expects repeat demand." in serialized
        assert "[provenance] lists [company] and reports that IT spending rose." in serialized


def test_judge_exchanges_mask_bound_origin_and_cache_key_in_source_text(synthetic_tier_b):
    config, _, _ = synthetic_tier_b
    baseline = Path(config["baseline_db"])
    baseline.chmod(0o644)
    origin = "prior-committee"
    with sqlite3.connect(baseline) as conn:
        key = conn.execute("SELECT cache_key FROM committee_verdicts WHERE run_id=?", (origin,)).fetchone()[0]
        source = f"Repeat demand persisted in {origin}; evidence {key.upper()}."
        conn.execute("UPDATE committee_verdicts SET investment_thesis=?", (source,))
    baseline.chmod(0o444)

    indexes = {}
    for run in RUNS:
        with ImmutableDatabase(Path(config[f"{run}_db"]), f"{run}-v1") as db:
            indexes[run] = index_run(db, run, COHORT)
    packets = {}
    patterns = redactions(NAMES)
    provenance = provenance_redactions(indexes)
    for run in RUNS:
        with ImmutableDatabase(Path(config[f"{run}_db"]), f"{run}-v1") as db:
            packets[run] = build_packets(db.conn, indexes[run], patterns, repo=REPO_ROOT, provenance=provenance)
    thesis = packets["baseline"]["companies"]["AAA"]["bull_thesis"]
    assert thesis["lineage"]["origin"]["run_id"] == origin
    assert thesis["claims"][0]["text"] == "Repeat demand persisted in [provenance]; evidence [provenance]."

    theme = {"ticker": "AAA", "section": "bull", "id": digest("synthetic-provenance-theme"),
             "text": f"Demand persisted around {origin} with evidence {key}."}
    units, _ = packet_plan(packets, [theme], patterns, provenance=provenance_redactions(indexes, packets))
    for seed in ("1" * 64, "2" * 64):
        exchange, _ = blind_exchange(units, seed)
        serialized = json.dumps(exchange).lower()
        assert origin not in serialized and key not in serialized
        assert "repeat demand persisted in [provenance]" in serialized
        assert "demand persisted around [provenance]" in serialized


@pytest.mark.parametrize("late_ancestor", (True, False))
def test_historical_binding_rejects_late_reuse_source_or_request(synthetic_tier_b, late_ancestor):
    config, _, _ = synthetic_tier_b
    path = Path(config["baseline_db"])
    path.chmod(0o644)
    later = "2026-01-02T00:00:00Z"
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE analysis_attempts SET created_at=? WHERE run_id='root'", (later,))
        if late_ancestor:
            conn.execute("UPDATE ai_analysis SET created_at=? WHERE run_id='root'", (later,))
    path.chmod(0o444)

    with ImmutableDatabase(path, "baseline-v1") as db:
        evidence = index_run(db, "baseline", COHORT)
        packets = build_packets(db.conn, evidence, redactions(NAMES), repo=REPO_ROOT)
    row = evidence["companies"]["AAA"]
    assert row["analysis"]["moat"]["abstention"] == "invalid_analysis_provenance"
    assert row["committee"]["abstention"] == "unbound_committee_analysis"
    assert row["bundles"]["moat"] == NO_EVIDENCE
    assert packets["companies"]["AAA"]["moat"]["abstention"] == "invalid_analysis_provenance"
