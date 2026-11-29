"""Assemble a v6 signed release (CHG-503 PKG503-002).

The local evidence directory is verified with the complete v5 risk-reviewed rules (gates,
platform-scope approval, quality readiness, critical E2E, coverage) before any key operation.
The signed package carries runtime content only; the evidence stays in the release work
directory and is bound to the package by a local evidence-binding record.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import tempfile

from .contract import _bounded_file, sha256_file, verify_release_package
from .local_verified import _prepare_local_inputs, _stage_local_release, copy_protocol_runtime


def evidence_tree_digest(evidence_dir: Path) -> dict:
    """Digest of every regular file under the evidence directory, in sorted path order."""
    from .cli import ReleaseBuildError
    import hashlib
    rows = []
    for path in sorted(evidence_dir.rglob("*")):
        if path.is_symlink():
            raise ReleaseBuildError("release evidence contains a symlink: " + path.relative_to(evidence_dir).as_posix())
        if path.is_file():
            rows.append(f"{sha256_file(path)}  {path.relative_to(evidence_dir).as_posix()}")
    text = "\n".join(rows) + "\n"
    return {"files": len(rows), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def verify_reviewed_evidence(*, repo: Path, commit: str, release_id: str, image_inventory: Path,
        evidence_dir: Path, signing_fingerprint: str):
    """Run the full v5 evidence verification in a temporary staging directory."""
    from . import contract_v5
    inputs = _prepare_local_inputs(contract_v5, repo=repo, commit=commit, release_id=release_id,
        image_inventory=image_inventory, evidence_dir=evidence_dir, reviewed=True)
    with tempfile.TemporaryDirectory(prefix="nomosmart-evidence-check-") as temporary:
        _stage_local_release(contract_v5, inputs, Path(temporary).resolve() / f"nomosmart-{release_id}",
            commit=commit, release_id=release_id, signing_fingerprint=signing_fingerprint)
    return inputs


def _stage_signed_release(inputs, staging: Path, *, commit: str, release_id: str, signing_fingerprint: str):
    from . import contract_v6
    from .cli import _chart_digest, _chart_version, _git, _payload_inventory
    repo = inputs["repo"]
    runtime_inventory = copy_protocol_runtime(repo, staging)
    chart = staging / "deploy/helm/nomosmart"
    manifest = {
        "schema_version": contract_v6.SCHEMA_VERSION, "package_type": contract_v6.PACKAGE_TYPE,
        "purpose": contract_v6.PURPOSE, "release_id": release_id, "auth_contract_revision": 2,
        "created_at": _git(repo, "show", "-s", "--format=%cI", commit), "source": inputs["source"],
        "signing": {"type": "openpgp-detached", "fingerprint": signing_fingerprint.upper()},
        "compatibility": {"application": release_id, "api": "v1", "chart_version": _chart_version(chart),
            "chart_sha256": _chart_digest(chart)},
        "application_images": inputs["images"], "files": _payload_inventory(staging),
    }
    for name, relative in {"external_dependencies": "deploy/release/external-dependencies.protocol.lock.json",
            "migration_contract": "deploy/migrations/release-contract.json"}.items():
        manifest[name] = {"path": relative, "sha256": sha256_file(staging / relative)}
    contract_v6.validate_manifest(manifest)
    contract_v6.verify_payload(staging, manifest)
    return manifest, runtime_inventory


def dry_run_signed_release(*, repo: Path, commit: str, release_id: str, image_inventory: Path,
        evidence_dir: Path, signing_fingerprint: str) -> dict:
    """Everything release signing checks, without any key operation or output."""
    inputs = verify_reviewed_evidence(repo=repo, commit=commit, release_id=release_id,
        image_inventory=image_inventory, evidence_dir=evidence_dir, signing_fingerprint=signing_fingerprint)
    with tempfile.TemporaryDirectory(prefix="nomosmart-dryrun-") as temporary:
        staging = Path(temporary).resolve() / f"nomosmart-{release_id}"
        manifest, _ = _stage_signed_release(inputs, staging, commit=commit, release_id=release_id,
            signing_fingerprint=signing_fingerprint)
        evidence_in_package = (staging / "evidence").exists()
    return {"dryrun": "PASS", "schema_version": manifest["schema_version"], "files": len(inputs["paths"]),
        "package_files": len(manifest["files"]), "evidence_in_package": evidence_in_package}


def assemble_signed_release(*, repo: Path, commit: str, release_id: str, image_inventory: Path,
        evidence_dir: Path, output_dir: Path, signing_fingerprint: str, public_key: Path,
        binding_output: Path, gpg_binary: str = "gpg", gpg_home: Path | None = None) -> dict:
    from .cli import (ReleaseBuildError, _chart_digest, _deterministic_archive, _git,
        _sign_attestation, _write_json, source_hygiene, source_identity)
    inputs = verify_reviewed_evidence(repo=repo, commit=commit, release_id=release_id,
        image_inventory=image_inventory, evidence_dir=evidence_dir, signing_fingerprint=signing_fingerprint)
    repo = inputs["repo"]; source = inputs["source"]
    output = output_dir.resolve()
    if output == repo or repo in output.parents:
        raise ReleaseBuildError("release output must be outside source")
    binding_output = binding_output.resolve()
    if binding_output.exists() or binding_output.is_symlink():
        raise ReleaseBuildError("evidence binding record already exists")
    output.mkdir(parents=True, exist_ok=True)
    final = output / f"nomosmart-{release_id}"; archive = output / f"nomosmart-{release_id}.tar.gz"
    if any(p.exists() or p.is_symlink() for p in (final, archive, archive.with_suffix(archive.suffix + ".next"))):
        raise ReleaseBuildError("signed release output already exists")
    with tempfile.TemporaryDirectory(prefix="nomosmart-signed-", dir=output) as temporary:
        staging = Path(temporary) / final.name
        manifest, runtime_inventory = _stage_signed_release(inputs, staging, commit=commit,
            release_id=release_id, signing_fingerprint=signing_fingerprint)
        chart = staging / "deploy/helm/nomosmart"
        _write_json(staging / "release-manifest.json", manifest)
        sums = [f"{r['sha256']}  {r['path']}" for r in manifest["files"]]
        sums.append(f"{sha256_file(staging / 'release-manifest.json')}  release-manifest.json")
        (staging / "SHA256SUMS").write_text("\n".join(sorted(sums)) + "\n", encoding="utf-8")
        _write_json(staging / "RELEASE-ATTESTATION.json", {
            "manifest_sha256": sha256_file(staging / "release-manifest.json"),
            "checksums_sha256": sha256_file(staging / "SHA256SUMS")})
        _sign_attestation(staging, signing_fingerprint=signing_fingerprint, public_key=public_key,
            gpg_binary=gpg_binary, gpg_home=gpg_home)
        result = verify_release_package(staging, purpose="signed-release", trusted_fingerprint=signing_fingerprint,
            expected_chart_sha256=_chart_digest(chart), gpg_binary=gpg_binary)
        if source_identity(repo, commit) != source:
            raise ReleaseBuildError("source changed during signed release assembly")
        for name in runtime_inventory.files:
            runtime_inventory.read(name)
        source_hygiene(repo); shutil.move(str(staging), final)
    _deterministic_archive(final, archive, int(_git(repo, "show", "-s", "--format=%ct", commit)))
    digest = evidence_tree_digest(inputs["evidence_dir"])
    binding = {
        "release_id": release_id, "source_sha": source["git_sha"],
        "evidence_dir": str(inputs["evidence_dir"]), "evidence_files": digest["files"],
        "evidence_tree_sha256": digest["sha256"], "evidence_files_verified": len(inputs["paths"]),
        "manifest_sha256": sha256_file(_bounded_file(final, "release-manifest.json")),
        "checksums_sha256": sha256_file(_bounded_file(final, "SHA256SUMS")),
        "archive_sha256": sha256_file(archive),
    }
    binding_output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(binding_output, binding)
    return {**result, "status": "created", "package_dir": str(final), "archive": str(archive),
        "archive_sha256": binding["archive_sha256"], "evidence_binding": str(binding_output)}
