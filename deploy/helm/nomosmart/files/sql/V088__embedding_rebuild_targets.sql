-- CHG-610 RBTGT610-001: background estimates and one row per rebuilt version.
-- Additive only: new tables and new nullable or defaulted columns; no existing row changes.

CREATE TABLE public.project_embedding_rebuild_estimates (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    project_id uuid NOT NULL,
    to_model_id uuid NOT NULL,
    status character varying(16) DEFAULT 'queued'::character varying NOT NULL,
    requested_by uuid NOT NULL,
    selected boolean DEFAULT false NOT NULL,
    total_versions integer DEFAULT 0 NOT NULL,
    done_versions integer DEFAULT 0 NOT NULL,
    target_count integer DEFAULT 0 NOT NULL,
    target_digest character varying(80),
    result jsonb DEFAULT '{}'::jsonb NOT NULL,
    error_code character varying(100),
    attempt integer DEFAULT 0 NOT NULL,
    lease_token uuid,
    lease_expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    CONSTRAINT project_embedding_rebuild_estimates_pkey PRIMARY KEY (id),
    CONSTRAINT project_embedding_rebuild_estimates_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id),
    CONSTRAINT project_embedding_rebuild_estimates_to_model_id_fkey FOREIGN KEY (to_model_id) REFERENCES public.ai_models(id),
    CONSTRAINT project_embedding_rebuild_estimates_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id),
    CONSTRAINT project_embedding_rebuild_estimates_status_check CHECK (status IN ('queued', 'running', 'ready', 'failed')),
    CONSTRAINT project_embedding_rebuild_estimates_counts_check
        CHECK (total_versions >= 0 AND done_versions >= 0 AND target_count >= 0 AND attempt >= 0)
);

-- D610-07: one unfinished estimate per project and model.
CREATE UNIQUE INDEX uq_project_embedding_rebuild_estimates_open
    ON public.project_embedding_rebuild_estimates (project_id, to_model_id) WHERE status IN ('queued', 'running');
CREATE INDEX ix_project_embedding_rebuild_estimates_project
    ON public.project_embedding_rebuild_estimates (project_id, to_model_id, created_at DESC);

CREATE TABLE public.project_embedding_rebuild_targets (
    estimate_id uuid NOT NULL,
    version_id uuid NOT NULL,
    document_id uuid NOT NULL,
    kind character varying(16) NOT NULL,
    old_model_id uuid,
    old_profile_id uuid,
    estimated boolean DEFAULT false NOT NULL,
    chunk_count integer DEFAULT 0 NOT NULL,
    estimated_tokens bigint DEFAULT 0 NOT NULL,
    incompatible_reason character varying(64),
    reusable_build_id uuid,
    state character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    build_id uuid,
    new_profile_id uuid,
    new_index text,
    old_index text,
    backfilled boolean DEFAULT false NOT NULL,
    cleaned boolean DEFAULT false NOT NULL,
    CONSTRAINT project_embedding_rebuild_targets_pkey PRIMARY KEY (estimate_id, version_id),
    CONSTRAINT project_embedding_rebuild_targets_estimate_id_fkey FOREIGN KEY (estimate_id)
        REFERENCES public.project_embedding_rebuild_estimates(id) ON DELETE CASCADE,
    CONSTRAINT project_embedding_rebuild_targets_version_id_fkey FOREIGN KEY (version_id)
        REFERENCES public.document_versions(id) ON DELETE CASCADE,
    CONSTRAINT project_embedding_rebuild_targets_reusable_build_id_fkey FOREIGN KEY (reusable_build_id)
        REFERENCES public.embedding_builds(id) ON DELETE SET NULL,
    CONSTRAINT project_embedding_rebuild_targets_build_id_fkey FOREIGN KEY (build_id)
        REFERENCES public.embedding_builds(id) ON DELETE SET NULL,
    CONSTRAINT project_embedding_rebuild_targets_new_profile_id_fkey FOREIGN KEY (new_profile_id)
        REFERENCES public.embedding_profiles(id),
    CONSTRAINT project_embedding_rebuild_targets_kind_check CHECK (kind IN ('published', 'staging')),
    CONSTRAINT project_embedding_rebuild_targets_state_check CHECK (state IN ('pending', 'built', 'skipped')),
    CONSTRAINT project_embedding_rebuild_targets_counts_check CHECK (chunk_count >= 0 AND estimated_tokens >= 0)
);

-- Deletion paths (CHG-609 FKIDX609-001 rule): versions and builds deleted elsewhere find their target rows by index.
CREATE INDEX ix_project_embedding_rebuild_targets_version ON public.project_embedding_rebuild_targets (version_id);
CREATE INDEX ix_project_embedding_rebuild_targets_build
    ON public.project_embedding_rebuild_targets (build_id) WHERE build_id IS NOT NULL;
CREATE INDEX ix_project_embedding_rebuild_targets_reusable
    ON public.project_embedding_rebuild_targets (reusable_build_id) WHERE reusable_build_id IS NOT NULL;
-- The work queues of one estimate or run.
CREATE INDEX ix_project_embedding_rebuild_targets_unestimated
    ON public.project_embedding_rebuild_targets (estimate_id, version_id) WHERE NOT estimated;
CREATE INDEX ix_project_embedding_rebuild_targets_pending
    ON public.project_embedding_rebuild_targets (estimate_id, version_id) WHERE state = 'pending';
CREATE INDEX ix_project_embedding_rebuild_targets_unfilled
    ON public.project_embedding_rebuild_targets (estimate_id, version_id) WHERE state = 'built' AND NOT backfilled;
CREATE INDEX ix_project_embedding_rebuild_targets_uncleaned
    ON public.project_embedding_rebuild_targets (estimate_id, version_id) WHERE state = 'built' AND NOT cleaned;

ALTER TABLE public.project_embedding_rebuild_runs
    ADD COLUMN estimate_id uuid,
    ADD COLUMN phase character varying(16),
    ADD COLUMN filled_chunks bigint DEFAULT 0 NOT NULL,
    ADD COLUMN total_chunks bigint DEFAULT 0 NOT NULL,
    ADD CONSTRAINT project_embedding_rebuild_runs_estimate_id_fkey FOREIGN KEY (estimate_id)
        REFERENCES public.project_embedding_rebuild_estimates(id),
    ADD CONSTRAINT project_embedding_rebuild_runs_phase_check CHECK (phase IS NULL OR phase IN ('building', 'switching', 'backfilling')),
    ADD CONSTRAINT project_embedding_rebuild_runs_fill_check CHECK (filled_chunks >= 0 AND total_chunks >= 0);

CREATE UNIQUE INDEX uq_project_embedding_rebuild_runs_estimate
    ON public.project_embedding_rebuild_runs (estimate_id) WHERE estimate_id IS NOT NULL;
