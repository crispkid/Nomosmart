"""Signed release v6 (CHG-503): runtime content only; older contracts are never reinterpreted.

The package carries no gate reports, quality evidence, scan results or platform-scope
fields. Those are verified against the local evidence directory before signing
(signed_release.verify_reviewed_evidence); this contract verifies what users receive:
signature, closed inventory, dependency lock, migration contract and image digests.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Any

from .contract import CONTROL_FILES, FULL_GIT_SHA, SHA256, ReleaseContractError, _normalize_fingerprint
from .contract_v3 import _reference, verify_payload as verify_common_payload
from .publication import validate_application_images

SCHEMA_VERSION = 6
PACKAGE_TYPE = "nomosmart-signed-release"
PURPOSE = "signed-release"
FILE_REFERENCES = ("external_dependencies", "migration_contract")
FIELDS = frozenset({
    "schema_version", "package_type", "purpose", "release_id", "auth_contract_revision",
    "created_at", "source", "signing", "compatibility", "application_images", "files",
    *FILE_REFERENCES,
})
EVIDENCE_PREFIX = "evidence/"


def _reject(message: str) -> None:
    raise ReleaseContractError(message)


def validate_manifest(payload: dict[str, Any]) -> None:
    if (not isinstance(payload, dict) or set(payload) != FIELDS
            or type(payload.get("schema_version")) is not int or payload["schema_version"] != SCHEMA_VERSION
            or payload.get("package_type") != PACKAGE_TYPE or payload.get("purpose") != PURPOSE
            or type(payload.get("auth_contract_revision")) is not int or payload["auth_contract_revision"] != 2
            or not isinstance(payload.get("release_id"), str)
            or not re.fullmatch(r"\d+\.\d+\.\d+", payload["release_id"])):
        _reject("signed release identity is invalid")
    try:
        created = datetime.fromisoformat(payload["created_at"].replace("Z", "+00:00"))
        if created.tzinfo is None:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        _reject("release creation timestamp is invalid")
    source = payload["source"]
    if (not isinstance(source, dict) or set(source) != {"git_sha", "tree_sha256", "clean", "detached"}
            or not FULL_GIT_SHA.fullmatch(str(source.get("git_sha", "")))
            or not SHA256.fullmatch(str(source.get("tree_sha256", "")))
            or source.get("clean") is not True or source.get("detached") is not True):
        _reject("signed release source must be clean, detached and content-bound")
    signing = payload["signing"]
    if not isinstance(signing, dict) or set(signing) != {"type", "fingerprint"} or signing["type"] != "openpgp-detached":
        _reject("signed release requires OpenPGP detached signing")
    _normalize_fingerprint(str(signing["fingerprint"]))
    compatibility = payload["compatibility"]
    if (not isinstance(compatibility, dict) or set(compatibility) != {"application", "api", "chart_version", "chart_sha256"}
            or compatibility["application"] != payload["release_id"]
            or compatibility["chart_version"] != payload["release_id"]
            or compatibility["api"] != "v1" or not SHA256.fullmatch(str(compatibility["chart_sha256"]))):
        _reject("signed release compatibility identity is invalid")
    validate_application_images(payload["application_images"], version=payload["release_id"])
    if not isinstance(payload["files"], list) or not payload["files"]:
        _reject("signed release file inventory is empty")
    inventory: dict[str, str] = {}
    for row in payload["files"]:
        if not isinstance(row, dict) or set(row) != {"path", "sha256", "size"} or type(row["size"]) is not int or row["size"] < 0:
            _reject("signed release inventory entry is invalid")
        path = _reference({"path": row["path"], "sha256": row["sha256"]}, label="signed payload")
        if path in inventory or path in CONTROL_FILES:
            _reject("signed release inventory is duplicate or reserved")
        if path.startswith(EVIDENCE_PREFIX):
            _reject("signed release must not carry release evidence: " + path)
        inventory[path] = row["sha256"]
    for name in FILE_REFERENCES:
        path = _reference(payload[name], label=name)
        if inventory.get(path) != payload[name]["sha256"]:
            _reject("signed release reference is outside its inventory: " + name)
    if payload["external_dependencies"]["path"] != "deploy/release/external-dependencies.protocol.lock.json":
        _reject("signed release must use the protocol dependency lock")
    if payload["migration_contract"]["path"] != "deploy/migrations/release-contract.json":
        _reject("signed release migration contract location differs")


def verify_payload(root: Path, payload: dict[str, Any]):
    return verify_common_payload(root, payload, protocol_contract=True, evidence=False)
