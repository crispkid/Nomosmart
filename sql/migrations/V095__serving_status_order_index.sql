-- CHG-627 SRVSORT627-001: newest-first pages of a project's live documents, built without blocking writes; rerunning
-- repairs an invalid index left by an interrupted build. No data is changed.
DROP INDEX CONCURRENTLY IF EXISTS ix_active_version_manifests_serving_order;
CREATE INDEX CONCURRENTLY ix_active_version_manifests_serving_order
    ON active_version_manifests (project_id, created_at DESC, id DESC);
