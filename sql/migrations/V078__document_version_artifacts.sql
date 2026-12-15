-- CHG-591 (B-206): document_versions.chunk_strategy stops being a general store.
--
-- FLAG591-001: the cancelled-content-update flag becomes a column, so the latest-version queries no longer
-- decompress every version's JSON to test it. A constant default adds the column without rewriting the table.
ALTER TABLE document_versions ADD COLUMN content_update_cancelled boolean NOT NULL DEFAULT false;
UPDATE document_versions
   SET content_update_cancelled = true
 WHERE chunk_strategy ->> 'content_update_cancelled' = 'true';

-- ARTIF591-001: the large payloads (layout and full source text) move to their own table, one row per version.
-- Only a copy is made here (INSERT); document_versions is not rewritten. The JSON copies stay until a later
-- release removes them (Q591-1 A); the application reads this table first and writes only to it.
CREATE TABLE document_version_artifacts (
    document_version_id uuid PRIMARY KEY REFERENCES document_versions(id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects(id),
    document_layout jsonb,
    source_text text,
    source_text_origin varchar(64),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_document_version_artifacts_project_id ON document_version_artifacts (project_id);
INSERT INTO document_version_artifacts (document_version_id, project_id, document_layout, source_text, source_text_origin, updated_at)
SELECT id,
       project_id,
       NULLIF(chunk_strategy -> 'document_layout', 'null'::jsonb),
       chunk_strategy ->> 'source_text',
       left(chunk_strategy ->> 'source_text_origin', 64),
       now()
  FROM document_versions
 WHERE chunk_strategy ?| ARRAY['document_layout', 'source_text', 'source_text_origin'];

-- REFCOUNT591-001: the number of citations is stored with each chat record, so reports stop scanning reference_docs.
-- Only rows with citations are touched; their JSON is not changed.
ALTER TABLE chat_records ADD COLUMN reference_count integer NOT NULL DEFAULT 0;
UPDATE chat_records
   SET reference_count = CASE WHEN jsonb_typeof(reference_docs) = 'array' THEN jsonb_array_length(reference_docs) ELSE 0 END
 WHERE reference_docs IS NOT NULL AND reference_docs <> '[]'::jsonb;

-- DROP591-001 (Q591-3 A): two tables nothing uses any more. Sign-out revocation lives in auth_sessions and
-- re-authentication in auth_login_flows; both tables held only expired sign-in data. The database copy taken before
-- the upgrade keeps their rows.
DROP TABLE revoked_auth_tokens;
DROP TABLE identity_reauth_flows;
