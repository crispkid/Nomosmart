-- CHG-625 (B-257): clear the document lists that older public API records stored.
--
-- PUBCLEAR625-001: every question used to store the ids of all documents and versions it searched, in
-- public_api_request_logs.selected_document_ids and selected_document_version_ids. Questions now search the whole
-- project and store [] (CHG-623), and nothing reads the old lists. This sets both to [] on existing records; every
-- other column keeps its value.
--
-- PUBCLEAR625-002: a record on legal hold, or whose lists are not JSON arrays, is left as it is.
-- PUBCLEAR625-003: the evidence_mentions triggers (V090) rebuild what each changed record mentions, so ids named in
-- its citations stay recorded.
--
-- One transaction: a failure leaves every list as it was, and the migration can be run again. The lock blocks writes to
-- the table until it ends; reads continue.
-- Rollback: the lists cannot be recreated. Restore the PostgreSQL backup taken before the upgrade.
DO $$
DECLARE
    batch_size constant integer := 200;
    total bigint;
    first_row bigint := 1;
BEGIN
    LOCK TABLE public.public_api_request_logs IN SHARE ROW EXCLUSIVE MODE;

    CREATE TEMP TABLE v094_records ON COMMIT DROP AS
    SELECT row_number() OVER (ORDER BY id) AS position, id
      FROM public.public_api_request_logs
     WHERE NOT legal_hold
       AND jsonb_typeof(selected_document_ids) = 'array'
       AND jsonb_typeof(selected_document_version_ids) = 'array'
       AND (selected_document_ids <> '[]'::jsonb OR selected_document_version_ids <> '[]'::jsonb);
    CREATE UNIQUE INDEX ON v094_records (position);
    ANALYZE v094_records;
    SELECT count(*) INTO total FROM v094_records;

    -- In batches, because one record of a large project can hold several megabytes of ids.
    WHILE first_row <= total LOOP
        UPDATE public.public_api_request_logs AS log
           SET selected_document_ids = '[]'::jsonb, selected_document_version_ids = '[]'::jsonb
          FROM v094_records AS record
         WHERE record.position BETWEEN first_row AND first_row + batch_size - 1
           AND log.id = record.id;
        first_row := first_row + batch_size;
    END LOOP;

    IF EXISTS (SELECT 1 FROM public.public_api_request_logs AS log JOIN v094_records AS record ON record.id = log.id
                WHERE log.selected_document_ids <> '[]'::jsonb OR log.selected_document_version_ids <> '[]'::jsonb) THEN
        RAISE EXCEPTION 'V094: some public API records still list documents; nothing was changed';
    END IF;

    INSERT INTO public.audit_logs (action, resource_type, result, summary, created_at)
    SELECT 'migration.chg625.public_api_document_lists', 'system', 'success',
           jsonb_build_object(
               'change_id', 'CHG-625',
               'cleared_records', total,
               'kept_on_legal_hold', count(*) FILTER (WHERE legal_hold),
               'kept_unexpected_shape', count(*) FILTER (WHERE NOT legal_hold)),
           now()
      FROM public.public_api_request_logs
     WHERE selected_document_ids <> '[]'::jsonb OR selected_document_version_ids <> '[]'::jsonb;
END $$;
