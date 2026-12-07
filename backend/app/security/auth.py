from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.db.session import get_db


# CHG-535 AUTHFIX535-009: the pre-protocol external JWT validator was removed; sessions are server-owned.
@dataclass(frozen=True)
class IdentityPrincipal:
    subject: str
    employee_id: str | None
    email: str | None
    display_name: str | None
    groups: tuple[str, ...]
    session_id: str | None
    auth_time: int | None
    issuer: str = ""
    audience: str = ""
    token_id: str | None = None
    issued_at: datetime = datetime.fromtimestamp(0, UTC)
    expires_at: datetime = datetime.fromtimestamp(0, UTC)
    user_id: UUID | None = None
    login_method: str = "oidc"


def get_current_principal(
    request: Request,
    session: Session = Depends(get_db),
) -> IdentityPrincipal:
    from app.security.session_auth import principal_from_session
    return principal_from_session(request, session)


def token_digest(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()
