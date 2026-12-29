from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Boolean, CheckConstraint, case, DateTime, ForeignKey, Index, Integer, LargeBinary, Numeric, SmallInteger, String, Text, UniqueConstraint, func, text
from sqlalchemy.types import TypeDecorator
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("employee_id IS NULL OR employee_id ~ '^Z.{0,9}$'", name="employee_id_format").ddl_if(dialect="postgresql"),)

    employee_id: Mapped[str | None] = mapped_column(String(10), unique=True)
    keycloak_user_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    directory_source_id: Mapped[UUID | None] = mapped_column(ForeignKey("directory_sources.id"))
    directory_object_id: Mapped[str | None] = mapped_column(String(255))
    directory_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    locally_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    ldap_dn: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(String(320), index=True)
    given_name: Mapped[str | None] = mapped_column(String(255))
    family_name: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    department: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str | None] = mapped_column(String(255))
    auth_source: Mapped[str] = mapped_column(String(32), nullable=False)
    manager_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    manager_delegate_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    manager_delegate_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manager_delegate_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    knowledge_owner: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    system_notes: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # CHG-497 LOGIN497-001 (V070): set on each successful LDAP, OIDC or emergency sign-in.
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Role(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "roles"
    __table_args__ = (
        Index(
            "uq_roles_undeleted_name",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        CheckConstraint("deleted_at IS NULL OR is_active = false", name="roles_deleted_inactive_check"),
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class RoleUser(TimestampMixin, Base):
    __tablename__ = "role_users"
    role_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True, nullable=False, default="manual")


class RolePermission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "module_name", "function_name"),)
    role_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), nullable=False)
    module_name: Mapped[str] = mapped_column(String(100), nullable=False)
    function_name: Mapped[str] = mapped_column(String(100), nullable=False)
    can_view: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_create: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_edit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_delete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_execute: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ExternalGroup(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "external_groups"
    __table_args__ = (UniqueConstraint("source", "external_group_id"),)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    directory_source_id: Mapped[UUID | None] = mapped_column(ForeignKey("directory_sources.id"))
    external_group_id: Mapped[str] = mapped_column(String(255), nullable=False)
    group_dn: Mapped[str | None] = mapped_column(Text)
    group_name: Mapped[str] = mapped_column(String(255), nullable=False)
    path: Mapped[str | None] = mapped_column(Text)
    identity_origin: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExternalGroupRoleMapping(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "external_group_role_mappings"
    __table_args__ = (
        UniqueConstraint("external_group_id", name="uq_external_group_role_mappings_external_group"),
        UniqueConstraint("role_id", name="uq_external_group_role_mappings_role"),
    )
    external_group_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("external_groups.id", ondelete="CASCADE"), nullable=False)
    role_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExternalGroupUser(Base):
    __tablename__ = "external_group_users"
    external_group_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("external_groups.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdentitySyncRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "identity_sync_runs"
    configuration_revision: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    requested_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="people_and_groups", server_default=text("'people_and_groups'"))
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", server_default=text("'queued'"))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    users_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_disabled: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    groups_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    groups_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    role_memberships_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(100))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    provider_results: Mapped[list["IdentitySyncProviderResult"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="IdentitySyncProviderResult.created_at, IdentitySyncProviderResult.provider_id",
    )


class IdentitySyncProviderResult(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "identity_sync_provider_results"
    __table_args__ = (UniqueConstraint("run_id", "provider_id", name="uq_identity_sync_provider_results_run_provider"),)

    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("identity_sync_runs.id", ondelete="CASCADE"), nullable=False)
    provider_id: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_vendor: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    user_sync_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_requested")
    group_sync_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_requested")
    users_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_removed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    users_ignored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    user_sync_ignored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    error_code: Mapped[str | None] = mapped_column(String(100))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    run: Mapped[IdentitySyncRun] = relationship(back_populates="provider_results")


class Project(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="projects_status_check"),
        CheckConstraint(
            "(status = 'active' AND archived_at IS NULL AND archived_by IS NULL) OR "
            "(status = 'archived' AND archived_at IS NOT NULL AND archived_by IS NOT NULL)",
            name="projects_archive_metadata_check",
        ),
        Index("ix_projects_status_name", "status", "name", "id"),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    llm_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    embedding_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    ocr_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    # CHG-510 TAGM510-002 (V071): project tagging model; NULL means the system default Tagging model.
    tagging_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    work_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    # CHG-486 RERANK486-004 (V069): project rerank switch; effective only while the system switch is on.
    rerank_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))


class ProjectArchiveRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "project_archive_runs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="project_archive_runs_status_check"),
        Index(
            "uq_project_archive_runs_open_project",
            "project_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_project_archive_runs_project_queued", "project_id", "queued_at", "id"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    requested_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unfinished_version_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_version_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_document_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_s3_object_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_search_document_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_graph_version_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)


