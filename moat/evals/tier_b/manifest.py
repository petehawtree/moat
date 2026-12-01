"""Private Tier B execution manifests. Each phase freeze is a new file."""

from __future__ import annotations

import os
import platform
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from moat.evals.constants import PROFILE_NAMES, RUN_IDS, SNAPSHOT_BYTES, SNAPSHOT_SHA256
from moat.evals.manifest import _git_state, validate_manifest as validate_mechanical
from moat.evals.util import path_is_within, sha256_file

from .benchmark import PROFILE, cohort_file
from .contracts import RETRY_POLICY, RUNS, TierBError, fields, is_digest, nonempty, path_value, read_bytes, read_json, require
from .evidence import timestamp
from .judging import OUTPUT_SCHEMA

VERSION = "tier-b-manifest-v1"
MANIFEST_KEYS = ("version mode status specs mechanical run_sets benchmark_directory artifacts profile "
                 "judging harness outputs previous mechanical_output_roots")
ACCEPTED_MECHANICAL_SHA256 = "b215c82866369a1f8f4faf422c995210e29dc7d2521568ba83d1f7da1ea6eb15"
SPECS = {
    "base": ("v1", "eval-spec-v1.md", "76ad487b10f1e114ff4ccd01247a110821cb495de43ed618f9b32f4a5a1163d6"),
    "amendment_1": ("v1-amendment-1", "eval-spec-v1-amendment-1.md",
                    "fa95f4be7445abcae9514b18b75963b47b099db311eaf2a109030e9ece46d8a3"),
    "amendment_2": ("v1-amendment-2", "eval-spec-v1-amendment-2.md",
                    "d7c89613d10f705c71d9872a6c43ee325c95e6fc5738dd2a37991713591d5131"),
    "tier_b": ("tier-b-judge-v1", "tier-b-judge-spec-v1.md",
               "6beb7489294cf4963aa3c352ef0152c2d92b3048a9923b8fd9b53f7c5a47880d"),
}
SUPPORT = {
    "profile": "tier-b-input-selection-v1.json",
    "prompt": "tier-b-match-prompt-v1.md",
    "schema": "tier-b-match-output-v1.schema.json",
}
PHASES = {
    "inputs_frozen": ("cohort", "human_cohort", "exclusions", "inventory", "profile_approval", "evidence_baseline",
                      "evidence_candidate", "initial_themes"),
    "themes_frozen": ("atomicity_log", "atomic_themes"),
    "scope_frozen": ("scope_1", "scope_2", "scope_consensus"),
    "ready": ("packet_baseline", "packet_candidate"),
    "judged": ("judge_1", "judge_2"),
    "sampled": ("consensus", "sample"),
    "human_frozen": ("human_decisions",),
    "validated": ("human_expansion",),
}
RESULT_FILES = {"company_summary": "company-summary.json", "private_summary": "summary.json", "receipt": "receipt.json"}
READY_PHASES = tuple(PHASES)[3:]


def phase_artifacts(status: str) -> set[str]:
    require(nonempty(status) and status in PHASES, "invalid Tier B execution status")
    result = set()
    for phase, keys in PHASES.items():
        result.update(keys)
        if phase == status:
            return result
    raise AssertionError("unreachable Tier B phase")


def file_hash(path: Path) -> str:
    try:
        require(path.is_file(), "Tier B bound file is missing")
        return sha256_file(path)
    except OSError:
        raise TierBError("Tier B bound file is unreadable") from None


def bind(path: Path) -> dict:
    return {"path": str(path.resolve()), "sha256": file_hash(path)}


def _reference(value, keys="path sha256") -> Path:
    fields(value, keys, "invalid Tier B file binding")
    require(is_digest(value["sha256"]), "invalid Tier B SHA-256")
    return path_value(value["path"])


def verified_ref(value):
    path = _reference(value)
    require(file_hash(path) == value["sha256"], "Tier B artifact hash mismatch")
    return path


def bound_json(value):
    return read_json(_reference(value), value["sha256"])


