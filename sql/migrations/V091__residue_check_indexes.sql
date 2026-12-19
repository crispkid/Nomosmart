-- CHG-611 (D611-02): indexes for the residue checks, built without blocking writes; rerunning repairs an invalid
-- index left by an interrupted build.
-- MENTCHK611-001: "does this project hold encrypted citations" reads one index entry instead of the project's log.
DROP INDEX CONCURRENTLY IF EXISTS ix_public_api_request_logs_encrypted_citations;
CREATE INDEX CONCURRENTLY ix_public_api_request_logs_encrypted_citations
    ON public_api_request_logs (project_id) WHERE citations_encrypted IS NOT NULL;
-- MENTSTEP611-001: the pipeline runs of the related versions are found by version.
DROP INDEX CONCURRENTLY IF EXISTS ix_pipeline_runs_document_version_id;
CREATE INDEX CONCURRENTLY ix_pipeline_runs_document_version_id ON pipeline_runs (document_version_id);
