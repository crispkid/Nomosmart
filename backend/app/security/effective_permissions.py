"""Effective role and user permissions (CHG-513 SYSPERM513-004..005, D513-05..06)."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Role, RolePermission, RoleUser
from app.security.permissions import RETIRED_PERMISSIONS, PermissionGrant, full_managed_grants

SYSTEM_ADMIN_ROLE_NAME = "system-admin"


def is_system_admin_role(role: Role) -> bool:
    return bool(role.is_system) and role.name == SYSTEM_ADMIN_ROLE_NAME


def _grant(row: RolePermission) -> PermissionGrant:
    return PermissionGrant(row.module_name, row.function_name, row.can_view, row.can_create, row.can_edit, row.can_delete, row.can_execute)


def role_grants(session: Session, role: Role) -> tuple[PermissionGrant, ...]:
    """What a role grants while active; a disabled or deleted role grants nothing."""
    if not role.is_active or role.deleted_at is not None:
        return ()
    if is_system_admin_role(role):
        return full_managed_grants()
    rows = session.scalars(select(RolePermission).where(RolePermission.role_id == role.id))
    return tuple(_grant(row) for row in rows if (row.module_name, row.function_name) not in RETIRED_PERMISSIONS)


def _active_roles(session: Session, user_id: UUID) -> list[Role]:
    return list(
        session.scalars(
            select(Role)
            .join(RoleUser, RoleUser.role_id == Role.id)
            .where(RoleUser.user_id == user_id, Role.is_active.is_(True), Role.deleted_at.is_(None))
            .distinct()
        )
    )


def user_grants(session: Session, user_id: UUID) -> tuple[PermissionGrant, ...]:
    """Union of the grants of every active role the user holds (any membership source)."""
    roles = _active_roles(session, user_id)
    if any(is_system_admin_role(role) for role in roles):
        return full_managed_grants()
    if not roles:
        return ()
    # CHG-535 PERF535-003: the grants of every active role in one query (the roles above are active and not deleted)
    rows = session.scalars(select(RolePermission).where(RolePermission.role_id.in_([role.id for role in roles])))
    return tuple(_grant(row) for row in rows if (row.module_name, row.function_name) not in RETIRED_PERMISSIONS)


def user_is_system_admin(session: Session, user_id: UUID) -> bool:
    return any(is_system_admin_role(role) for role in _active_roles(session, user_id))