def snapshot_path(value):
    path = _reference(value, "path sha256 profile")
    require(path.name.lower() != "moat.db" and path.suffix.lower() in (".db", ".sqlite", ".sqlite3"),
            "Tier B requires a named immutable snapshot")
    try:
        require(path.is_file() and not path.stat().st_mode & 0o222
                and not any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")),
                "Tier B snapshot is mutable, missing or has SQLite sidecars")
    except OSError:
        raise TierBError("Tier B snapshot cannot be verified") from None
    return path


def _database(value):
    path = snapshot_path(value)
    require(file_hash(path) == value["sha256"], "Tier B snapshot hash mismatch")
    return path


def _checked_sha_file(sidecar, relative, expected):
    try:
        lines = read_bytes(sidecar).decode("utf-8").splitlines()
    except UnicodeError:
        raise TierBError("invalid Tier B checksum sidecar") from None
    require(f"{expected}  {relative}" in lines, "Tier B checksum sidecar mismatch")


def frozen_specs(repo):
    result = {}
    for key, (version, filename, expected) in SPECS.items():
        relative = f"docs/evals/{filename}"
        doc = bind(repo / relative)
        checksum = bind(repo / (relative + ".sha256"))
        require(doc["sha256"] == expected, "Tier B frozen specification hash mismatch")
        _checked_sha_file(Path(checksum["path"]), relative, expected)
        result[key] = {**doc, "checksum": checksum, "version": version, "status": "FROZEN"}
    return result


def support_ref(repo, name):
    relative = f"docs/evals/{SUPPORT[name]}"
    ref = bind(repo / relative)
    sidecar = relative + ".sha256" if name == "profile" else "docs/evals/tier-b-match-protocol-v1.sha256"
    _checked_sha_file(repo / sidecar, relative, ref["sha256"])
    return ref


def _judging(value, repo):
    fields(value, "prompt schema sessions shuffle_seeds human_sampling_seed retry")
    for name in ("prompt", "schema"):
        _reference(value[name])
        require(value[name] == support_ref(repo, name), "Tier B judge protocol hash mismatch")
    require(bound_json(value["schema"]) == OUTPUT_SCHEMA and value["retry"] == RETRY_POLICY,
            "Tier B judge protocol or retry policy mismatch")
    slots = fields(value["sessions"], "judge_1 judge_2")
    for judge in slots.values():
        fields(judge, "session model runtime")
        require(nonempty(judge["session"]) and nonempty(judge["model"]), "unbound Tier B judge model or session")
        fields(judge["runtime"], "client client_version transport")
        require(all(nonempty(item) for item in judge["runtime"].values()), "unbound Tier B judge runtime")
    require(slots["judge_1"]["session"] != slots["judge_2"]["session"], "Tier B judges must use separate sessions")
    seeds = fields(value["shuffle_seeds"], "judge_1 judge_2")
    require(all(is_digest(seed) for seed in seeds.values()) and seeds["judge_1"] != seeds["judge_2"]
            and is_digest(value["human_sampling_seed"]) and value["human_sampling_seed"] not in seeds.values(),
            "invalid or reused Tier B deterministic seed")


def mechanical_roots(data, mechanical):
    roots = data["mechanical_output_roots"]
    require(isinstance(roots, list) and bool(roots) and all(nonempty(value) for value in roots)
            and roots == sorted(set(roots)), "invalid Tier B protected mechanical output roots")
    declared = {path_value(value) for value in roots}
    require(all(root.is_dir() for root in declared), "Tier B protected mechanical output root is missing")
    return declared | {mechanical.parent}


def private_path(path, repo, accepted_roots):
    require(not path_is_within(path, repo) and not any(path_is_within(path, root) for root in accepted_roots),
            "Tier B private path overlaps protected storage")


def output_paths(private, public, repo, accepted_roots, protected):
    private_path(private, repo, accepted_roots)
    require(not path_is_within(public, private) and not any(
        path_is_within(public, root) or path_is_within(root, public) or path_is_within(root, private)
        for root in accepted_roots
    ), "Tier B output directories overlap protected storage")
    protected_ids = {_file_identity(path) for path in protected if path.is_file()}
    for item in protected:
        require(public != item and not path_is_within(item, public), "Tier B public output overlaps an input")
    require(not public.is_file() or _file_identity(public) not in protected_ids, "Tier B public output aliases an input")
    for target in (*RESULT_FILES.values(), "review-input.json", "judge-1-exchange.json", "judge-2-exchange.json"):
        output = private / target
        require(not output.is_symlink() and output.resolve() == output and output not in protected
                and (not output.is_file() or _file_identity(output) not in protected_ids),
                "Tier B private output overlaps an input")