class ProjectEmbeddingRebuildRun(UUIDPrimaryKeyMixin, Base):
    """CHG-511 REEMB511-003/008: a project's vectors rebuilt with a new Embedding model (V072)."""
    __tablename__ = "project_embedding_rebuild_runs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="project_embedding_rebuild_runs_status_check"),
        CheckConstraint("request_source IN ('project_settings', 'system_management')", name="project_embedding_rebuild_runs_source_check"),
        # REEMB511-010: one unfinished rebuild in the whole system.
        Index("uq_project_embedding_rebuild_runs_open", text("(true)"), unique=True, postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_project_embedding_rebuild_runs_project", "project_id", "queued_at"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    from_model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    to_model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    requested_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    request_source: Mapped[str] = mapped_column(String(32), nullable=False)
    total_versions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_versions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimate: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(100))
    # CHG-610 RBTGT610-001 (V088): the estimate the run was agreed on, its phase and the backfill progress.
    estimate_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("project_embedding_rebuild_estimates.id"))
    phase: Mapped[str | None] = mapped_column(String(16))
    filled_chunks: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_chunks: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class ProjectEmbeddingRebuildEstimate(UUIDPrimaryKeyMixin, Base):
    """CHG-610 RBEST610-001 (V088): a background estimate of one project's rebuild with one model."""
    __tablename__ = "project_embedding_rebuild_estimates"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'ready', 'failed')", name="project_embedding_rebuild_estimates_status_check"),
        Index("uq_project_embedding_rebuild_estimates_open", "project_id", "to_model_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_project_embedding_rebuild_estimates_project", "project_id", "to_model_id", "created_at"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    to_model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    requested_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    total_versions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_versions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target_digest: Mapped[str | None] = mapped_column(String(80))
    result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(100))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectEmbeddingRebuildTarget(Base):
    """CHG-610 RBTGT610-001 (V088): one version of an estimate, and later of the run built from it."""
    __tablename__ = "project_embedding_rebuild_targets"
    __table_args__ = (
        CheckConstraint("kind IN ('published', 'staging')", name="project_embedding_rebuild_targets_kind_check"),
        CheckConstraint("state IN ('pending', 'built', 'skipped')", name="project_embedding_rebuild_targets_state_check"),
        Index("ix_project_embedding_rebuild_targets_version", "version_id"),
    )
    estimate_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("project_embedding_rebuild_estimates.id", ondelete="CASCADE"), primary_key=True)
    version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    old_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    old_profile_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    incompatible_reason: Mapped[str | None] = mapped_column(String(64))
    reusable_build_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_builds.id", ondelete="SET NULL"))
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    build_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_builds.id", ondelete="SET NULL"))
    new_profile_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_profiles.id"))
    new_index: Mapped[str | None] = mapped_column(Text)
    old_index: Mapped[str | None] = mapped_column(Text)
    backfilled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cleaned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_members_project_user"),)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    project_role: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # CHG-514 D514-03/04: null on an editor or viewer row means the matching built-in template.
    role_template_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("project_role_templates.id"), nullable=True)


