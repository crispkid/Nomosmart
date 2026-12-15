-- CHG-603 (B-210): drop the JSON copies of payloads that V078 moved to document_version_artifacts.
--
-- STRIP603-001: a version missing its artifact row gets one first, by the V078 rule, so no payload is lost; an existing
-- row is kept as it is (since V078 the application writes only to the table, so the row is the newer value).
INSERT INTO document_version_artifacts (document_version_id, project_id, document_layout, source_text, source_text_origin, updated_at)
SELECT id,
       project_id,
       NULLIF(chunk_strategy -> 'document_layout', 'null'::jsonb),
       chunk_strategy ->> 'source_text',
       left(chunk_strategy ->> 'source_text_origin', 64),
       now()
  FROM document_versions
 WHERE chunk_strategy ?| ARRAY['document_layout', 'source_text', 'source_text_origin']
ON CONFLICT (document_version_id) DO NOTHING;

-- STRIP603-001 and GRAPH603-001: one pass over the versions that still hold a copy. Rows without one are not rewritten.
-- The graph preview keeps its summary (status, source, digest, revisions and counts); the node and edge lists had no reader.
UPDATE document_versions
   SET chunk_strategy = CASE
           WHEN jsonb_typeof(chunk_strategy -> 'graph_preview') = 'object'
           THEN jsonb_set(chunk_strategy - 'document_layout' - 'source_text' - 'source_text_origin',
                          '{graph_preview}', (chunk_strategy -> 'graph_preview') - 'nodes' - 'edges')
           ELSE chunk_strategy - 'document_layout' - 'source_text' - 'source_text_origin'
       END
 WHERE chunk_strategy ?| ARRAY['document_layout', 'source_text', 'source_text_origin']
    OR (chunk_strategy -> 'graph_preview') ?| ARRAY['nodes', 'edges'];

-- GRAPH603-001: the same lists in the build_graph_preview step artifacts of earlier runs.
UPDATE pipeline_run_steps
   SET artifact_payload = artifact_payload - 'nodes' - 'edges'
 WHERE step_name = 'build_graph_preview' AND artifact_payload ?| ARRAY['nodes', 'edges'];
