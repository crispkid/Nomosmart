-- CHG-604 (B-222) LAYOUT604-001: the search index layout of each Embedding Profile.
--
-- 1 = the original layout (lucene float32 vectors kept in _source, one staging index per document version);
-- 3 = the scale layout (faiss fp16 vectors left out of _source, configurable shards, one shared staging index per
-- profile). Existing profiles keep layout 1 until the background upgrade has rebuilt their indexes from the vectors
-- PostgreSQL keeps and switched them; profiles created after this migration start at layout 3.
ALTER TABLE embedding_profiles ADD COLUMN index_layout smallint NOT NULL DEFAULT 1;
ALTER TABLE embedding_profiles ALTER COLUMN index_layout SET DEFAULT 3;
ALTER TABLE embedding_profiles ADD CONSTRAINT ck_embedding_profiles_index_layout CHECK (index_layout IN (1, 3));
