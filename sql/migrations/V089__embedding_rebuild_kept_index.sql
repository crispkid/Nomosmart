-- CHG-610 RBKEEP610-001 (D610-15): kept and discarded rebuild vectors of a project are found by status.
-- Built without blocking writes; rerunning repairs an invalid index left by an interrupted build.
DROP INDEX CONCURRENTLY IF EXISTS ix_embedding_builds_rebuild_kept;
CREATE INDEX CONCURRENTLY ix_embedding_builds_rebuild_kept
    ON embedding_builds (project_id, status) WHERE status IN ('rebuild_pending', 'rebuild_discarded');
