"""Shared Tier B identifiers, strict JSON and disclosure-safe file I/O."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from moat.evals.errors import EvalHarnessError
from moat.evals.util import canonical_json, sha256_text


class TierBError(EvalHarnessError):
    """A Tier B failure with a fixed, disclosure-safe message."""


RUNS = ("baseline", "candidate")
AI_TYPES = {
    "moat": "moat",
    "moat_sources": "moat",
    "moat_contradictions": "moat",
    "management": "management",
    "risk": "risk",
    "bull": "business_quality",
}
PERSONAS = ("bear", "management_quality", "bull_thesis")
CHANNELS = (*AI_TYPES, *PERSONAS)
DIAGNOSTIC = "moat_contradictions"
SECONDARY = ("management_quality", "bull_thesis")
SECTIONS = {"management_quality": "management", "bull_thesis": "bull", DIAGNOSTIC: "moat"}
THEME_SECTION = {"management_quality": "management", "bull_thesis": "bull"}
THEME_SECTION = {channel: THEME_SECTION.get(channel, channel) for channel in CHANNELS}
RETRY_POLICY = {"maximum_attempts": 2, "retry_on": ["transport_failure", "schema_invalid"]}
RUBRIC_VERSION = "tier-b-judge-v1"


def require(condition, message: str) -> None:
    if not condition:
        raise TierBError(message)


def fields(value, expected, message="invalid Tier B object fields") -> dict:
    require(isinstance(value, dict) and value.keys() == set(expected.split()), message)
    return value


def nonempty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_digest(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def digest(value) -> str:
    return sha256_text(canonical_json(value))


def identifier(value) -> str:
    return digest(value)


def path_value(value) -> Path:
    require(nonempty(value) and "\x00" not in value, "invalid Tier B path")
    path = Path(value)
    require(path.is_absolute() and path == path.resolve(), "Tier B path must be canonical and absolute")
    return path


def _unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate key in Tier B JSON")
        result[key] = value
    return result


def _invalid_number(_):
    raise TierBError("non-finite value in Tier B JSON")


def decode_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)
    except (ValueError, RecursionError):
        raise TierBError("unreadable Tier B JSON") from None


def read_bytes(path: Path, expected: str | None = None) -> bytes:
    try:
        require(path.is_file(), "Tier B file is missing")
        raw = path.read_bytes()
    except OSError:
        raise TierBError("Tier B file is unreadable") from None
    if expected is not None:
        require(hashlib.sha256(raw).hexdigest() == expected, "Tier B artifact hash mismatch")
    return raw


def read_json(path: Path, expected: str | None = None):
    return decode_json(read_bytes(path, expected))
