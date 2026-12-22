"""Official installation inputs; these references are not publication targets."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from .contract import FIXED_PLATFORM_IMAGES, ReleaseContractError, SHA256


LOCK_PATH = Path(__file__).resolve().parents[1] / "external-dependencies.lock.json"
PLATFORMS = frozenset({"linux/amd64", "linux/arm64"})
OFFICIAL_REPOSITORIES = {
    "migration": "flyway/flyway",
    "postgresql": "postgres",
    "postgresql_operator": "ghcr.io/cloudnative-pg/postgresql",
    "redis": "redis",
    "rustfs": "rustfs/rustfs",
    "opensearch": "opensearchproject/opensearch",
    "neo4j": "neo4j",
    "keycloak": "quay.io/keycloak/keycloak",
    "edge": "nginx",
    "debug_proxy": "alpine/socat",
    "cloudnativepg_operator": "ghcr.io/cloudnative-pg/cloudnative-pg",
    "barman_cloud_plugin": "ghcr.io/cloudnative-pg/plugin-barman-cloud",
    "barman_cloud_sidecar": "ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar",
    "pgbouncer": "ghcr.io/cloudnative-pg/pgbouncer",  # CHG-614 POOLER614-001: Helm postgresql.pooler
}
# CHG-615 FIXPKG615-001: an image added to the protocol inventory is required only in protocol locks of the release
# that added it and later, so a package of an earlier release still verifies with the current tools. (The legacy lock
# keeps its fixed release label and always holds the full inventory.)
ADDED_IN = {"pgbouncer": (0, 6, 5)}


def _release_tuple(version: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version) if isinstance(version, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def repositories_for(repositories: dict[str, str], version: str) -> dict[str, str]:
    """The inventory a lock of `version` holds: every image except those added in a later release."""
    release = _release_tuple(version)
    if release is None:
        return dict(repositories)
    return {name: repo for name, repo in repositories.items() if release >= ADDED_IN.get(name, (0, 0, 0))}


OFFICIAL_DOWNLOADS = {
    "opensearch_repository_s3": r"https://artifacts\.opensearch\.org/releases/plugins/repository-s3/(\d+\.\d+\.\d+)/repository-s3-\1\.zip",
    "cloudnativepg_manifest": r"https://raw\.githubusercontent\.com/cloudnative-pg/cloudnative-pg/v(\d+\.\d+\.\d+)/releases/cnpg-\1\.yaml",
    "barman_manifest": r"https://github\.com/cloudnative-pg/plugin-barman-cloud/releases/download/v\d+\.\d+\.\d+/manifest\.yaml",
}


def validate_dependencies(payload: Any, *, version: str) -> dict[str, Any]:
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema_version", "release_version", "images", "downloads"}
        or type(payload.get("schema_version")) is not int
        or payload["schema_version"] != 1
        or payload.get("release_version") != version
    ):
        raise ReleaseContractError("official dependency lock type or version is invalid")
    images = payload["images"]
    if not isinstance(images, dict) or set(images) != set(OFFICIAL_REPOSITORIES):
        raise ReleaseContractError("official dependency image inventory differs")
    for name, repository in OFFICIAL_REPOSITORIES.items():
        row = images[name]
        if not isinstance(row, dict) or set(row) != {"reference", "platforms"}:
            raise ReleaseContractError(f"official dependency fields differ: {name}")
        reference = row["reference"]
        pattern = re.escape(repository) + r":[A-Za-z0-9][A-Za-z0-9._-]*@sha256:[0-9a-f]{64}"
        if not isinstance(reference, str) or not re.fullmatch(pattern, reference):
            raise ReleaseContractError(f"official dependency source or digest is invalid: {name}")
        tag = reference.split("@", 1)[0].rsplit(":", 1)[1]
        if tag in {"latest", "stable", "main", "master"}:
            raise ReleaseContractError(f"official dependency requires a version tag: {name}")
        platforms = row["platforms"]
        if not isinstance(platforms, dict) or set(platforms) != PLATFORMS or any(
            not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            for digest in platforms.values()
        ):
            raise ReleaseContractError(f"official dependency platform identity is incomplete: {name}")
        if name in FIXED_PLATFORM_IMAGES and (
            repository + "@" + reference.split("@", 1)[1] != FIXED_PLATFORM_IMAGES[name]
        ):
            raise ReleaseContractError(f"official platform differs from installer contract: {name}")
    downloads = payload["downloads"]
    if not isinstance(downloads, dict) or set(downloads) != set(OFFICIAL_DOWNLOADS):
        raise ReleaseContractError("official download inventory differs")
    for name, pattern in OFFICIAL_DOWNLOADS.items():
        row = downloads[name]
        if (
            not isinstance(row, dict) or set(row) != {"url", "sha256"}
            or not isinstance(row["url"], str) or not re.fullmatch(pattern, row["url"])
            or not isinstance(row["sha256"], str) or not SHA256.fullmatch(row["sha256"])
        ):
            raise ReleaseContractError(f"official download URL or checksum is invalid: {name}")
    opensearch_version = images["opensearch"]["reference"].split("@", 1)[0].rsplit(":", 1)[1]
    if f"/repository-s3/{opensearch_version}/" not in downloads["opensearch_repository_s3"]["url"]:
        raise ReleaseContractError("OpenSearch and repository-s3 versions differ")
    return payload


def load_dependencies(path: Path = LOCK_PATH, *, version: str = "0.2.0") -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ReleaseContractError("official dependency lock is unavailable or invalid") from exc
    return validate_dependencies(payload, version=version)


def installer_images(application_images: dict[str, str], dependencies: dict[str, Any]) -> dict[str, str]:
    """The installer's PostgreSQL image is the CNPG operand, not standalone PG."""
    result = dict(application_images)
    result.update({name: dependencies["images"][name]["reference"] for name in (
        "migration", "redis", "rustfs", "opensearch", "neo4j", "keycloak"
    )})
    result["postgresql"] = dependencies["images"]["postgresql_operator"]["reference"]
    return result


