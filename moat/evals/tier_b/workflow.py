"""Deterministic phase transitions around externally performed reviews."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from moat.evals.database import ImmutableDatabase
from moat.evals.errors import EvalHarnessError
from moat.evals.manifest import validate_manifest as validate_mechanical
from moat.evals.util import path_is_within

from .benchmark import PROFILE, cohort_file, extract_themes, freeze_themes, inventory, ticker
from .contracts import RUNS, TierBError, digest, fields, path_value, read_bytes, read_json, require
from .evidence import evidence_for_review, index_run, read_review_filings
from .judging import blind_exchange, import_judge, reconcile
from .manifest import (
    ACCEPTED_MECHANICAL_SHA256, READY_PHASES, RESULT_FILES, bind, bound_json, file_hash, frozen_specs,
    mechanical_roots, output_paths, phase_artifacts, private_path, snapshot_path, support_ref, validate_manifest,
)
from .packets import build_packets, packet_plan, provenance_redactions, redactions, validate_packets
from .report import (
    aggregate, audit_sample, company_rows, expansion_selection, public_report, verify_expansion_cohort,
    verify_human_expansion, verify_initial_human,
)
from .reviews import review_keys, source_consensus


def write_once(path: Path, value):
    """Publish a complete, mode-0600 artifact without overwriting an existing file."""
    temp = None
    try:
        payload = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()
        if path.exists() and not path.is_symlink() and path.read_bytes() == payload:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".tier-b-", suffix=".tmp", dir=path.parent)
        temp = Path(name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            require(not path.is_symlink() and path.read_bytes() == payload, "Tier B output is already frozen")
    except (OSError, ValueError):
        raise TierBError("Tier B output could not be written atomically") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def _open_run(database):
    source = snapshot_path(database)
    with tempfile.TemporaryDirectory(prefix="tier-b-snapshot-") as directory:
        pinned = Path(directory) / "snapshot.sqlite"
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            with os.fdopen(os.open(source, flags), "rb") as stream:
                mode = os.fstat(stream.fileno()).st_mode
                require(stat.S_ISREG(mode) and not mode & 0o222, "Tier B snapshot is not sealed")
                with pinned.open("xb") as output:
                    shutil.copyfileobj(stream, output)
            pinned.chmod(0o400)
        except OSError:
            raise TierBError("Tier B snapshot could not be pinned") from None
        require(file_hash(pinned) == database["sha256"], "Tier B pinned snapshot hash mismatch")
        with ImmutableDatabase(pinned, database["profile"]) as db:
            yield db


def _make_evidence(run_sets, cohort):
    indexes = {}
    for run in RUNS:
        with _open_run(run_sets[run]["database"]) as db:
            db.validate_schema()
            indexes[run] = index_run(db, run, cohort)
    return indexes


def prepare(config, repo):
    """Generate the theme-only preparation files after owner approval."""
    fields(config, "mode mechanical baseline_db candidate_db benchmark_directory cohort human_cohort exclusions "
                   "profile_approval outputs mechanical_output_roots")
    require(config["mode"] in ("development", "authoritative"), "unknown Tier B preparation mode")
    frozen_specs(repo)
    mechanical = path_value(config["mechanical"])
    accepted_roots = mechanical_roots(config, mechanical)
    mechanical_ref = bind(mechanical)
    mechanical_data = bound_json(mechanical_ref)
    validate_mechanical(mechanical_data)
    if config["mode"] == "authoritative":
        require(mechanical_ref["sha256"] == ACCEPTED_MECHANICAL_SHA256, "Tier B accepted November manifest mismatch")
    run_sets = mechanical_data["run_sets"]
    for run in RUNS:
        database = run_sets[run]["database"]
        expected = (mechanical.parent / database["path"]).resolve()
        require(path_value(config[f"{run}_db"]) == expected, "Tier B snapshot path differs from mechanical input")
        database["path"] = str(expected)
    outputs = fields(config["outputs"], "private_directory public_report")
    private, public = (path_value(outputs[key]) for key in ("private_directory", "public_report"))
    directory = path_value(config["benchmark_directory"])
    private_path(directory, repo, accepted_roots)
    inputs = {name: path_value(config[name]) for name in ("cohort", "human_cohort", "exclusions", "profile_approval")}
    for path in inputs.values():
        private_path(path, repo, accepted_roots)
        require(not path_is_within(path, directory), "Tier B cohort input overlaps source records")
    require(not path_is_within(private, directory) and not path_is_within(directory, private)
            and not path_is_within(public, directory), "Tier B output overlaps source records")
    output_paths(private, public, repo, accepted_roots, [directory, mechanical, *inputs.values(),
                                                   *(Path(run_sets[run]["database"]["path"]) for run in RUNS)])
    profile = support_ref(repo, "profile")
    require(bound_json(profile) == PROFILE and read_json(inputs["profile_approval"]) ==
            {"approved_by": "Pete", "profile_sha256": profile["sha256"]}, "Tier B profile requires owner approval")
    cohort = cohort_file(read_bytes(inputs["cohort"]), 24)
    human = cohort_file(read_bytes(inputs["human_cohort"]), 8)
    excluded = cohort_file(read_bytes(inputs["exclusions"]), 2)
    require(set(human) <= set(cohort), "Tier B human cohort must be a subset of the cohort")
    source, records = inventory(directory, cohort, excluded)
    themes = extract_themes(records, cohort)
    indexes = _make_evidence(run_sets, cohort)
    outputs = {"inventory.json": source, "initial-themes.json": themes,
               "atomicity-input.json": _review_input(themes, indexes, source),
               **{f"evidence-{run}.json": indexes[run] for run in RUNS}}
    for name, value in outputs.items():
        target = private / name
        require(target.resolve() == target and target not in inputs.values() and target != public,
                "Tier B preparation output overlaps a protected path")
        write_once(target, value)


def _review_input(themes, indexes, source_inventory):
    company_hashes = {row["ticker"]: row["sha256"] for row in source_inventory["records"]}
    expected = {}
    for theme, bundle in review_keys(themes, indexes):
        expected.setdefault(theme, []).append(bundle)
    return {
        "version": "tier-b-review-input-v1",
        "filing_bundles": evidence_for_review(indexes, themes),
        "themes": [{**theme, "source_record_sha256": company_hashes[theme["ticker"]],
                    "bundle_ids": sorted(expected[theme["id"]])} for theme in themes],
    }


def _frozen_theme_inputs(data, cohort, excluded):
    artifacts = data["artifacts"]
    expected, records = inventory(Path(data["benchmark_directory"]), cohort, excluded)
    require(expected == bound_json(artifacts["inventory"]), "Tier B inventory differs from frozen source files")
    parents = extract_themes(records, cohort)
    require(parents == bound_json(artifacts["initial_themes"]), "Tier B initial theme extraction differs")
    return parents, expected, {company: [records[company]["company_name"]] for company in cohort}


def _scope(data, themes, indexes):
    artifacts = data["artifacts"]
    reviews = [bound_json(artifacts[f"scope_{index}"]) for index in (1, 2)]
    theme_hash = artifacts["atomic_themes"]["sha256"]
    evidence_hash = digest([artifacts[f"evidence_{run}"]["sha256"] for run in RUNS])
    consensus = source_consensus(review_keys(themes, indexes), reviews, theme_hash, evidence_hash)
    atomicity_session = bound_json(artifacts["atomicity_log"])["session"]
    require(all(review["session"] != atomicity_session for review in reviews),
            "Tier B atomicity and source-scope sessions must be separate")
    if data["judging"] is not None:
        excluded = {atomicity_session, *(review["session"] for review in reviews)}
        require(all(judge["session"] not in excluded for judge in data["judging"]["sessions"].values()),
                "Tier B match judge must be outside earlier review sessions")
    return consensus


def verify_review_freeze(data, repo):
    if data["status"] not in ("themes_frozen", "scope_frozen"):
        return
    cohort, _, excluded = validate_manifest(data, repo)
    artifacts = data["artifacts"]
    parents, _, _ = _frozen_theme_inputs(data, cohort, excluded)
    themes = bound_json(artifacts["atomic_themes"])
    expected = freeze_themes(parents, bound_json(artifacts["atomicity_log"]), artifacts["initial_themes"]["sha256"])
    require(themes == expected, "Tier B frozen themes differ from the atomicity log")
    if data["status"] == "scope_frozen":
        indexes = _verified_evidence(data, cohort)
        require(_scope(data, themes, indexes) == bound_json(artifacts["scope_consensus"]),
                "Tier B source consensus differs")


def _names(data, cohort):
    names = {company: [] for company in cohort}
    for run in RUNS:
        with _open_run(data["run_sets"][run]["database"]) as db:
            for row in db.conn.execute("SELECT ticker, name FROM companies"):
                company = ticker(row["ticker"])
                if company in names and row["name"]:
                    names[company].append(row["name"])
    return names


def _verified_evidence(data, cohort):
    verified = _make_evidence(data["run_sets"], cohort)
    bound = {run: bound_json(data["artifacts"][f"evidence_{run}"]) for run in RUNS}
    require(digest(verified) == digest(bound),
            "Tier B evidence lineage differs from immutable snapshot")
    return verified


def _packet_provenance(data, phase, *bindings):
    # Later receipts and audit files must not change the blinded bytes.
    phase_files = [data["artifacts"][key] for key in phase_artifacts(phase)]
    return provenance_redactions(data["run_sets"], data["mechanical"], phase_files, bindings)


def _snapshot_packets(data, cohort, indexes, repo):
    patterns = redactions(_names(data, cohort))
    inventory_binding = bound_json(data["artifacts"]["inventory"])
    provenance = _packet_provenance(data, "scope_frozen", indexes, inventory_binding)
    packets = {}
    for run in RUNS:
        with _open_run(data["run_sets"][run]["database"]) as db:
            packets[run] = build_packets(db.conn, indexes[run], patterns, repo=repo, provenance=provenance)
    return packets


def _human_cases(sample, exchange, crosswalk, themes, indexes):
    packets = {}
    for packet in exchange:
        binding = crosswalk[digest(packet)]
        packets[binding.unit_id] = (packet, binding)
    theme_by_id = {theme["id"]: theme for theme in themes}
    evidence = evidence_for_review(indexes, themes)
    result = []
    for decision in sample:
        theme = decision["theme_id"]
        scope = decision["scope_id"]
        case = {"id": decision["id"], "kind": decision["kind"], "theme_id": theme}
        if decision["kind"] == "match":
            case["packet"], binding = packets[scope]
            case["theme_id"] = next(alias for alias, stable in binding.theme_ids.items() if stable == theme)
        else:
            case["theme"] = theme_by_id[theme]
            case["filing_documents"] = evidence[scope]
        result.append(case)
    return sorted(result, key=lambda case: case["id"])


def execute(action, data, repo, extra=None):
    """Run a mechanical step. External reviewers and judges supply files."""
    cohort, human, excluded = validate_manifest(data, repo)
    artifacts = data["artifacts"]
    private = Path(data["outputs"]["private_directory"])
    status = data["status"]
    expected = {"freeze-themes": ("inputs_frozen",), "review-input": ("themes_frozen",),
                "review-documents": ("inputs_frozen", "themes_frozen"), "scope-consensus": ("themes_frozen",),
                "packets": ("scope_frozen",), "judge-exchange": ("ready",), "reconcile": ("judged",),
                "human-input": ("sampled", "human_frozen"), "report": ("validated",)}
    require(action in expected and status in expected[action], "Tier B action is out of phase")
    if action == "human-input":
        require((extra is None) == (status == "sampled"), "Tier B audit expansion requires frozen initial decisions")
    paths = {Path(ref["path"]) for ref in artifacts.values()}
    accepted_roots = mechanical_roots(data, Path(data["mechanical"]["path"]))
    public = Path(data["outputs"]["public_report"])

    def output(name, value):
        target = private / name
        require(target.resolve() == target and target not in paths and target != public,
                "Tier B stage output overlaps an existing binding")
        write_once(target, value)

    indexes = _verified_evidence(data, cohort)
    if action == "packets":
        for run, packet in _snapshot_packets(data, cohort, indexes, repo).items():
            output(f"packet-{run}.json", packet)
        return

    packets = {}
    if action == "judge-exchange":
        require(extra in ("judge_1", "judge_2"), "Tier B judge slot is required")
    if status in READY_PHASES:
        packets = {run: bound_json(artifacts[f"packet_{run}"]) for run in RUNS}
        require(digest(packets) == digest(_snapshot_packets(data, cohort, indexes, repo)),
                "Tier B packet content differs from immutable snapshot")

    parents, source_inventory, benchmark_names = _frozen_theme_inputs(data, cohort, excluded)
    if action == "review-documents":
        themes_for_review = parents if status == "inputs_frozen" else bound_json(artifacts["atomic_themes"])
        expected_documents = evidence_for_review(indexes, themes_for_review)
        output("review-filings.json", read_review_filings(indexes, expected_documents, repo))
        return

    if action == "freeze-themes":
        require(extra is not None, "Tier B atomicity log is required")
        log_path = path_value(extra)
        private_path(log_path, repo, accepted_roots)
        audited = freeze_themes(parents, read_json(log_path), artifacts["initial_themes"]["sha256"])
        output("atomic-themes.json", audited)
        return
    themes = bound_json(artifacts["atomic_themes"])
    expected_themes = freeze_themes(parents, bound_json(artifacts["atomicity_log"]), artifacts["initial_themes"]["sha256"])
    require(themes == expected_themes, "Tier B frozen themes differ from the atomicity log")
    if action == "review-input":
        bundle = _review_input(themes, indexes, source_inventory)
        bundle["theme_sha256"] = artifacts["atomic_themes"]["sha256"]
        bundle["evidence_sha256"] = digest([artifacts[f"evidence_{run}"]["sha256"] for run in RUNS])
        output("review-input.json", bundle)
        return
    if action == "scope-consensus":
        supplied = fields(read_json(path_value(extra)), "scope_1 scope_2")
        augmented = {**data, "artifacts": dict(artifacts)}
        for slot, value in supplied.items():
            path = path_value(value)
            private_path(path, repo, accepted_roots)
            augmented["artifacts"][slot] = bind(path)
        output("scope-consensus.json", _scope(augmented, themes, indexes))
        return
    scope_consensus = _scope(data, themes, indexes)
    require(scope_consensus == bound_json(artifacts["scope_consensus"]), "Tier B source consensus differs")
    scope = {(row["theme_id"], row["bundle_id"]): row["decision"] for row in scope_consensus["decisions"]}
    names = _names(data, cohort)
    patterns = redactions({company: names[company] + benchmark_names[company] for company in cohort})
    for run, packet in packets.items():
        validate_packets(packet, indexes[run], cohort)
    provenance = _packet_provenance(data, "ready", indexes, source_inventory, packets)
    units, links = packet_plan(packets, themes, patterns, provenance=provenance)
    configuration = data["judging"]
    if action == "judge-exchange":
        blinded, _ = blind_exchange(units, configuration["shuffle_seeds"][extra])
        output(f"{extra.replace('_', '-')}-exchange.json", blinded)
        return

    decisions = {}
    for judge in ("judge_1", "judge_2"):
        blinded, keys = blind_exchange(units, configuration["shuffle_seeds"][judge])
        exchange = private / f"{judge.replace('_', '-')}-exchange.json"
        require(digest(read_json(exchange)) == digest(blinded), "Tier B exported exchange differs from verified packets")
        decisions[judge] = import_judge(bound_json(artifacts[judge]), blinded, keys, configuration, judge)
    consensus = reconcile(decisions["judge_1"], decisions["judge_2"])
    record = {"version": "tier-b-consensus-v1", "units": consensus, "judges": decisions}
    seed = configuration["human_sampling_seed"]
    sample = audit_sample(links, consensus, scope, human, seed)
    if action == "reconcile":
        output("consensus.json", record)
        output("sample.json", sample)
        return

    require(record == bound_json(artifacts["consensus"]) and sample == bound_json(artifacts["sample"]),
            "Tier B aggregate release requires the frozen consensus and audit sample")
    human_exchange, human_crosswalk = blind_exchange(units, seed)
    if status == "sampled":
        output("human-input.json", _human_cases(sample["decisions"], human_exchange, human_crosswalk, themes, indexes))
        return

    claim_aliases = {binding.unit_id: binding.claim_ids for binding in human_crosswalk.values()}
    initial_sha256 = artifacts["human_decisions"]["sha256"]
    initial, needs_expansion = verify_initial_human(bound_json(artifacts["human_decisions"]), sample, consensus, scope,
                                                   artifacts["sample"]["sha256"], claim_aliases)

    def expansion_plan(companies, additions):
        return {"initial_sha256": initial_sha256, "expansion_cohort": companies,
                "cases": _human_cases(additions, human_exchange, human_crosswalk, themes, indexes)}

    if action == "human-input":
        path = path_value(extra)
        private_path(path, repo, accepted_roots)
        companies = list(cohort_file(read_bytes(path), 8))
        verify_expansion_cohort(companies, needs_expansion, cohort, human)
        additions = expansion_selection(links, consensus, scope, companies, seed, initial)
        output("human-expansion-input.json", expansion_plan(companies, additions))
        return

    expansion = bound_json(artifacts["human_expansion"])
    fields(expansion, "version initial_sha256 expansion_cohort decisions")
    companies = expansion["expansion_cohort"]
    verify_expansion_cohort(companies, needs_expansion, cohort, human)
    additions = expansion_selection(links, consensus, scope, companies, seed, initial)
    if companies:
        require(digest(read_json(private / "human-expansion-input.json")) == digest(expansion_plan(companies, additions)),
                "Tier B audit expansion differs from the frozen selection")
    audit = verify_human_expansion(expansion, initial_sha256, initial, additions, consensus, scope, claim_aliases)
    detail = company_rows(links, consensus, scope)
    output(RESULT_FILES["company_summary"], detail)
    summary = aggregate(detail, excluded)
    summary["human_validation"] = audit
    write_once(public, public_report(summary, detail))
    output(RESULT_FILES["private_summary"], summary)
    output(RESULT_FILES["receipt"], {
        "version": "tier-b-execution-receipt-v1",
        "status": "reported",
        "manifest_sha256": digest(data),
        "outputs": {**{key: bind(private / filename) for key, filename in RESULT_FILES.items() if key != "receipt"},
                    "public_report": bind(public)},
    })