class ProjectRoleTemplate(Base):
    """CHG-514 PROLE514-001/002: a named set of project operations assigned to non-Owner members."""

    __tablename__ = "project_role_templates"
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    operations: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    builtin_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class ProjectOwner(Base):
    __tablename__ = "project_owners"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SystemParameter(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "system_parameters"
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    default_value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    value_type: Mapped[str] = mapped_column(String(32), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class SystemParameterSectionRevision(Base):
    __tablename__ = "system_parameter_section_revisions"
    __table_args__ = (CheckConstraint("section IN ('general','documents')", name="section_allowed"), CheckConstraint("revision > 0", name="revision_positive"))
    section: Mapped[str] = mapped_column(String(16), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class StagingRetentionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "staging_retention_jobs"
    __table_args__ = (UniqueConstraint("document_version_id"), CheckConstraint("ttl_days BETWEEN 1 AND 3650", name="ttl_days_range"),
                     Index("ix_staging_retention_due", "status", "expires_at"))
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    approval_request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("approval_requests.id"), nullable=False)
    rejected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ttl_days: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled")
    lease_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(100))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdentitySetting(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "identity_settings"
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    session_revision: Mapped[int | None] = mapped_column(Integer)
    base_revision: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(64), nullable=False)
    configuration: Mapped[dict] = mapped_column(JSONB, nullable=False)
    secret_configured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_last_known_good: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class IdentityUnlockGrant(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "identity_unlock_grants"
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    auth_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SessionExpiredFormDraft(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "session_expired_form_drafts"
    __table_args__ = (
        Index("ix_session_expired_form_drafts_user_status", "user_id", "status"),
        Index("ix_session_expired_form_drafts_expires_at", "expires_at"),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    form_key: Mapped[str] = mapped_column(String(120), nullable=False)
    return_path: Mapped[str] = mapped_column(Text, nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    field_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "audit_logs"
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(150), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(255))
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AIModel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "ai_models"
    __table_args__ = (
        Index(
            "uq_ai_models_active_name_type",
            "name",
            "model_type",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    endpoint: Mapped[str | None] = mapped_column(Text)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    api_key_secret_ref: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    config_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_test_status: Mapped[str | None] = mapped_column(String(32))
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_fingerprint: Mapped[str | None] = mapped_column(String(64))
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_test_detail_code: Mapped[str | None] = mapped_column(String(100))
    last_test_actor_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))

    @property
    def api_key_configured(self) -> bool:
        return bool(self.api_key_encrypted or self.api_key_secret_ref)


class AIModelUsageEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "ai_model_usage_events"
    __table_args__ = (
        Index("ix_ai_model_usage_events_created", "created_at"),
        Index("ix_ai_model_usage_events_project_created", "project_id", "created_at"),
        Index("ix_ai_model_usage_events_model_created", "model_id", "created_at"),
        Index("ix_ai_model_usage_events_purpose_created", "usage_purpose", "created_at"),
        Index("ix_ai_model_usage_events_client_created", "integration_client_id", "created_at"),
        CheckConstraint("cost_source IN ('provider_reported', 'estimated', 'unavailable')", name="ai_model_usage_events_cost_source_check"),
        CheckConstraint("provider_reported_cost IS NULL OR provider_reported_cost >= 0", name="ai_model_usage_events_provider_cost_check"),
        CheckConstraint("estimated_cost IS NULL OR estimated_cost >= 0", name="ai_model_usage_events_estimated_cost_check"),
    )

    model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    document_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"))
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    pipeline_run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_runs.id"))
    pipeline_step_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_run_steps.id"))
    chat_record_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chat_records.id"))
    validation_run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("validation_runs.id"))
    validation_run_item_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("validation_run_items.id"))
    public_api_request_log_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("public_api_request_logs.id"))
    integration_client_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("integration_clients.id"))
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    source_channel: Mapped[str] = mapped_column(String(64), nullable=False)
    usage_purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(100))
    attempted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    correlation_id: Mapped[str | None] = mapped_column(String(255))
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    embedding_tokens: Mapped[int | None] = mapped_column(BigInteger)
    ocr_pages: Mapped[int | None] = mapped_column(Integer)
    ocr_images: Mapped[int | None] = mapped_column(Integer)
    vector_count: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    raw_usage: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    provider_reported_cost: Mapped[float | None] = mapped_column(Numeric(20, 8))
    estimated_cost: Mapped[float | None] = mapped_column(Numeric(20, 8))
    cost_currency: Mapped[str | None] = mapped_column(String(3))
    cost_source: Mapped[str] = mapped_column(String(32), nullable=False, default="unavailable")
    cost_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SystemPrompt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "system_prompts"
    __table_args__ = (
        # CHG-510 PRMT510-008 (V071): Tagging prompts and project-scope prompts (Chat and Tagging only).
        CheckConstraint("prompt_scope IN ('global', 'model', 'project')", name="system_prompts_scope_check"),
        CheckConstraint("model_type IN ('Chat', 'Judge', 'Tagging')", name="system_prompts_model_type_check"),
        CheckConstraint(
            "(prompt_scope = 'global' AND model_id IS NULL AND project_id IS NULL) OR "
            "(prompt_scope = 'model' AND model_id IS NOT NULL AND project_id IS NULL) OR "
            "(prompt_scope = 'project' AND project_id IS NOT NULL AND model_id IS NULL AND model_type IN ('Chat', 'Tagging'))",
            name="system_prompts_scope_model_check",
        ),
        UniqueConstraint("model_id", name="uq_system_prompts_model_id"),
        Index("uq_system_prompts_project_type", "project_id", "model_type", unique=True,
              postgresql_where=text("prompt_scope = 'project'")),
    )
    prompt_scope: Mapped[str] = mapped_column(String(16), nullable=False)
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    current_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class SystemPromptVersion(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "system_prompt_versions"
    __table_args__ = (
        UniqueConstraint("prompt_id", "version_number", name="uq_system_prompt_versions_number"),
        CheckConstraint("char_length(content) <= 8000", name="system_prompt_versions_content_length_check"),
    )
    prompt_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("system_prompts.id", ondelete="CASCADE"), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    change_reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    request_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IntegrationClient(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "integration_clients"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'inactive', 'revoked')", name="integration_clients_status_check"),
        UniqueConstraint("api_key_hash", name="uq_integration_clients_api_key_hash"),
        Index("ix_integration_clients_status", "status"),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    api_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    api_key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    api_key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    contact_name: Mapped[str | None] = mapped_column(String(255))
    contact_email: Mapped[str | None] = mapped_column(String(320))
    contact_department: Mapped[str | None] = mapped_column(String(255))
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    revocation_reason: Mapped[str | None] = mapped_column(Text)
    rate_limit_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class IntegrationClientProjectScope(Base):
    __tablename__ = "integration_client_project_scopes"
    client_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("integration_clients.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmbeddingProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "embedding_profiles"
    __table_args__ = (UniqueConstraint("model_id", "model_version", "vector_dimension", "distance_method", "mapping_version"),)
    model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    model_version: Mapped[str] = mapped_column(String(100), nullable=False)
    vector_dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    distance_method: Mapped[str] = mapped_column(String(32), nullable=False)
    # CHG-598 EMBPROF598-001: kept empty; profiles no longer copy a document version's chunk_strategy.
    chunk_strategy: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    mapping_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # CHG-604 LAYOUT604-001 (V083): 1 = original index layout, 3 = scale layout; new profiles start at 3.
    index_layout: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=3, server_default="3")


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_code: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    # CHG-442 REN442-004 (V064): normalized name; unique among live non-reference documents site-wide.
    title_key: Mapped[str] = mapped_column(String(500), nullable=False)
    source_type: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="inactive")
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # CHG-608 REPORTIDX608-001 (V085): written at the first publication and never changed by a republish.
    first_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("document_id", "version_major", "extraction_revision"),)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    version_major: Mapped[int] = mapped_column(Integer, nullable=False)
    extraction_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    version_label: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    original_file_name: Mapped[str | None] = mapped_column(String(255))
    canonical_extension: Mapped[str | None] = mapped_column(String(16))
    mime_type: Mapped[str | None] = mapped_column(String(255))
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    storage_name_salt: Mapped[str | None] = mapped_column(String(128))
    storage_name_hash: Mapped[str | None] = mapped_column(String(64))
    storage_bucket: Mapped[str | None] = mapped_column(String(255))
    storage_key: Mapped[str | None] = mapped_column(Text)
    storage_etag: Mapped[str | None] = mapped_column(String(255))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    original_snapshot_uri: Mapped[str | None] = mapped_column(Text)
    markdown_artifact_uri: Mapped[str | None] = mapped_column(Text)
    extraction_artifact_uri: Mapped[str | None] = mapped_column(Text)
    parser_version: Mapped[str | None] = mapped_column(String(100))
    ocr_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    ocr_config_version: Mapped[int | None] = mapped_column(Integer)
    chunk_strategy: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    chunk_size: Mapped[int | None] = mapped_column(Integer)
    chunk_overlap: Mapped[int | None] = mapped_column(Integer)
    embedding_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    embedding_profile_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_profiles.id"))
    llm_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    inactive_reason: Mapped[str | None] = mapped_column(String(255))
    source_document_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"))
    source_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    source_snapshot_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # CHG-591 FLAG591-001: a cancelled content update; queried directly instead of through chunk_strategy.
    content_update_cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    # CHG-591 ARTIF591-001: the large per-version payloads live in document_version_artifacts (see
    # app/domain/document_version_artifacts.py); read them through full_strategy(), never chunk_strategy alone.
    artifacts: Mapped["DocumentVersionArtifact | None"] = relationship(
        back_populates="version", uselist=False, cascade="all, delete-orphan", passive_deletes=True)


class DocumentVersionArtifact(Base):
    """Large payloads of one document version (CHG-591 ARTIF591-001), split out of document_versions.chunk_strategy."""
    __tablename__ = "document_version_artifacts"
    document_version_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_layout: Mapped[dict | None] = mapped_column(JSONB)
    source_text: Mapped[str | None] = mapped_column(Text)
    source_text_origin: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    version: Mapped[DocumentVersion] = relationship(back_populates="artifacts")


