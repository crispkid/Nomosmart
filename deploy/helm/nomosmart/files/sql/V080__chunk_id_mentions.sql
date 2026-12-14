-- CHG-599 (B-216): which chunks mention which chunk ids, kept by the database.
--
-- MENTION599-001: the soft-deleted residue cleanup must refuse to retire a chunk that another version's chunk still
-- mentions anywhere in its JSON. It used to cast every chunk's chunk_strategy and source_mapping to text and search
-- it, a full scan of the chunks table that does not scale to hundreds of millions of chunks. This table records the
-- same facts once, at write time, so the check becomes an index lookup.
--
-- Every UUID in chunk_strategy and source_mapping is recorded, at any depth and under any key, except the top-level
-- previous_chunk_id / next_chunk_id of chunk_strategy (always the same version; Q2 A), the chunk's own id, and the two
-- model ids tag_receipt.model_id and embedding_input_contract.model_id (CHG-600: about two of every three rows, never a
-- chunk id; other values in those objects are still recorded).
-- mentioned_chunk_id has no foreign key: it may be a document, version or deleted chunk id.
CREATE TABLE chunk_id_mentions (
    mentioned_chunk_id uuid NOT NULL,
    chunk_id uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    PRIMARY KEY (mentioned_chunk_id, chunk_id)
);
CREATE INDEX ix_chunk_id_mentions_chunk_id ON chunk_id_mentions (chunk_id);

CREATE FUNCTION chunk_mentioned_ids(strategy jsonb, mapping jsonb) RETURNS SETOF uuid
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT DISTINCT match[1]::uuid
      FROM regexp_matches(
               coalesce(CASE WHEN jsonb_typeof(strategy) = 'object'
                             THEN strategy - 'previous_chunk_id' - 'next_chunk_id'
                                           #- '{tag_receipt,model_id}' #- '{embedding_input_contract,model_id}'
                             ELSE strategy END::text, '')
               || ' ' || coalesce(mapping::text, ''),
               '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})', 'g') AS match
$$;

-- D599-01: statement-level triggers with transition tables run one set operation per INSERT or UPDATE statement.
-- PostgreSQL does not allow a column list with transition tables, so the UPDATE trigger compares the JSON itself and
-- rebuilds only chunks whose chunk_strategy or source_mapping changed (a status change leaves the rows alone).
CREATE FUNCTION chunk_id_mentions_after_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO chunk_id_mentions (mentioned_chunk_id, chunk_id)
    SELECT DISTINCT ids.id, new_rows.id
      FROM new_rows CROSS JOIN LATERAL chunk_mentioned_ids(new_rows.chunk_strategy, new_rows.source_mapping) AS ids(id)
     WHERE ids.id <> new_rows.id
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END
$$;

CREATE FUNCTION chunk_id_mentions_after_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM chunk_id_mentions mention
     USING new_rows JOIN old_rows ON old_rows.id = new_rows.id
     WHERE mention.chunk_id = new_rows.id
       AND (old_rows.chunk_strategy IS DISTINCT FROM new_rows.chunk_strategy
            OR old_rows.source_mapping IS DISTINCT FROM new_rows.source_mapping);
    INSERT INTO chunk_id_mentions (mentioned_chunk_id, chunk_id)
    SELECT DISTINCT ids.id, new_rows.id
      FROM new_rows JOIN old_rows ON old_rows.id = new_rows.id
           CROSS JOIN LATERAL chunk_mentioned_ids(new_rows.chunk_strategy, new_rows.source_mapping) AS ids(id)
     WHERE ids.id <> new_rows.id
       AND (old_rows.chunk_strategy IS DISTINCT FROM new_rows.chunk_strategy
            OR old_rows.source_mapping IS DISTINCT FROM new_rows.source_mapping)
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END
$$;

-- The triggers are created before the backfill: creating them locks chunks against writes until this migration
-- commits, so no chunk written meanwhile can be missed.
CREATE TRIGGER chunk_id_mentions_insert AFTER INSERT ON chunks
    REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION chunk_id_mentions_after_insert();
CREATE TRIGGER chunk_id_mentions_update AFTER UPDATE ON chunks
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION chunk_id_mentions_after_update();

INSERT INTO chunk_id_mentions (mentioned_chunk_id, chunk_id)
SELECT DISTINCT ids.id, chunks.id
  FROM chunks CROSS JOIN LATERAL chunk_mentioned_ids(chunks.chunk_strategy, chunks.source_mapping) AS ids(id)
 WHERE ids.id <> chunks.id;
