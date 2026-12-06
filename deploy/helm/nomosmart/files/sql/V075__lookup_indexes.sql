-- CHG-536 DBIDX536-001..007: lookup indexes for foreign keys and frequent filters (code review 2026-12-04 D1-D7).
-- Every statement runs CONCURRENTLY, so Flyway applies this migration outside a transaction and writes are not
-- blocked while the indexes build. Each index is dropped first if present: a rerun after an interrupted build
-- replaces an invalid index instead of keeping it.

-- D1: deleting or superseding a chunk checks these self references.
DROP INDEX CONCURRENTLY IF EXISTS ix_chunks_parent_chunk;
CREATE INDEX CONCURRENTLY ix_chunks_parent_chunk ON chunks (parent_chunk_id) WHERE parent_chunk_id IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS ix_chunks_superseded_by;
CREATE INDEX CONCURRENTLY ix_chunks_superseded_by ON chunks (superseded_by_id) WHERE superseded_by_id IS NOT NULL;

-- D2: deleting a chunk cascades to its vectors.
DROP INDEX CONCURRENTLY IF EXISTS ix_embedding_build_vectors_chunk;
CREATE INDEX CONCURRENTLY ix_embedding_build_vectors_chunk ON embedding_build_vectors (chunk_id);

-- D3: same columns as the unique constraint uq_embedding_build_vectors_build_index.
DROP INDEX CONCURRENTLY IF EXISTS ix_embedding_build_vectors_build;

-- D4: review list visibility.
DROP INDEX CONCURRENTLY IF EXISTS ix_approval_tasks_request;
CREATE INDEX CONCURRENTLY ix_approval_tasks_request ON approval_tasks (approval_request_id);
DROP INDEX CONCURRENTLY IF EXISTS ix_review_records_version_reviewer;
CREATE INDEX CONCURRENTLY ix_review_records_version_reviewer ON review_records (document_version_id, reviewer_id);

-- D5: newest sync runs of a data connection.
DROP INDEX CONCURRENTLY IF EXISTS ix_data_sync_runs_connection_created;
CREATE INDEX CONCURRENTLY ix_data_sync_runs_connection_created ON data_sync_runs (data_connection_id, created_at DESC);

-- D6: usage summary per pipeline step.
DROP INDEX CONCURRENTLY IF EXISTS ix_ai_model_usage_events_pipeline_step;
CREATE INDEX CONCURRENTLY ix_ai_model_usage_events_pipeline_step ON ai_model_usage_events (pipeline_step_id) WHERE pipeline_step_id IS NOT NULL;

-- D7: lookups and cascades by tag.
DROP INDEX CONCURRENTLY IF EXISTS ix_chunk_tags_tag;
CREATE INDEX CONCURRENTLY ix_chunk_tags_tag ON chunk_tags (tag_id);
DROP INDEX CONCURRENTLY IF EXISTS ix_document_version_tags_tag;
CREATE INDEX CONCURRENTLY ix_document_version_tags_tag ON document_version_tags (tag_id);
