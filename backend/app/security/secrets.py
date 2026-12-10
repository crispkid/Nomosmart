"""Runtime secret references: how configuration points at credentials without storing them.

Settings such as model API keys keep a reference, and the value is read from a mounted file only
when it is needed:

- `compose-secret://NAME` reads `<compose_secret_mount_root>/NAME` (Docker Compose secrets);
- `k8s-secret://NAME#KEY` reads `<kubernetes_secret_mount_root>/NAME/KEY` (a mounted
  Kubernetes Secret);
- `env:NAME` reads an environment variable, outside production only;
- `vault://` is a retired format; such references must be migrated before this release runs.

In production a reference must also be listed in `runtime_secret_allowed_refs`
("NAME#KEY" for Kubernetes, the full reference for Compose), so configuration can only name
secrets that were deliberately mounted for this workload.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from urllib.parse import unquote, urlsplit

from app.core.config import Settings
from app.core.errors import AppError


# Names and keys become path segments under the mount root, so only Kubernetes-style
# characters are allowed (no "/"), and "." and ".." are refused.
_REFERENCE_SEGMENT = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


@dataclass(frozen=True)
class RuntimeSecretReference:
    provider: str
    name: str
    key: str | None = None


def _valid_segment(value: str) -> bool:
    return (
        bool(value)
        and len(value) <= 253
        and value not in {".", ".."}
        and all(character in _REFERENCE_SEGMENT for character in value)
    )


def parse_runtime_secret_reference(value: str) -> RuntimeSecretReference:
    """Parse the closed CHG-260 Kubernetes/Docker Secret reference surface."""

    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise AppError(
            "runtime_secret_reference_invalid",
            "Runtime secret reference is invalid",
            status_code=422,
        ) from exc
    if (
        parsed.username
        or parsed.password
        or port is not None
        or parsed.query
        or parsed.path not in {"", "/"}
    ):
        raise AppError(
            "runtime_secret_reference_invalid",
            "Runtime secret reference is invalid",
            status_code=422,
        )

    name = unquote(parsed.netloc)
    if not _valid_segment(name):
        raise AppError(
            "runtime_secret_reference_invalid",
            "Runtime secret reference is invalid",
            status_code=422,
        )

    if parsed.scheme == "k8s-secret":
        key = unquote(parsed.fragment)
        if not _valid_segment(key):
            raise AppError(
                "runtime_secret_reference_invalid",
                "Runtime secret reference is invalid",
                status_code=422,
            )
        return RuntimeSecretReference(provider="kubernetes", name=name, key=key)
    if parsed.scheme == "compose-secret" and not parsed.fragment:
        return RuntimeSecretReference(provider="compose", name=name)
    raise AppError(
        "runtime_secret_reference_invalid",
        "Runtime secret reference must use a supported mounted Secret provider",
        status_code=422,
    )


def validate_runtime_secret_reference(settings: Settings, reference: str) -> None:
    if reference.startswith("vault://"):
        raise AppError(
            "legacy_vault_reference_requires_migration",
            "Vault references are no longer supported; use a mounted Secret reference",
            status_code=422,
        )
    if settings.app_env != "production" and reference.startswith("env:"):
        name = reference.removeprefix("env:")
        if name and name.replace("_", "").isalnum():
            return
        raise AppError(
            "runtime_secret_reference_invalid",
            "Runtime secret reference is invalid",
            status_code=422,
        )
    parse_runtime_secret_reference(reference)


def _allowed_kubernetes_refs(settings: Settings) -> frozenset[str]:
    return frozenset(
        item.strip()
        for item in settings.runtime_secret_allowed_refs.split(",")
        if item.strip()
    )


def _mounted_secret_file(settings: Settings, reference: RuntimeSecretReference) -> Path:
    """Return the resolved path of a mounted secret after checking that it is safe to read.

    The resolved target (links followed) must stay under the mount root and be a non-empty,
    readable regular file; in production it must also not be readable by group or others. Every
    failure is reported the same way (503), without saying which check failed.
    """
    if reference.provider == "kubernetes":
        canonical = f"{reference.name}#{reference.key}"
        allowlist = _allowed_kubernetes_refs(settings)
        if (
            settings.app_env == "production"
            and canonical not in allowlist
        ):
            raise AppError(
                "runtime_secret_reference_denied",
                "Runtime secret reference is not mounted for this workload",
                status_code=403,
            )
        root = Path(settings.kubernetes_secret_mount_root)
        target = root / reference.name / str(reference.key)
    else:
        canonical = f"compose-secret://{reference.name}"
        if settings.app_env == "production" and canonical not in _allowed_kubernetes_refs(settings):
            raise AppError("runtime_secret_reference_denied", "Runtime secret reference is not mounted for this workload", status_code=403)
        root = Path(settings.compose_secret_mount_root)
        target = root / reference.name

    try:
        root_resolved = root.resolve(strict=True)
        target_resolved = target.resolve(strict=True)
        target_resolved.relative_to(root_resolved)
        details = target_resolved.stat()
        if not root.is_absolute() or not stat.S_ISREG(details.st_mode) or details.st_size == 0 or not os.access(target_resolved, os.R_OK):
            raise OSError
        if settings.app_env == "production" and stat.S_IMODE(details.st_mode) & 0o077:
            raise OSError
    except (OSError, ValueError) as exc:
        raise AppError(
            "runtime_secret_unavailable",
            "Mounted runtime secret is unavailable",
            status_code=503,
        ) from exc
    return target_resolved


def validate_runtime_secret_mount(settings: Settings, reference: str) -> None:
    """Check allowed mount metadata without opening or copying its secret value."""
    validate_runtime_secret_reference(settings, reference)
    if settings.app_env != "production" and reference.startswith("env:"):
        name = reference.removeprefix("env:")
        if not os.environ.get(name):
            raise AppError("runtime_secret_unavailable", "Runtime secret is unavailable", status_code=503)
        return
    _mounted_secret_file(settings, parse_runtime_secret_reference(reference))


def _read_mounted_secret(settings: Settings, reference: RuntimeSecretReference) -> str:
    target = _mounted_secret_file(settings, reference)
    try:
        # Secret files are often written with a trailing newline; it is not part of the value.
        value = target.read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, ValueError) as exc:
        raise AppError("runtime_secret_unavailable", "Mounted runtime secret is unavailable", status_code=503) from exc
    if not value:
        raise AppError(
            "runtime_secret_unavailable",
            "Mounted runtime secret is unavailable",
            status_code=503,
        )
    return value


def resolve_runtime_secret(settings: Settings, reference: str) -> str:
    """Return the secret value for a reference (formats in the module docstring)."""
    if reference.startswith("vault://"):
        raise AppError(
            "legacy_vault_reference_requires_migration",
            "Legacy Vault reference must be migrated before this release can run",
            status_code=503,
        )
    if settings.app_env != "production" and reference.startswith("env:"):
        name = reference.removeprefix("env:")
        if name and name.replace("_", "").isalnum():
            value = os.getenv(name, "")
            if value:
                return value
    parsed = parse_runtime_secret_reference(reference)
    return _read_mounted_secret(settings, parsed)
