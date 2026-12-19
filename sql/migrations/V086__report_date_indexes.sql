-- CHG-608 (B-235) REPORTIDX608-001: indexes for system-wide report ranges and current-state counts.
--
-- A system-scope report filters these tables by creation time without a project, so the existing
-- (project_id, created_at) indexes cannot serve it. Every statement runs CONCURRENTLY, so Flyway applies this
-- migration outside a transaction and writes are not blocked while the indexes build. Each index is dropped first
-- if present: a rerun after an interrupted build replaces an invalid index instead of keeping it.

-- Report ranges by creation time.
DROP INDEX CONCURRENTLY IF EXISTS ix_chat_records_created;
CREATE INDEX CONCURRENTLY ix_chat_records_created ON chat_records (created_at);
DROP INDEX CONCURRENTLY IF EXISTS ix_validation_runs_created;
CREATE INDEX CONCURRENTLY ix_validation_runs_created ON validation_runs (created_at);
DROP INDEX CONCURRENTLY IF EXISTS ix_pipeline_runs_created;
CREATE INDEX CONCURRENTLY ix_pipeline_runs_created ON pipeline_runs (created_at);
DROP INDEX CONCURRENTLY IF EXISTS ix_documents_created_live;
CREATE INDEX CONCURRENTLY ix_documents_created_live ON documents (created_at) WHERE is_deleted = false;
DROP INDEX CONCURRENTLY IF EXISTS ix_chat_feedback_events_created;
CREATE INDEX CONCURRENTLY ix_chat_feedback_events_created ON chat_feedback_events (created_at);
DROP INDEX CONCURRENTLY IF EXISTS ix_document_references_created;
CREATE INDEX CONCURRENTLY ix_document_references_created ON document_references (created_at);
DROP INDEX CONCURRENTLY IF EXISTS ix_notifications_open_created;
CREATE INDEX CONCURRENTLY ix_notifications_open_created ON notifications (created_at) WHERE resolved_at IS NULL;

-- Newly published documents (V085 column).
DROP INDEX CONCURRENTLY IF EXISTS ix_documents_first_published_live;
CREATE INDEX CONCURRENTLY ix_documents_first_published_live ON documents (first_published_at)
    WHERE first_published_at IS NOT NULL AND is_deleted = false;

-- Current-state counts: unfinished pipeline runs and versions waiting at the extraction stations.
DROP INDEX CONCURRENTLY IF EXISTS ix_pipeline_runs_unfinished;
CREATE INDEX CONCURRENTLY ix_pipeline_runs_unfinished ON pipeline_runs (project_id, document_version_id)
    WHERE status IN ('queued', 'running', 'waiting_action');
DROP INDEX CONCURRENTLY IF EXISTS ix_document_versions_waiting;
CREATE INDEX CONCURRENTLY ix_document_versions_waiting ON document_versions (project_id, status)
    WHERE status IN ('awaiting_confirmation', 'submission_ready');