class DocumentContentState(Base):
    __tablename__ = "document_content_states"
    __table_args__ = (CheckConstraint("content_revision > 0",name="positive_revision"),
                      CheckConstraint("current_sha256 ~ '^[0-9a-f]{64}$'",name="canonical_sha256"))
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    current_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    current_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    original_artifact: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DocumentContentUpdate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_content_update_jobs"
    __table_args__ = (
        Index("uq_content_update_active", "document_version_id", unique=True,
              postgresql_where=text("status IN ('queued','running','failed','blocked')")),
        UniqueConstraint("document_version_id", "target_revision"),
        CheckConstraint("base_revision > 0 AND target_revision > base_revision",name="revision_order"),
        CheckConstraint("expected_lock > 0",name="positive_lock"),
        CheckConstraint("base_sha256 ~ '^[0-9a-f]{64}$' AND target_sha256 ~ '^[0-9a-f]{64}$'",name="content_digests"),
        CheckConstraint("status IN ('queued','running','ready','failed','blocked','chunks_required','cancelled')",name="content_update_status"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    source_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    pipeline_run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_runs.id"), nullable=False)
    actor_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(255))
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    target_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    base_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    target_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_lock: Mapped[int] = mapped_column(Integer, nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pending_markdown: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    step_name: Mapped[str] = mapped_column(String(50), nullable=False, default="structure")
    error_code: Mapped[str | None] = mapped_column(String(100))
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmbeddingBuild(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "embedding_builds"
    __table_args__ = (UniqueConstraint("document_version_id", "embedding_profile_id", "build_revision"),)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    embedding_profile_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_profiles.id"), nullable=False)
    build_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    index_name: Mapped[str | None] = mapped_column(String(255))
    checksum: Mapped[str | None] = mapped_column(String(64))
    content_fingerprint: Mapped[str | None] = mapped_column(String(64))
    model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    vector_dimension: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Float32Vector(TypeDecorator):
    """CHG-602 VEC602-001: a vector stored as big-endian float32 bytes, read back as a list of floats."""
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or isinstance(value, (bytes, bytearray, memoryview)):
            return value
        from app.domain.vector_checksum import pack_vector
        return pack_vector(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        from app.domain.vector_checksum import unpack_vector
        try:
            return unpack_vector(value)
        except ValueError:
            return []  # a damaged row fails the loader's dimension check


class EmbeddingBuildVector(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "embedding_build_vectors"
    __table_args__ = (
        UniqueConstraint("embedding_build_id", "chunk_id"),
        UniqueConstraint("embedding_build_id", "chunk_index"),
        Index("ix_embedding_build_vectors_chunk", "chunk_id"),  # CHG-536 DBIDX536-002 (V075); the build index was a duplicate
    )
    embedding_build_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_builds.id", ondelete="CASCADE"), nullable=False)
    chunk_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    vector: Mapped[list] = mapped_column(Float32Vector, nullable=False)  # CHG-602 VEC602-001 (V081)
    vector_checksum: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA256 of the float32 bytes
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ActiveVersionManifest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "active_version_manifests"
    __table_args__ = (UniqueConstraint("document_id"), Index("ix_active_version_manifests_project", "project_id"),  # CHG-602 V081
                      # CHG-607 GRAPHDATA607-001 (V084): layer order of the visible documents of a project.
                      Index("ix_active_version_manifests_graph_order", "project_id", "published_at", "document_id",
                            postgresql_where=text("index_ready AND graph_visible")),
                      # CHG-627 SRVSORT627-001 (V095): newest-first pages of the serving status.
                      Index("ix_active_version_manifests_serving_order", "project_id", text("created_at DESC"), text("id DESC")))
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    embedding_profile_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_profiles.id"), nullable=False)
    embedding_build_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("embedding_builds.id"), nullable=False)
    publication_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    index_ready: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # CHG-607 GRAPHDATA607-001 (V084): graph state of the live version, kept by app.domain.graph_layers.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    graph_visible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    graph_chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    graph_edge_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class GraphDocumentTag(Base):
    """CHG-607 (V084): distinct tags of a visible document's live version."""
    __tablename__ = "graph_document_tags"
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)


class GraphProjectTagUsage(Base):
    """CHG-607 (V084): visible documents of a project that use a tag; the Tag total counts these rows."""
    __tablename__ = "graph_project_tag_usage"
    __table_args__ = (CheckConstraint("document_count > 0", name="document_count"),)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    document_count: Mapped[int] = mapped_column(Integer, nullable=False)


class GraphDocumentRelation(Base):
    """CHG-607 (V084): the document-to-document REFERENCES / SUPERSEDES edges of the formal graph."""
    __tablename__ = "graph_document_relations"
    __table_args__ = (CheckConstraint("relation IN ('references', 'supersedes')", name="relation"),
                      CheckConstraint("reference_count > 0", name="reference_count"),
                      Index("ix_graph_document_relations_project", "project_id"),
                      Index("ix_graph_document_relations_target", "target_document_id"))
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    source_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    target_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    relation: Mapped[str] = mapped_column(String(32), primary_key=True)
    reference_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)


class IdempotencyKey(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("scope", "key"),)
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_summary: Mapped[dict | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboxEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "outbox_events"
    topic: Mapped[str] = mapped_column(String(150), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(100), nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    project_generation: Mapped[int | None] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    task_id: Mapped[str | None] = mapped_column(String(255))


class DataConnection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "data_connections"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    service_type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    connection_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    credential_encrypted: Mapped[str | None] = mapped_column(Text)
    credential_secret_ref: Mapped[str | None] = mapped_column(Text)
    source_identity: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    schedule_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    cron_expression: Mapped[str | None] = mapped_column(String(255))
    timezone: Mapped[str] = mapped_column(String(100), nullable=False, default="Asia/Taipei")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_sync_status: Mapped[str | None] = mapped_column(String(32))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    last_test_status: Mapped[str | None] = mapped_column(String(32))
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_fingerprint: Mapped[str | None] = mapped_column(String(64))
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_test_detail_code: Mapped[str | None] = mapped_column(String(100))
    last_test_actor_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class FileScanRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "file_scan_runs"
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    scanner_type: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    safe_result_code: Mapped[str | None] = mapped_column(String(100))
    safe_error_summary: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    quarantine_bucket: Mapped[str | None] = mapped_column(String(255))
    quarantine_key: Mapped[str | None] = mapped_column(Text)
    accepted_bucket: Mapped[str | None] = mapped_column(String(255))
    accepted_key: Mapped[str | None] = mapped_column(Text)
    content_type: Mapped[str | None] = mapped_column(String(255))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quarantine_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentVersionStation(Base):
    """CHG-442 STAGE442-002 (V064): per-station state of one document version."""
    __tablename__ = "document_version_stations"
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), primary_key=True)
    station: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    confirmed_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ChunkIdMention(Base):
    """CHG-599 MENTION599-001 (V080): chunk `chunk_id` mentions `mentioned_chunk_id` somewhere in its JSON.

    Written only by database triggers on chunks; the application reads it.
    """
    __tablename__ = "chunk_id_mentions"
    mentioned_chunk_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    chunk_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True)


class DocumentTitleSync(Base):
    """CHG-613 TITLEQ613-001 (V092): a document to write to the OpenSearch document-title index.

    Filled by database triggers in the same transaction as the change; `queued_at` is the index document's external
    version and only grows. The background task removes a row once the index holds that version.
    """
    __tablename__ = "document_title_sync"
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvidenceMention(Base):
    """CHG-611 MENTTBL611-001 (V090): a history row (`source_table`, `source_id`) mentions `mentioned` in its JSON.

    `mentioned` is a lower-case UUID, a staging index name core, an index name, or 'shape:<project id>' when the row's
    JSON has an unexpected shape. Source tables: 1 chat_records, 2 validation_runs, 3 validation_run_items,
    4 approval_evidence_manifests, 5 public_api_request_logs. Written only by database triggers; the application reads it.
    """
    __tablename__ = "evidence_mentions"
    mentioned: Mapped[str] = mapped_column(Text, primary_key=True)
    source_table: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    source_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)


