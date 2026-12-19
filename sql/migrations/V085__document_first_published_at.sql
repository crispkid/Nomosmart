-- CHG-608 (B-235) REPORTIDX608-001: the first time each document was published.
--
-- The "newly published documents" report card counts documents whose first publication falls in the report range.
-- It used to compute min(document_versions.published_at) per document over every version on each request; the
-- value is now written once, when the document is first published, and never changed by a later republish.
ALTER TABLE documents ADD COLUMN first_published_at timestamptz;

UPDATE documents d
SET first_published_at = first.published_at
FROM (
    SELECT document_id, min(published_at) AS published_at
    FROM document_versions
    WHERE published_at IS NOT NULL
    GROUP BY document_id
) first
WHERE first.document_id = d.id;
