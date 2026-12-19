-- CHG-611 (B-238): which history rows mention which ids and index names, kept by the database.
--
-- MENTTBL611-001: the soft-deleted residue cleanup, graph residue and index residue must refuse to retire anything a
-- question, validation, approval or public API record still mentions. They used to cast these JSON columns to text
-- across every project and search them, a full scan that does not scale. This table records the same facts once, at
-- write time, so each check becomes an index lookup (the same approach as chunk_id_mentions, V080).
--
-- Recorded, lower case: every UUID anywhere in the JSON; the core of every staging index name
-- (staging-p<8 hex>-v<8 hex>, also with -edit-<32 hex>; D611-03); and every string value under a key whose name
-- contains "index" (index_name, staging_index, selected_index). A row whose JSON does not have the expected shape
-- adds 'shape:<project id>' (MENTSHAPE611-001).
--
-- source_table: 1 chat_records, 2 validation_runs, 3 validation_run_items, 4 approval_evidence_manifests,
-- 5 public_api_request_logs. There is no foreign key: one table serves five sources, and the delete trigger removes
-- a source row's mentions.
CREATE TABLE evidence_mentions (
    mentioned text NOT NULL,
    source_table smallint NOT NULL CHECK (source_table BETWEEN 1 AND 5),
    source_id uuid NOT NULL,
    PRIMARY KEY (mentioned, source_table, source_id)
);
CREATE INDEX ix_evidence_mentions_source ON evidence_mentions (source_table, source_id);

CREATE FUNCTION evidence_text_values(doc text) RETURNS SETOF text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT lower(match[1])
      FROM regexp_matches(doc, '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})', 'g') AS match
    UNION
    SELECT lower(match[1])
      FROM regexp_matches(doc, '(staging-p[0-9a-fA-F]{8}-v[0-9a-fA-F]{8})', 'g') AS match
    UNION
    SELECT lower(match[1])
      FROM regexp_matches(doc, '(staging-p[0-9a-fA-F]{8}-v[0-9a-fA-F]{8}-edit-[0-9a-fA-F]{32})', 'g') AS match
$$;

