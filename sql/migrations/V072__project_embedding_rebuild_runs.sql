-- CHG-511 REEMB511-008: one row per Embedding model change that rebuilds a project's vectors.
-- Additive only: no existing table or row changes.

CREATE TABLE public.project_embedding_rebuild_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    project_id uuid NOT NULL,
    from_model_id uuid NOT NULL,
    to_model_id uuid NOT NULL,
    status character varying(32) DEFAULT 'queued'::character varying NOT NULL,
    requested_by uuid NOT NULL,
    request_source character varying(32) NOT NULL,
    total_versions integer DEFAULT 0 NOT NULL,
    done_versions integer DEFAULT 0 NOT NULL,
    estimate jsonb DEFAULT '{}'::jsonb NOT NULL,
    checkpoint jsonb DEFAULT '{}'::jsonb NOT NULL,
    attempt integer DEFAULT 0 NOT NULL,
    lease_token uuid,
    lease_expires_at timestamp with time zone,
    heartbeat_at timestamp with time zone,
    queued_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    error_code character varying(100),
    CONSTRAINT project_embedding_rebuild_runs_pkey PRIMARY KEY (id),
    CONSTRAINT project_embedding_rebuild_runs_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id),
    CONSTRAINT project_embedding_rebuild_runs_from_model_id_fkey FOREIGN KEY (from_model_id) REFERENCES public.ai_models(id),
    CONSTRAINT project_embedding_rebuild_runs_to_model_id_fkey FOREIGN KEY (to_model_id) REFERENCES public.ai_models(id),
    CONSTRAINT project_embedding_rebuild_runs_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id),
    CONSTRAINT project_embedding_rebuild_runs_status_check
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    CONSTRAINT project_embedding_rebuild_runs_source_check
        CHECK (request_source IN ('project_settings', 'system_management')),
    CONSTRAINT project_embedding_rebuild_runs_counts_check
        CHECK (total_versions >= 0 AND done_versions >= 0 AND done_versions <= total_versions AND attempt >= 0)
);

-- REEMB511-010: only one unfinished rebuild in the whole system.
CREATE UNIQUE INDEX uq_project_embedding_rebuild_runs_open
    ON public.project_embedding_rebuild_runs ((true)) WHERE status IN ('queued', 'running');

CREATE INDEX ix_project_embedding_rebuild_runs_project
    ON public.project_embedding_rebuild_runs (project_id, queued_at DESC);