def _file_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def validate_manifest(data, repo: Path, *, verify_git=True):
    fields(data, MANIFEST_KEYS)
    require(data["version"] == VERSION and data["mode"] in ("development", "authoritative"),
            "unknown Tier B manifest version or mode")
    phase = data["status"]
    expected = phase_artifacts(phase)
    fields(data["specs"], " ".join(SPECS))
    for spec in data["specs"].values():
        _reference(spec, "path sha256 checksum version status")
        _reference(spec["checksum"])
    require(data["specs"] == frozen_specs(repo), "Tier B frozen specification bindings differ")

    mechanical_path = verified_ref(data["mechanical"])
    accepted_roots = mechanical_roots(data, mechanical_path)
    mechanical = bound_json(data["mechanical"])
    validate_mechanical(mechanical)
    authoritative = data["mode"] == "authoritative"
    if authoritative:
        require(data["mechanical"]["sha256"] == ACCEPTED_MECHANICAL_SHA256
                and mechanical["evaluation_mode"] == "authoritative", "Tier B accepted November manifest mismatch")

    paths = {}
    run_sets = fields(data["run_sets"], "baseline candidate")
    for run in RUNS:
        row = fields(run_sets[run], "database runs")
        accepted = mechanical["run_sets"][run]["database"]
        require(row["runs"] == RUN_IDS[run]
                and row["database"] == {**accepted, "path": str((mechanical_path.parent / accepted["path"]).resolve())}
                and accepted["profile"] == PROFILE_NAMES[run], "Tier B run bindings differ from mechanical manifest")
        paths[run] = _database(row["database"])
        if authoritative:
            require(row["database"]["sha256"] == SNAPSHOT_SHA256[run]
                    and paths[run].stat().st_size == SNAPSHOT_BYTES[run], "Tier B frozen snapshot mismatch")
    require(not paths["baseline"].samefile(paths["candidate"]), "Tier B snapshots alias each other")

    directory = path_value(data["benchmark_directory"])
    private_path(directory, repo, accepted_roots)
    require(directory.is_dir(), "Tier B benchmark directory is missing")
    artifacts = fields(data["artifacts"], " ".join(expected), "Tier B artifacts are incomplete for execution status")
    artifact_paths = []
    for ref in artifacts.values():
        item = verified_ref(ref)
        private_path(item, repo, accepted_roots)
        artifact_paths.append(item)
    distinct = [mechanical_path, *paths.values(), *artifact_paths]
    require(len({_file_identity(path) for path in distinct}) == len(distinct),
            "Tier B artifact files must be distinct")
    require(not any(path_is_within(path, directory) for path in artifact_paths),
            "Tier B artifacts overlap the source record directory")
    _reference(data["profile"])
    require(data["profile"] == support_ref(repo, "profile") and bound_json(data["profile"]) == PROFILE,
            "Tier B input-selection profile mismatch")
    approval = bound_json(artifacts["profile_approval"])
    fields(approval, "approved_by profile_sha256")
    require(approval == {"approved_by": "Pete", "profile_sha256": data["profile"]["sha256"]},
            "Tier B input-selection profile requires owner approval")
    cohort, human, excluded = (
        cohort_file(read_bytes(Path(artifacts[key]["path"]), artifacts[key]["sha256"]), count)
        for key, count in (("cohort", 24), ("human_cohort", 8), ("exclusions", 2))
    )
    require(set(human) <= set(cohort) and not set(excluded) & set(cohort), "inconsistent Tier B cohort bindings")

    if phase in READY_PHASES:
        _judging(data["judging"], repo)
    else:
        require(data["judging"] is None, "Tier B judge configuration is populated before ready status")
    harness = fields(data["harness"], "git_commit git_dirty timestamp runtime")
    require(isinstance(harness["git_commit"], str) and re.fullmatch(r"[a-f0-9]{40}", harness["git_commit"])
            and type(harness["git_dirty"]) is bool and not (authoritative and harness["git_dirty"]),
            "invalid Tier B Git provenance")
    timestamp(harness["timestamp"])
    runtime = fields(harness["runtime"], "python sqlite platform")
    require(all(nonempty(value) for value in runtime.values()), "invalid Tier B runtime provenance")
    if verify_git:
        require((harness["git_commit"], harness["git_dirty"]) == _git_state(repo) and runtime == current_runtime(),
                "Tier B harness Git or runtime differs from manifest")
    outputs = fields(data["outputs"], "private_directory public_report")
    private, public = (path_value(outputs[key]) for key in ("private_directory", "public_report"))
    require(not path_is_within(private, directory) and not path_is_within(directory, private)
            and not path_is_within(public, directory), "Tier B output overlaps benchmark storage")
    protected = [mechanical_path, directory, *artifact_paths, *paths.values()]
    output_paths(private, public, repo, accepted_roots, protected)
    _validate_history(data, repo, accepted_roots)
    return cohort, human, excluded


