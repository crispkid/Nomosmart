-- CHG-607 (B-228): layered project graph, exact graph totals and incremental reference sync.
--
-- GRAPHDATA607-001: the project graph reads one layer at a time and its totals come from maintained counts, so no
-- request has to read every chunk and tag of a project.
--
-- active_version_manifests carries the graph state of the document's live version:
--   published_at        the live version's publish time (layer order: publish time, then document id)
--   graph_visible       the document is shown in the graph: active, not deleted, live version active, index ready
--   graph_chunk_count   active chunks of the live version (Chunk nodes)
--   graph_edge_count    edges of the live version's graph: project->document, document->version, version->chunk,
--                       chunk->tag and version->tag
ALTER TABLE active_version_manifests
    ADD COLUMN published_at timestamptz,
    ADD COLUMN graph_visible boolean NOT NULL DEFAULT false,
    ADD COLUMN graph_chunk_count integer NOT NULL DEFAULT 0,
    ADD COLUMN graph_edge_count integer NOT NULL DEFAULT 0;

-- Distinct tags of each visible document's live version, and how many visible documents use each tag of a project
-- (the Tag total counts rows above zero).
CREATE TABLE graph_document_tags (
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tag_id uuid NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    PRIMARY KEY (document_id, tag_id)
);

CREATE TABLE graph_project_tag_usage (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    tag_id uuid NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    document_count integer NOT NULL CONSTRAINT ck_graph_project_tag_usage_document_count CHECK (document_count > 0),
    PRIMARY KEY (project_id, tag_id)
);

-- The document-to-document REFERENCES / SUPERSEDES edges of the formal graph, kept in PostgreSQL as well, so a layer
-- reads only the edges between its documents and the total counts rows.
CREATE TABLE graph_document_relations (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    relation varchar(32) NOT NULL CONSTRAINT ck_graph_document_relations_relation CHECK (relation IN ('references', 'supersedes')),
    reference_count integer NOT NULL CONSTRAINT ck_graph_document_relations_reference_count CHECK (reference_count > 0),
    source_version_id uuid NOT NULL,
    PRIMARY KEY (source_document_id, target_document_id, relation)
);
CREATE INDEX ix_graph_document_relations_project ON graph_document_relations (project_id);
CREATE INDEX ix_graph_document_relations_target ON graph_document_relations (target_document_id);

CREATE INDEX ix_active_version_manifests_graph_order ON active_version_manifests (project_id, published_at, document_id)
    WHERE index_ready AND graph_visible;
-- The project graph's "updated at" (last completed synchronization of a visible version).
CREATE INDEX ix_graph_sync_jobs_project_completed ON graph_sync_jobs (project_id, completed_at DESC)
    WHERE status = 'completed';

-- Backfill from the current data (the same rules the application maintains).
UPDATE active_version_manifests m
SET published_at = COALESCE(v.published_at, m.created_at),
    graph_visible = (m.index_ready AND NOT d.is_deleted AND d.status = 'active' AND v.status = 'active'
                     AND d.project_id = m.project_id AND v.project_id = m.project_id AND v.document_id = d.id)
FROM documents d, document_versions v
WHERE d.id = m.document_id AND v.id = m.document_version_id;

UPDATE active_version_manifests m
SET graph_chunk_count = s.chunks,
    graph_edge_count = 2 + s.chunks + s.chunk_tags + s.version_tags
FROM (
    SELECT m2.id,
        (SELECT count(*) FROM chunks c WHERE c.document_version_id = m2.document_version_id AND c.status = 'active') AS chunks,
        (SELECT count(*) FROM chunk_tags t JOIN chunks c ON c.id = t.chunk_id
         WHERE c.document_version_id = m2.document_version_id AND c.status = 'active') AS chunk_tags,
        (SELECT count(*) FROM document_version_tags vt WHERE vt.document_version_id = m2.document_version_id) AS version_tags
    FROM active_version_manifests m2
    WHERE m2.graph_visible
) s
WHERE m.id = s.id;

INSERT INTO graph_document_tags (document_id, tag_id, project_id)
SELECT DISTINCT m.document_id, x.tag_id, m.project_id
FROM active_version_manifests m
JOIN LATERAL (
    SELECT t.tag_id FROM chunk_tags t JOIN chunks c ON c.id = t.chunk_id
    WHERE c.document_version_id = m.document_version_id AND c.status = 'active'
    UNION
    SELECT vt.tag_id FROM document_version_tags vt WHERE vt.document_version_id = m.document_version_id
) x ON true
WHERE m.graph_visible;

INSERT INTO graph_project_tag_usage (project_id, tag_id, document_count)
SELECT project_id, tag_id, count(*) FROM graph_document_tags GROUP BY project_id, tag_id;

INSERT INTO graph_document_relations (project_id, source_document_id, target_document_id, relation, reference_count, source_version_id)
SELECT cr.project_id, cr.document_id, cr.target_document_id, cr.relation_type, count(*), sm.document_version_id
FROM chunk_references cr
JOIN chunks c ON c.id = cr.chunk_id AND c.status = 'active'
JOIN active_version_manifests sm ON sm.document_id = cr.document_id AND sm.document_version_id = cr.document_version_id
    AND sm.graph_visible AND sm.project_id = cr.project_id
JOIN active_version_manifests tm ON tm.document_id = cr.target_document_id AND tm.graph_visible AND tm.project_id = cr.project_id
WHERE cr.status = 'resolved' AND NOT cr.is_deleted AND cr.document_id <> cr.target_document_id
    AND cr.relation_type IN ('references', 'supersedes')
GROUP BY cr.project_id, cr.document_id, cr.target_document_id, cr.relation_type, sm.document_version_id;