class ChunkReference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """CHG-442 REF442-001..005 (V064): a textual reference from a chunk to another document (not DocumentReference)."""
    __tablename__ = "chunk_references"
    __table_args__ = (Index("ix_chunk_references_chunk", "chunk_id"),)  # CHG-602 IDX602-001 (V081); other indexes are partial (V064/V066)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    chunk_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False)
    raw_text: Mapped[str] = mapped_column(String(500), nullable=False)
    start_offset: Mapped[int | None] = mapped_column(Integer)
    end_offset: Mapped[int | None] = mapped_column(Integer)
    normalized_name: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    target_document_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"))
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    # CHG-446 SUPER446-001 (V066): "references" or "supersedes" (this document supersedes the target).
    relation_type: Mapped[str] = mapped_column(String(16), nullable=False, default="references", server_default="references")
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    updated_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DocumentReference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_references"
    __table_args__ = (UniqueConstraint("target_project_id", "source_project_id", "source_document_id"),)
    target_project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    target_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    source_project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    source_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    source_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    source_project_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    source_document_name_snapshot: Mapped[str] = mapped_column(String(500), nullable=False)
    reference_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="linked")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentReferenceEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "document_reference_events"
    reference_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_references.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    source_project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    source_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    old_source_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    new_source_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DataSyncRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "data_sync_runs"
    data_connection_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("data_connections.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_fingerprint: Mapped[str | None] = mapped_column(String(64))
    remote_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_summary: Mapped[str | None] = mapped_column(Text)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PipelineRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "pipeline_runs"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"))
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    run_type: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    progress_percent: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    current_step_name: Mapped[str | None] = mapped_column(String(100))
    current_waiting_role: Mapped[str | None] = mapped_column(String(100))
    current_action_url: Mapped[str | None] = mapped_column(Text)
    estimated_remaining_seconds: Mapped[int | None] = mapped_column(Integer)
    triggered_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileProcessingPolicy(Base):
    __tablename__ = "file_processing_policies"
    __table_args__ = (
        CheckConstraint("id = 1", name="file_policy_singleton"),
        CheckConstraint("revision > 0", name="file_policy_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    deployment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileProcessingPolicyRevision(Base):
    __tablename__ = "file_processing_policy_revisions"
    __table_args__ = (CheckConstraint("revision > 0", name="file_policy_history_revision"),)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileProcessingPool(Base):
    __tablename__ = "file_processing_pools"
    __table_args__ = (CheckConstraint("kind IN ('document','parser')", name="file_pool_kind"),)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)


class FileProcessingExecution(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "file_processing_executions"
    __table_args__ = (
        UniqueConstraint("run_id", "kind", "attempt", name="uq_file_execution_attempt"),
        Index("uq_file_execution_active", "run_id", "kind", unique=True, postgresql_where=text("released_at IS NULL")),
        Index("ix_file_execution_occupancy", "kind", "released_at"),
        CheckConstraint("attempt > 0 AND progress_revision >= 0", name="file_execution_counters"),
        CheckConstraint("completed_units >= 0 AND (total_units IS NULL OR total_units >= completed_units)", name="file_execution_units"),
        CheckConstraint("(kind = 'document' AND parent_id IS NULL) OR (kind = 'parser' AND parent_id IS NOT NULL)", name="file_execution_parent"),
        CheckConstraint("state IN ('reserved','starting','running','stopping','recovery_required','completed','failed','cancelled')", name="file_execution_state"),
        CheckConstraint("(released_at IS NULL AND state IN ('reserved','starting','running','stopping','recovery_required')) OR (released_at IS NOT NULL AND state IN ('completed','failed','cancelled') AND stop_evidence IS NOT NULL)", name="file_execution_release"),
    )
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_runs.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), ForeignKey("file_processing_pools.kind"), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("file_processing_executions.id"))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    deployment_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, ForeignKey("file_processing_policy_revisions.revision"), nullable=False)
    policy_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    workload_id: Mapped[str | None] = mapped_column(String(255))
    workload_uid: Mapped[str | None] = mapped_column(String(255))
    image_digest: Mapped[str | None] = mapped_column(String(255))
    profile: Mapped[str | None] = mapped_column(String(100))
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    progress_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    completed_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_units: Mapped[int | None] = mapped_column(Integer)
    unit: Mapped[str | None] = mapped_column(String(16))
    safe_error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_evidence: Mapped[dict | None] = mapped_column(JSONB)
    output_evidence: Mapped[dict | None] = mapped_column(JSONB)