def current_runtime():
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "platform": platform.platform()}


def _validate_history(data, repo, accepted_roots):
    stages = tuple(PHASES)
    position = stages.index(data["status"])
    cursor = data
    while position:
        binding = cursor["previous"]
        path = _reference(binding)
        private_path(path, repo, accepted_roots)
        require(not path_is_within(path, Path(data["benchmark_directory"]))
                and path != Path(data["outputs"]["public_report"]), "Tier B history overlaps protected storage")
        previous = fields(bound_json(binding), MANIFEST_KEYS)
        position -= 1
        require(previous["status"] == stages[position], "Tier B phase history is out of order")
        invariant = ("version", "mode", "specs", "mechanical", "run_sets", "benchmark_directory", "profile", "outputs",
                     "mechanical_output_roots")
        require(all(previous[key] == data[key] for key in invariant), "Tier B phase history changes frozen bindings")
        harness = fields(previous["harness"], "git_commit git_dirty timestamp runtime")
        require(all(harness[key] == data["harness"][key] for key in ("git_commit", "git_dirty", "runtime")),
                "Tier B phase history changes harness provenance")
        earlier = fields(previous["artifacts"], " ".join(phase_artifacts(previous["status"])))
        require(all(data["artifacts"][key] == value for key, value in earlier.items()),
                "Tier B phase history changes frozen artifacts")
        expected_judging = data["judging"] if previous["status"] in READY_PHASES else None
        require(previous["judging"] == expected_judging, "Tier B phase history changes frozen judging")
        cursor = previous
    require(cursor["previous"] is None, "initial Tier B phase cannot have a predecessor")


def build_manifest(config, repo: Path):
    """Build a fully bound snapshot for a specific completed phase."""
    fields(config, "mode status mechanical baseline_db candidate_db benchmark_directory artifacts judging outputs previous "
                   "mechanical_output_roots")
    phase = config["status"]
    fields(config["artifacts"], " ".join(phase_artifacts(phase)))
    mechanical = bind(path_value(config["mechanical"]))
    run_sets = {
        run: {"database": {**bind(path_value(config[f"{run}_db"])), "profile": PROFILE_NAMES[run]}, "runs": RUN_IDS[run]}
        for run in RUNS
    }
    judging = config["judging"]
    if phase in READY_PHASES:
        fields(judging, "sessions shuffle_seeds human_sampling_seed")
        judging = {**judging, **{name: support_ref(repo, name) for name in ("prompt", "schema")}, "retry": RETRY_POLICY}
    git_commit, git_dirty = _git_state(repo)
    data = {"version": VERSION, "mode": config["mode"], "status": phase, "specs": frozen_specs(repo),
            "mechanical": mechanical, "mechanical_output_roots": config["mechanical_output_roots"],
            "run_sets": run_sets, "benchmark_directory": config["benchmark_directory"],
            "artifacts": {key: bind(path_value(value)) for key, value in config["artifacts"].items()},
            "profile": support_ref(repo, "profile"), "judging": judging,
            "harness": {"git_commit": git_commit, "git_dirty": git_dirty,
                        "timestamp": datetime.now(timezone.utc).isoformat(), "runtime": current_runtime()},
            "outputs": config["outputs"],
            "previous": bind(path_value(config["previous"])) if config["previous"] is not None else None}
    validate_manifest(data, repo)
    return data