PROTOCOL_LOCK_PATH = LOCK_PATH.with_name("external-dependencies.protocol.lock.json")
PROTOCOL_REPOSITORIES = {name: repo for name, repo in OFFICIAL_REPOSITORIES.items() if name != "keycloak"}


def validate_protocol_dependencies(payload: Any, *, version: str) -> dict[str, Any]:
    if (not isinstance(payload, dict) or set(payload) != {"schema_version", "auth_contract_revision", "release_version", "images", "downloads"}
            or type(payload.get("schema_version")) is not int or payload["schema_version"] != 2
            or type(payload.get("auth_contract_revision")) is not int or payload["auth_contract_revision"] != 2
            or payload.get("release_version") != version):
        raise ReleaseContractError("protocol dependency lock type or version is invalid")
    repositories = repositories_for(PROTOCOL_REPOSITORIES, version)
    if not isinstance(payload["images"], dict) or set(payload["images"]) != set(repositories):
        raise ReleaseContractError("protocol dependency image inventory differs")
    # Keep the current inventory explicit; historical schemas retain their rules.
    for name, repository in repositories.items():
        row = payload["images"][name]
        if not isinstance(row, dict) or set(row) != {"reference", "platforms"}:
            raise ReleaseContractError(f"protocol dependency fields differ: {name}")
        reference = row["reference"]
        if not isinstance(reference, str) or not re.fullmatch(re.escape(repository)+r":[A-Za-z0-9][A-Za-z0-9._-]*@sha256:[0-9a-f]{64}", reference):
            raise ReleaseContractError(f"protocol dependency source or digest is invalid: {name}")
        if reference.split("@",1)[0].rsplit(":",1)[1] in {"latest","stable","main","master"}:
            raise ReleaseContractError(f"protocol dependency requires a version tag: {name}")
        platforms = row["platforms"]
        if not isinstance(platforms, dict) or set(platforms) != PLATFORMS or any(not isinstance(d,str) or not re.fullmatch(r"sha256:[0-9a-f]{64}",d) for d in platforms.values()):
            raise ReleaseContractError(f"protocol dependency platforms are incomplete: {name}")
        if name in FIXED_PLATFORM_IMAGES and repository+"@"+reference.split("@",1)[1] != FIXED_PLATFORM_IMAGES[name]:
            raise ReleaseContractError(f"protocol platform differs from installer contract: {name}")
    if not isinstance(payload["downloads"],dict) or set(payload["downloads"]) != set(OFFICIAL_DOWNLOADS):
        raise ReleaseContractError("protocol download inventory differs")
    for name, pattern in OFFICIAL_DOWNLOADS.items():
        row = payload["downloads"][name]
        if (not isinstance(row,dict) or set(row)!={"url","sha256"} or not isinstance(row["url"],str)
                or not re.fullmatch(pattern,row["url"]) or not isinstance(row["sha256"],str) or not SHA256.fullmatch(row["sha256"])):
            raise ReleaseContractError(f"protocol download URL or checksum is invalid: {name}")
    search_version=payload["images"]["opensearch"]["reference"].split("@",1)[0].rsplit(":",1)[1]
    if f"/repository-s3/{search_version}/" not in payload["downloads"]["opensearch_repository_s3"]["url"]:
        raise ReleaseContractError("OpenSearch and repository-s3 versions differ")
    return payload


def load_protocol_dependencies(path: Path = PROTOCOL_LOCK_PATH, *, version: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ReleaseContractError("protocol dependency lock is unavailable or invalid") from exc
    return validate_protocol_dependencies(payload, version=version)


def protocol_installer_images(application_images: dict[str, str], dependencies: dict[str, Any]) -> dict[str, str]:
    result = dict(application_images)
    result.update({name:dependencies["images"][name]["reference"] for name in ("migration","redis","rustfs","opensearch","neo4j")})
    result["postgresql"] = dependencies["images"]["postgresql_operator"]["reference"]
    return result