class FileProcessingTask(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "file_processing_tasks"
    __table_args__ = (
        Index("uq_file_task_active", "execution_id", unique=True, postgresql_where=text("finished_at IS NULL")),
        Index("ix_file_task_state", "state", "updated_at"),
        CheckConstraint("state IN ('prepared','claimed','quiescent','finalized','recovery_required')", name="file_task_state"),
        CheckConstraint("state = 'prepared' OR claim_token IS NOT NULL", name="file_task_claim"),
        CheckConstraint("(state = 'finalized') = (finished_at IS NOT NULL)", name="file_task_final"),
        CheckConstraint("disposition IS NULL OR disposition IN ('completed','failed','cancelled','yield')", name="file_task_disposition"),
        CheckConstraint("state NOT IN ('quiescent','finalized') OR (disposition IS NOT NULL AND completion_receipt IS NOT NULL)", name="file_task_completion"),
    )
    execution_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("file_processing_executions.id"), nullable=False)
    generation: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("file_processing_executions.generation"), nullable=False)
    broker_task_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    disposition: Mapped[str | None] = mapped_column(String(16))
    worker_identity: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completion_receipt: Mapped[dict | None] = mapped_column(JSONB)


class PipelineRunStep(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "pipeline_run_steps"
    __table_args__ = (UniqueConstraint("run_id", "step_name"),)
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False)
    step_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    progress_percent: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    progress_message: Mapped[str | None] = mapped_column(Text)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_artifact_ref: Mapped[str | None] = mapped_column(Text)
    output_artifact_ref: Mapped[str | None] = mapped_column(Text)
    model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    artifact_fingerprint: Mapped[str | None] = mapped_column(String(64))
    artifact_payload: Mapped[dict | None] = mapped_column(JSONB)


