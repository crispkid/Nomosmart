-- CHG-602 (B-223, B-225, B-226): data shape before large imports.
--
-- IDX602-001: lookup indexes for chunks by project, document and version (deletes and project-wide reads scanned
-- the table), chunk_references by chunk (the ON DELETE CASCADE from chunks) and active manifests by project.
CREATE INDEX ix_chunks_project ON chunks (project_id);
CREATE INDEX ix_chunks_document ON chunks (document_id);
CREATE INDEX ix_chunks_document_version ON chunks (document_version_id);
CREATE INDEX ix_chunk_references_chunk ON chunk_references (chunk_id);
CREATE INDEX ix_active_version_manifests_project ON active_version_manifests (project_id);

-- VEC602-001: embedding vectors become big-endian float32 bytes (4 bytes per dimension instead of about 12 as JSONB
-- numerics). OpenSearch knn_vector fields store float32, so search sees the same values. The row checksum becomes the
-- SHA256 of the bytes; build checksums that were the SHA256 of the joined row checksums and the checksum suffix of
-- chunks.embedding_vector_ref are recomputed. token_count had no reader.
ALTER TABLE embedding_build_vectors ADD COLUMN vector_f32 bytea, ADD COLUMN old_checksum varchar(64);

UPDATE embedding_build_vectors v
SET old_checksum = v.vector_checksum,
    vector_f32 = (
        SELECT string_agg(float4send(CASE WHEN e.value::float4 = 0 THEN 0::float4 ELSE e.value::float4 END), ''::bytea ORDER BY e.ord)
        FROM jsonb_array_elements_text(v.vector) WITH ORDINALITY AS e(value, ord)
    );

CREATE TEMPORARY TABLE v081_old_build_checksums ON COMMIT DROP AS
SELECT embedding_build_id, encode(sha256(convert_to(string_agg(old_checksum, '' ORDER BY chunk_index), 'UTF8')), 'hex') AS old_corpus
FROM embedding_build_vectors
GROUP BY embedding_build_id;

UPDATE embedding_build_vectors SET vector_checksum = encode(sha256(vector_f32), 'hex');

UPDATE embedding_builds b
SET checksum = n.new_corpus
FROM v081_old_build_checksums o
JOIN (
    SELECT embedding_build_id, encode(sha256(convert_to(string_agg(vector_checksum, '' ORDER BY chunk_index), 'UTF8')), 'hex') AS new_corpus
    FROM embedding_build_vectors
    GROUP BY embedding_build_id
) n ON n.embedding_build_id = o.embedding_build_id
WHERE b.id = o.embedding_build_id AND b.checksum = o.old_corpus;

UPDATE chunks c
SET embedding_vector_ref = split_part(c.embedding_vector_ref, '#', 1) || '#' || v.vector_checksum
FROM embedding_build_vectors v
WHERE v.chunk_id = c.id
  AND c.embedding_vector_ref IS NOT NULL
  AND split_part(c.embedding_vector_ref, '#', 2) = v.old_checksum;

ALTER TABLE embedding_build_vectors DROP COLUMN vector, DROP COLUMN old_checksum, DROP COLUMN token_count;
ALTER TABLE embedding_build_vectors RENAME COLUMN vector_f32 TO vector;
ALTER TABLE embedding_build_vectors ALTER COLUMN vector SET NOT NULL;

-- COPY602-001: step outputs nobody read (the layout lives in document_version_artifacts).
UPDATE pipeline_run_steps
SET artifact_payload = artifact_payload - 'paragraphs' - 'document_layout' - 'document_structure'
WHERE step_name = 'split_paragraphs' AND artifact_payload ?| ARRAY['paragraphs', 'document_layout', 'document_structure'];

UPDATE pipeline_run_steps
SET artifact_payload = artifact_payload - 'chunk_ids'
WHERE step_name = 'chunk_knowledge' AND artifact_payload ? 'chunk_ids';

-- COPY602-002: the structure summary in the version strategy was only copied by reference copies.
UPDATE document_versions
SET chunk_strategy = chunk_strategy - 'document_structure'
WHERE chunk_strategy ? 'document_structure';

-- COPY602-003: keep only a flag when the display markdown is the raw markdown without trailing newlines.
ALTER TABLE chunks ADD COLUMN display_markdown_same boolean NOT NULL DEFAULT false;

UPDATE chunks
SET display_markdown_same = true, display_markdown = NULL
WHERE display_markdown IS NOT NULL
  AND markdown_content IS NOT NULL
  AND display_markdown = rtrim(markdown_content, E'\n');

-- CHG-602 SCOPE602-003 (D602-09): the published index will hold only live versions. Queue one reconcile per
-- document of an active project; the worker deletes the other versions (old versions, inactive documents,
-- failed-publish leftovers). Archived projects keep their documents (D602-06).
INSERT INTO outbox_events (id, topic, aggregate_type, aggregate_id, payload, status, attempts, available_at, created_at,
                           project_id, project_generation)
SELECT gen_random_uuid(), 'published_index.reconcile_document', 'document', d.id,
       jsonb_build_object('document_id', d.id::text, 'project_id', p.id::text, 'project_generation', p.work_generation),
       'pending', 0, now(), now(), p.id, p.work_generation
FROM documents d
JOIN projects p ON p.id = d.project_id
WHERE p.status = 'active';
