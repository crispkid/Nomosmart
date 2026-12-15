-- CHG-598 (B-211): two more JSON values stop being stored or queried inside chunk_strategy.
--
-- CUID598-001: the content update that produced a pending chunk becomes a column. The two lookups for an update's
-- pending chunks used to decompress the JSON of every chunk in the version to compare it. The partial index holds
-- only pending chunks, which is all the lookups ask for. Only pending chunks are backfilled (Q3 A); the old value
-- in other chunks' JSON is left alone and no longer read. A nullable column is added without rewriting the table.
ALTER TABLE chunks ADD COLUMN content_update_id uuid;
UPDATE chunks
   SET content_update_id = (chunk_strategy ->> 'content_update_id')::uuid
 WHERE status = 'pending_content_update'
   AND chunk_strategy ->> 'content_update_id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
CREATE INDEX ix_chunks_pending_content_update
    ON chunks (document_version_id, content_update_id)
 WHERE status = 'pending_content_update';

-- EMBPROF598-001: an embedding profile no longer keeps a copy of the first document version's chunk_strategy.
-- Nothing reads it; the column stays with an empty object (Q2 A).
UPDATE embedding_profiles
   SET chunk_strategy = '{}'::jsonb
 WHERE chunk_strategy <> '{}'::jsonb;
