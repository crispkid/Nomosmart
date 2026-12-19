-- CHG-613 (B-231): queue of documents whose searchable name changed, kept by the database.
--
-- TITLEQ613-001: question routing and chunk reference name matching used to load every document title of a project
-- into memory. They now query the OpenSearch index {prefix}-document-titles. A background task writes the index from
-- this queue: a trigger queues a document in the same transaction as the change, so routing and name matching also
-- read queued documents from PostgreSQL and never miss a change the index has not received yet (D613-02).
--
-- Queued: a document that is created, hard-deleted, or changes title, is_deleted, status, project_id or source_type;
-- a document whose version changes status; a document whose active version manifest is created, changed or removed.
-- queued_at is the index document's external version (D613-03): clock_timestamp(), never earlier than the previous
-- value plus one microsecond, so a later change always has a higher version.
--
-- Rollback: application versions before CHG-613 ignore the table and its triggers. To remove them:
--   DROP TRIGGER document_title_sync_insert ON documents; (and the other triggers below)
--   DROP TABLE document_title_sync; DROP FUNCTION document_title_sync_documents(),
--   document_title_sync_versions(), document_title_sync_manifests();

CREATE TABLE public.document_title_sync (
    document_id uuid PRIMARY KEY,
    project_id uuid NOT NULL,
    queued_at timestamp with time zone NOT NULL
);

CREATE INDEX ix_document_title_sync_project ON public.document_title_sync (project_id);
CREATE INDEX ix_document_title_sync_queued ON public.document_title_sync (queued_at);

COMMENT ON TABLE public.document_title_sync IS
    'CHG-613: documents to write to the OpenSearch document-title index; queued_at is the external version.';

-- Every existing document goes to the index once, by the background task after the upgrade.
INSERT INTO public.document_title_sync (document_id, project_id, queued_at)
SELECT id, project_id, clock_timestamp() FROM public.documents;

CREATE FUNCTION document_title_sync_documents() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT id, project_id, clock_timestamp() FROM new_rows
        ON CONFLICT (document_id) DO UPDATE
            SET project_id = EXCLUDED.project_id, queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT id, project_id, clock_timestamp() FROM old_rows
        ON CONFLICT (document_id) DO UPDATE
            SET queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    ELSE
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT n.id, n.project_id, clock_timestamp()
        FROM new_rows n JOIN old_rows o ON o.id = n.id
        WHERE (n.title, n.is_deleted, n.status, n.project_id, n.source_type)
              IS DISTINCT FROM (o.title, o.is_deleted, o.status, o.project_id, o.source_type)
        ON CONFLICT (document_id) DO UPDATE
            SET project_id = EXCLUDED.project_id, queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION document_title_sync_versions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
    SELECT DISTINCT ON (n.document_id) n.document_id, n.project_id, clock_timestamp()
    FROM new_rows n JOIN old_rows o ON o.id = n.id
    WHERE n.status IS DISTINCT FROM o.status OR n.document_id IS DISTINCT FROM o.document_id
    ON CONFLICT (document_id) DO UPDATE
        SET queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    RETURN NULL;
END $$;

CREATE FUNCTION document_title_sync_manifests() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT DISTINCT ON (document_id) document_id, project_id, clock_timestamp() FROM new_rows
        ON CONFLICT (document_id) DO UPDATE
            SET queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT DISTINCT ON (document_id) document_id, project_id, clock_timestamp() FROM old_rows
        ON CONFLICT (document_id) DO UPDATE
            SET queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    ELSE
        INSERT INTO public.document_title_sync AS q (document_id, project_id, queued_at)
        SELECT DISTINCT ON (document_id) document_id, project_id, clock_timestamp()
        FROM (SELECT document_id, project_id FROM new_rows UNION SELECT document_id, project_id FROM old_rows) changed
        ON CONFLICT (document_id) DO UPDATE
            SET queued_at = GREATEST(q.queued_at + interval '1 microsecond', clock_timestamp());
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER document_title_sync_insert AFTER INSERT ON public.documents
    REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_documents();
CREATE TRIGGER document_title_sync_update AFTER UPDATE ON public.documents
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_documents();
CREATE TRIGGER document_title_sync_delete AFTER DELETE ON public.documents
    REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_documents();
CREATE TRIGGER document_title_sync_update AFTER UPDATE ON public.document_versions
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_versions();
CREATE TRIGGER document_title_sync_insert AFTER INSERT ON public.active_version_manifests
    REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_manifests();
CREATE TRIGGER document_title_sync_update AFTER UPDATE ON public.active_version_manifests
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_manifests();
CREATE TRIGGER document_title_sync_delete AFTER DELETE ON public.active_version_manifests
    REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION document_title_sync_manifests();