CREATE FUNCTION evidence_index_values(doc jsonb) RETURNS SETOF text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT DISTINCT lower(entry.value #>> '{}')
      FROM jsonb_path_query(doc, 'strict $.** ? (@.type() == "object")') AS node(value)
           CROSS JOIN LATERAL jsonb_each(node.value) AS entry
     WHERE entry.key ILIKE '%index%' AND jsonb_typeof(entry.value) = 'string' AND entry.value #>> '{}' <> ''
$$;

-- The shapes the residue cleanup accepts (the same rules it used to check row by row).
CREATE FUNCTION evidence_shape_ok(kind text, doc jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE kind
        WHEN 'list' THEN coalesce(jsonb_typeof(doc) = 'array'
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(doc) AS item(value) WHERE jsonb_typeof(item.value) <> 'object'), false)
        WHEN 'ids' THEN coalesce(jsonb_typeof(doc) = 'array'
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(doc) AS item(value)
                             WHERE jsonb_typeof(item.value) <> 'string'
                                OR NOT (item.value #>> '{}') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'), false)
        WHEN 'manifest' THEN coalesce(jsonb_typeof(doc) = 'object'
            AND coalesce(doc ->> 'state', '') <> 'legacy_manifest_unavailable', false)
        ELSE false END
$$;

CREATE FUNCTION evidence_source_columns(source smallint) RETURNS text[][]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE source
        WHEN 1 THEN ARRAY[['reference_docs', 'list'], ['selected_document_version_ids', 'ids']]
        WHEN 2 THEN ARRAY[['execution_manifest', 'manifest'], ['selected_document_ids', 'ids']]
        WHEN 3 THEN ARRAY[['reference_docs', 'list'], ['selected_document_ids', 'ids']]
        WHEN 4 THEN ARRAY[['manifest', 'manifest'], ['manifest', 'manifest']]
        WHEN 5 THEN ARRAY[['citations', 'list'], ['selected_document_ids', 'ids'], ['selected_document_version_ids', 'ids']]
    END
$$;

-- Everything one source row contributes: its mentions and, when a column has an unexpected shape, its project's mark.
CREATE FUNCTION evidence_row_values(source smallint, row_value jsonb) RETURNS SETOF text
LANGUAGE plpgsql STABLE AS $$
DECLARE
    columns text[][] := evidence_source_columns(source);
    project uuid;
    i int;
BEGIN
    FOR i IN 1 .. array_length(columns, 1) LOOP
        RETURN QUERY SELECT evidence_text_values(coalesce((row_value -> columns[i][1])::text, ''));
        IF jsonb_typeof(row_value -> columns[i][1]) IN ('object', 'array') THEN
            RETURN QUERY SELECT evidence_index_values(row_value -> columns[i][1]);
        END IF;
    END LOOP;
    FOR i IN 1 .. array_length(columns, 1) LOOP
        IF NOT evidence_shape_ok(columns[i][2], row_value -> columns[i][1]) THEN
            IF source = 3 THEN
                SELECT run.project_id INTO project FROM validation_runs run WHERE run.id = (row_value ->> 'run_id')::uuid;
            ELSE
                project := (row_value ->> 'project_id')::uuid;
            END IF;
            RETURN NEXT 'shape:' || coalesce(project::text, 'unknown');
            RETURN;
        END IF;
    END LOOP;
END
$$;

CREATE FUNCTION evidence_source_code(table_name text) RETURNS smallint
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE table_name WHEN 'chat_records' THEN 1 WHEN 'validation_runs' THEN 2 WHEN 'validation_run_items' THEN 3
                           WHEN 'approval_evidence_manifests' THEN 4 WHEN 'public_api_request_logs' THEN 5 END::smallint
$$;

-- D611-08: statement-level triggers with transition tables; an UPDATE rebuilds only rows whose tracked JSON (or
-- owner) changed, and a DELETE removes the row's mentions.
CREATE FUNCTION evidence_mentions_after_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source smallint := evidence_source_code(TG_TABLE_NAME);
BEGIN
    INSERT INTO evidence_mentions (mentioned, source_table, source_id)
    SELECT DISTINCT value, source, (row_value ->> 'id')::uuid
      FROM (SELECT to_jsonb(new_rows) AS row_value FROM new_rows) AS rows
           CROSS JOIN LATERAL evidence_row_values(source, rows.row_value) AS value
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END
$$;

CREATE FUNCTION evidence_mentions_after_update() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source smallint := evidence_source_code(TG_TABLE_NAME);
    tracked text[] := ARRAY(SELECT DISTINCT c.columns[i][1]
                              FROM (SELECT evidence_source_columns(source) AS columns) AS c,
                                   generate_subscripts(c.columns, 1) AS i) || ARRAY['project_id', 'run_id'];
BEGIN
    DELETE FROM evidence_mentions mention
     USING new_rows n JOIN old_rows o ON o.id = n.id
     WHERE mention.source_table = source AND mention.source_id = n.id
       AND EXISTS (SELECT 1 FROM unnest(tracked) AS column_name
                    WHERE to_jsonb(n) -> column_name IS DISTINCT FROM to_jsonb(o) -> column_name);
    INSERT INTO evidence_mentions (mentioned, source_table, source_id)
    SELECT DISTINCT value, source, n.id
      FROM new_rows n JOIN old_rows o ON o.id = n.id
           CROSS JOIN LATERAL evidence_row_values(source, to_jsonb(n)) AS value
     WHERE EXISTS (SELECT 1 FROM unnest(tracked) AS column_name
                    WHERE to_jsonb(n) -> column_name IS DISTINCT FROM to_jsonb(o) -> column_name)
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END
$$;

CREATE FUNCTION evidence_mentions_after_delete() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source smallint := evidence_source_code(TG_TABLE_NAME);
BEGIN
    DELETE FROM evidence_mentions mention
     USING old_rows
     WHERE mention.source_table = source AND mention.source_id = old_rows.id;
    RETURN NULL;
END
$$;

-- The triggers are created before the backfill: creating them locks each table against writes until this migration
-- commits, so no row written meanwhile can be missed.
DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['chat_records', 'validation_runs', 'validation_run_items',
                                      'approval_evidence_manifests', 'public_api_request_logs'] LOOP
        EXECUTE format('CREATE TRIGGER evidence_mentions_insert AFTER INSERT ON %I REFERENCING NEW TABLE AS new_rows '
                       'FOR EACH STATEMENT EXECUTE FUNCTION evidence_mentions_after_insert()', table_name);
        EXECUTE format('CREATE TRIGGER evidence_mentions_update AFTER UPDATE ON %I REFERENCING OLD TABLE AS old_rows '
                       'NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION evidence_mentions_after_update()', table_name);
        EXECUTE format('CREATE TRIGGER evidence_mentions_delete AFTER DELETE ON %I REFERENCING OLD TABLE AS old_rows '
                       'FOR EACH STATEMENT EXECUTE FUNCTION evidence_mentions_after_delete()', table_name);
        EXECUTE format('INSERT INTO evidence_mentions (mentioned, source_table, source_id) '
                       'SELECT DISTINCT value, %s, source_row.id FROM %I AS source_row '
                       'CROSS JOIN LATERAL evidence_row_values(%s::smallint, to_jsonb(source_row)) AS value '
                       'ON CONFLICT DO NOTHING',
                       evidence_source_code(table_name), table_name, evidence_source_code(table_name));
    END LOOP;
END
$$;