class ApprovalRequest(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "approval_requests"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    submitter_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    owner_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    evidence_revision: Mapped[str | None] = mapped_column(String(64))
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="normal", server_default=text("'normal'"))
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    # CHG-467 REVROUTE467-006: manager | delegate | project_owner_fallback (V068).
    review_route: Mapped[str] = mapped_column(String(32), nullable=False, default="manager", server_default=text("'manager'"))
    review_route_reason: Mapped[str | None] = mapped_column(String(64))
    current_task_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("approval_tasks.id", use_alter=True))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ApprovalEvidenceManifest(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "approval_evidence_manifests"
    __table_args__ = (
        UniqueConstraint("approval_request_id"),
        UniqueConstraint("manifest_hash"),
        Index("ix_approval_evidence_version_submitted", "document_version_id", "submitted_at"),
    )
    approval_request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("approval_requests.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    evidence_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)


class ApprovalTask(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "approval_tasks"
    approval_request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("approval_requests.id"), nullable=False)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    submitter_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    assignee_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    original_manager_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    review_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ReviewRecord(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "review_records"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    review_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewer_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    delegated_from_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # CHG-467 REVROUTE467-011: reviewer | project_owner_fallback | administration (V068).
    decision_source: Mapped[str] = mapped_column(String(32), nullable=False, default="reviewer", server_default=text("'reviewer'"))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Chunk(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "chunks"
    __table_args__ = (
        Index(
            "uq_chunks_active_version_index",
            "document_version_id",
            "chunk_index",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        # CHG-598 CUID598-001 (V079): lookups of one content update's pending chunks.
        Index(
            "ix_chunks_pending_content_update",
            "document_version_id",
            "content_update_id",
            postgresql_where=text("status = 'pending_content_update'"),
        ),
        # CHG-602 IDX602-001 (V081)
        Index("ix_chunks_project", "project_id"),
        Index("ix_chunks_document", "document_id"),
        Index("ix_chunks_document_version", "document_version_id"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    # CHG-598 CUID598-001: the content update that produced a pending chunk (no longer in chunk_strategy).
    content_update_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    markdown_content: Mapped[str | None] = mapped_column(Text)
    # CHG-602 COPY602-003 (V081): when the display markdown is the raw markdown without its trailing newlines (most
    # prose chunks), only the flag is stored. Read and write `display_markdown`; flushes normalize (see
    # document_version_artifacts._normalize_display_markdown).
    display_markdown_stored: Mapped[str | None] = mapped_column("display_markdown", Text)
    display_markdown_same: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    retrieval_text: Mapped[str | None] = mapped_column(Text)
    embedding_content_hash: Mapped[str | None] = mapped_column(String(64))
    content_type: Mapped[str] = mapped_column(String(32), nullable=False, default="text")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    section_path: Mapped[str | None] = mapped_column(Text)
    # V046 permits SQL NULL or an array; JSON null is not an absent heading path.
    heading_path: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    heading_level: Mapped[int | None] = mapped_column(Integer)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    sequence: Mapped[int | None] = mapped_column(Integer)
    stable_chunk_key: Mapped[str | None] = mapped_column(String(64))
    start_offset: Mapped[int | None] = mapped_column(Integer)
    end_offset: Mapped[int | None] = mapped_column(Integer)
    source_mapping: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    chunk_strategy: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    embedding_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    embedding_vector_ref: Mapped[str | None] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    confidence_score: Mapped[float | None] = mapped_column(Numeric(6, 5))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    is_manual_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    edited_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    lineage_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text("gen_random_uuid()"))
    parent_chunk_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id"))
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    change_type: Mapped[str] = mapped_column(String(32), nullable=False, default="generated", server_default=text("'generated'"))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id"))

    @hybrid_property
    def display_markdown(self) -> str | None:
        if self.display_markdown_same:
            return self.markdown_content.rstrip("\n") if self.markdown_content is not None else None
        return self.display_markdown_stored

    @display_markdown.inplace.setter
    def _display_markdown_setter(self, value: str | None) -> None:
        self.display_markdown_stored = value
        self.display_markdown_same = False

    @display_markdown.inplace.expression
    @classmethod
    def _display_markdown_expression(cls):
        return case((cls.display_markdown_same.is_(True), func.rtrim(cls.markdown_content, "\n")), else_=cls.display_markdown_stored)


class Tag(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("project_id", "name"),)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ChunkTag(Base):
    __tablename__ = "chunk_tags"
    chunk_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="llm")
    confidence_score: Mapped[float | None] = mapped_column(Numeric(6, 5))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DocumentVersionTag(Base):
    __tablename__ = "document_version_tags"
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    confidence_score: Mapped[float | None] = mapped_column(Numeric(6, 5))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ChatRecord(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "chat_records"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    scope_mode: Mapped[str | None] = mapped_column(String(32))
    conversation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    conversation_title: Mapped[str | None] = mapped_column(String(500))
    selected_document_version_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text)
    reference_docs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # CHG-591 REFCOUNT591-001: len(reference_docs), written with the record so reports need not scan the JSON.
    reference_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    evaluation: Mapped[str] = mapped_column(String(32), nullable=False, default="not_evaluated")
    revision_suggestion: Mapped[str | None] = mapped_column(Text)
    llm_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    embedding_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    system_prompt_source: Mapped[str | None] = mapped_column(String(32))
    system_prompt_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("system_prompt_versions.id"))
    system_prompt_content_hash: Mapped[str | None] = mapped_column(String(64))
    system_prompt_layers: Mapped[list | None] = mapped_column(JSONB)
    token_usage: Mapped[dict | None] = mapped_column(JSONB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    retrieval_trace: Mapped[dict | None] = mapped_column(JSONB)  # CHG-486 RTRACE486-001 (V069)
    created_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    # CHG-435 MTURN435-010 (V062): multi-turn context.
    previous_response_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chat_records.id", ondelete="SET NULL"))
    conversation_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="single", server_default="single")
    history_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    history_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    rewritten_query: Mapped[str | None] = mapped_column(Text)
    rewrite_status: Mapped[str] = mapped_column(String(16), nullable=False, default="not_needed", server_default="not_needed")


class PublicApiRequestLog(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "public_api_request_logs"
    __table_args__ = (
        Index("ix_public_api_request_logs_client_created", "integration_client_id", "created_at"),
        Index("ix_public_api_request_logs_project_created", "project_id", "created_at"),
    )

    integration_client_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("integration_clients.id"), nullable=False)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(255))
    endpoint: Mapped[str] = mapped_column(String(120), nullable=False)
    response_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    end_user_employee_id: Mapped[str] = mapped_column(String(100), nullable=False)
    end_user_employee_name: Mapped[str | None] = mapped_column(String(255))
    end_user_department: Mapped[str | None] = mapped_column(String(255))
    question: Mapped[str | None] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    selected_document_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    selected_document_version_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    retrieval_strategy: Mapped[str | None] = mapped_column(String(32))
    retrieval_status: Mapped[str | None] = mapped_column(String(32))
    llm_model_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"))
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    system_prompt_source: Mapped[str | None] = mapped_column(String(32))
    system_prompt_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("system_prompt_versions.id"))
    system_prompt_content_hash: Mapped[str | None] = mapped_column(String(64))
    system_prompt_layers: Mapped[list | None] = mapped_column(JSONB)
    token_usage: Mapped[dict | None] = mapped_column(JSONB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    lifecycle_status: Mapped[str] = mapped_column(String(32), nullable=False, default="processing")
    request_hash: Mapped[str | None] = mapped_column(String(64))
    idempotency_key_hash: Mapped[str | None] = mapped_column(String(64))
    end_user_identity_hash: Mapped[str | None] = mapped_column(String(64))
    question_encrypted: Mapped[str | None] = mapped_column(Text)
    answer_encrypted: Mapped[str | None] = mapped_column(Text)
    citations_encrypted: Mapped[str | None] = mapped_column(Text)
    end_user_metadata_encrypted: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retention_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    legal_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    # CHG-435 MTURN435-010 (V062): multi-turn context; the rewritten question is encrypted like the question.
    previous_response_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("public_api_request_logs.id", ondelete="SET NULL"))
    history_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    history_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    rewritten_query_encrypted: Mapped[str | None] = mapped_column(Text)
    rewrite_status: Mapped[str] = mapped_column(String(16), nullable=False, default="not_needed", server_default="not_needed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ChatFeedbackEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "chat_feedback_events"
    __table_args__ = (
        CheckConstraint("source IN ('ui', 'api')", name="chat_feedback_events_source_check"),
        Index("ix_chat_feedback_events_chat_record_created", "chat_record_id", "created_at"),
        Index("ix_chat_feedback_events_public_response_created", "public_response_id", "created_at"),
    )

    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    chat_record_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chat_records.id", ondelete="CASCADE"))
    public_response_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("public_api_request_logs.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    feedback_value: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    integration_client_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("integration_clients.id"))
    end_user_employee_id: Mapped[str | None] = mapped_column(String(100))
    end_user_employee_name: Mapped[str | None] = mapped_column(String(255))
    end_user_department: Mapped[str | None] = mapped_column(String(255))
    end_user_identity_hash: Mapped[str | None] = mapped_column(String(64))
    end_user_metadata_encrypted: Mapped[str | None] = mapped_column(Text)
    idempotency_key_hash: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ValidationQuestion(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "validation_questions"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text)
    expected_keywords: Mapped[list | None] = mapped_column(JSONB)
    category: Mapped[str | None] = mapped_column(String(100))
    priority: Mapped[str | None] = mapped_column(String(32))
    created_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ValidationRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "validation_runs"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    uploaded_file_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    run_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    approval_task_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("approval_tasks.id"))
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    embedding_model: Mapped[str | None] = mapped_column(String(255))
    llm_model: Mapped[str | None] = mapped_column(String(255))
    selected_document_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    execution_manifest: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "manifest_version": "legacy-unavailable",
            "state": "legacy_manifest_unavailable",
        },
        server_default=text(
            """'{"manifest_version":"legacy-unavailable","state":"legacy_manifest_unavailable"}'::jsonb"""
        ),
    )
    execution_manifest_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="54a0c752dcb50c178767c0a43649fd8d682ff573137bdf5bc30679d115107473",
        server_default=text(
            "'54a0c752dcb50c178767c0a43649fd8d682ff573137bdf5bc30679d115107473'"
        ),
    )
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default=text("3"))
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ValidationRunItem(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "validation_run_items"
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("validation_runs.id", ondelete="CASCADE"), nullable=False)
    parent_item_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("validation_run_items.id"))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    input_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, default=uuid4)
    input_ordinal: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=lambda: uuid4().int % 2_000_000_000,
    )
    input_content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="0" * 64)
    # CHG-436 MTVAL436-009 (V063): multi-turn scenario membership; both NULL for single-turn rows.
    conversation_key: Mapped[str | None] = mapped_column(String(100))
    turn_index: Mapped[int | None] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text)
    expected_keywords: Mapped[list | None] = mapped_column(JSONB)
    selected_document_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    category: Mapped[str | None] = mapped_column(String(100))
    priority: Mapped[str | None] = mapped_column(String(32))
    answer: Mapped[str | None] = mapped_column(Text)
    reference_docs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    chat_record_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("chat_records.id"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[float | None] = mapped_column(Numeric(8, 5))
    evaluation_reason: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(100))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    retrieval_trace: Mapped[dict | None] = mapped_column(JSONB)  # CHG-486 RTRACE486-001 (V069)
    token_usage: Mapped[dict | None] = mapped_column(JSONB)
    system_prompt_source: Mapped[str | None] = mapped_column(String(32))
    system_prompt_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("system_prompt_versions.id"))
    system_prompt_content_hash: Mapped[str | None] = mapped_column(String(64))
    system_prompt_layers: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Notification(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("source_event_id", "recipient_user_id"),
        Index("ix_notifications_business_recipient_open", "business_key", "recipient_user_id", "resolved_at"),
    )
    source_event_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("notification_events.id"))
    recipient_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    notification_type: Mapped[str] = mapped_column(String(100), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    action_type: Mapped[str | None] = mapped_column(String(32))
    action_payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    business_key: Mapped[str | None] = mapped_column(String(255))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_reason: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NotificationEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "notification_events"
    __table_args__ = (
        UniqueConstraint("dedupe_key"),
        Index("ix_notification_events_status_created", "status", "created_at", "id"),
    )
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"))
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    business_key: Mapped[str] = mapped_column(String(255), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient_user_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    terminal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GraphSyncJob(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "graph_sync_jobs"
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"), nullable=False)
    project_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default=text("1"))
    parent_job_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("graph_sync_jobs.id"))
    requested_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))
    request_id: Mapped[str | None] = mapped_column(String(255))
    trigger_type: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    node_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    edge_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

