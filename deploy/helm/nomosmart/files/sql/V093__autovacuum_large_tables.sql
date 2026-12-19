-- CHG-614 (B-230) AUTOVAC614-001: autovacuum settings for the tables that grow fastest.
--
-- The defaults vacuum a table after 20% of its rows change and analyze it after 10%. On a table with hundreds of
-- millions of rows that leaves tens of millions of dead rows and stale statistics. These tables are vacuumed after
-- 1% of their rows change or are inserted, and analyzed after 0.5%. The document-title queue (V092) is small and
-- busy, so it uses fixed thresholds instead of a share of its size. No table is partitioned (Q6 C).
--
-- ALTER TABLE ... SET (...) takes a SHARE UPDATE EXCLUSIVE lock: reads and writes continue.
-- Rollback: ALTER TABLE <table> RESET (autovacuum_vacuum_scale_factor, autovacuum_analyze_scale_factor,
-- autovacuum_vacuum_insert_scale_factor, autovacuum_vacuum_threshold, autovacuum_analyze_threshold);

DO $$
DECLARE
    large text;
BEGIN
    FOREACH large IN ARRAY ARRAY['chunks', 'embedding_build_vectors', 'chunk_tags', 'chunk_id_mentions', 'evidence_mentions',
                                 'outbox_events', 'ai_model_usage_events', 'audit_logs'] LOOP
        EXECUTE format('ALTER TABLE public.%I SET (autovacuum_vacuum_scale_factor = 0.01, '
                       'autovacuum_analyze_scale_factor = 0.005, autovacuum_vacuum_insert_scale_factor = 0.01)', large);
    END LOOP;
END $$;

ALTER TABLE public.document_title_sync SET (
    autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 1000,
    autovacuum_analyze_scale_factor = 0, autovacuum_analyze_threshold = 1000
);