# Register protocol identity tables on the same application metadata.
from app.db.auth_models import (  # noqa: E402,F401
    AuthAttemptWindow, AuthCandidateEvidence, AuthConnectionSecret, AuthEmergencyAccess,
    AuthLoginFlow, AuthSession, AuthenticationIdentity, DirectorySource,
)


class OCRDocumentReceipt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable native-call identity and observed accounting, independent of artifacts."""
    __tablename__ = "ocr_document_receipts"
    __table_args__ = (
        UniqueConstraint("original_step_id", "attempt_id", name="uq_ocr_document_step_attempt"),
        UniqueConstraint("original_step_id", "retry_count", name="uq_ocr_document_step_retry"),
        UniqueConstraint("usage_event_id", name="uq_ocr_document_usage_event"),
        Index("uq_ocr_document_active_version", "original_document_version_id", unique=True,
              postgresql_where=text("status IN ('intent', 'unknown')")),
        Index("ix_ocr_document_version_created", "original_document_version_id", "created_at"),
        CheckConstraint("status IN ('intent','confirmed_completed','confirmed_rejected','confirmed_incomplete','unknown')", name="ocr_document_status"),
        CheckConstraint("promotion_state IN ('pending','promoted','discarded')", name="ocr_document_promotion"),
        CheckConstraint("(document_id IS NULL OR document_id = original_document_id) AND (document_version_id IS NULL OR document_version_id = original_document_version_id) AND (run_id IS NULL OR run_id = original_run_id) AND (step_id IS NULL OR step_id = original_step_id)", name="ocr_document_live_identity"),
        CheckConstraint("(num_nonnulls(document_id, document_version_id, run_id, step_id) = 4 AND content_removed_at IS NULL AND content_cleanup_run_id IS NULL) OR (num_nonnulls(document_id, document_version_id, run_id, step_id) = 0 AND content_removed_at IS NOT NULL AND content_cleanup_run_id IS NOT NULL AND status NOT IN ('intent','unknown'))", name="ocr_document_content_removal"),
        CheckConstraint("retry_count >= 0 AND counted_input_tokens > 0 AND request_output_limit > 0", name="ocr_document_limits"),
        CheckConstraint("output_bytes IS NULL OR output_bytes >= 0", name="ocr_document_output_bytes"),
        CheckConstraint("promotion_state <> 'promoted' OR status = 'confirmed_completed'", name="ocr_document_promoted_complete"),
    )
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("documents.id"))
    original_document_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("document_versions.id"))
    original_document_version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_runs.id"))
    original_run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    step_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("pipeline_run_steps.id"))
    original_step_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    model_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_models.id"), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    binding_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    dispatch_binding: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    policy_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    counted_input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    request_output_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    promotion_state: Mapped[str] = mapped_column(String(16), nullable=False)
    attempted: Mapped[bool | None] = mapped_column(Boolean)
    usage: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    usage_event_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("ai_model_usage_events.id"))
    provider_response_id: Mapped[str | None] = mapped_column(String(255))
    response_artifact_uri: Mapped[str] = mapped_column(Text, nullable=False)
    response_sha256: Mapped[str | None] = mapped_column(String(64))
    output_artifact_uri: Mapped[str] = mapped_column(Text, nullable=False)
    output_sha256: Mapped[str | None] = mapped_column(String(64))
    output_bytes: Mapped[int | None] = mapped_column(BigInteger)
    observation_sha256: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(100))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_cleanup_run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("project_archive_runs.id"))


# CHG-591: register the flush hooks that move large version payloads to document_version_artifacts (ARTIF591-001)
# and store each chat record's citation count (REFCOUNT591-001).
from app.domain import document_version_artifacts as _document_version_artifacts  # noqa: E402,F401
