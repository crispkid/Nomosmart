-- CHG-510 PRMT510-008: Tagging model type, Tagging and project-scope system prompts, per-project tagging model.
-- Additive only: existing models, prompts and projects are unchanged. Existing projects keep tagging_model_id NULL and
-- use the system default Tagging model at run time (TAGM510-002); existing Chat prompts are used for answering only.

-- TAGM510-001: Tagging is a new AI model type.
ALTER TABLE public.ai_models DROP CONSTRAINT ai_models_model_type_check;
ALTER TABLE public.ai_models ADD CONSTRAINT ai_models_model_type_check
    CHECK (model_type IN ('OCR', 'Embedding', 'Chat', 'Judge', 'Reranker', 'Tagging'));

-- PRMT510-001: Tagging prompts; PRMT510-002: project-scope prompts (Chat and Tagging only).
ALTER TABLE public.system_prompts ADD COLUMN IF NOT EXISTS project_id uuid;
ALTER TABLE public.system_prompts ADD CONSTRAINT system_prompts_project_id_fkey
    FOREIGN KEY (project_id) REFERENCES public.projects(id);

ALTER TABLE public.system_prompts DROP CONSTRAINT system_prompts_model_type_check;
ALTER TABLE public.system_prompts ADD CONSTRAINT system_prompts_model_type_check
    CHECK (model_type IN ('Chat', 'Judge', 'Tagging'));

ALTER TABLE public.system_prompts DROP CONSTRAINT system_prompts_scope_check;
ALTER TABLE public.system_prompts ADD CONSTRAINT system_prompts_scope_check
    CHECK (prompt_scope IN ('global', 'model', 'project'));

ALTER TABLE public.system_prompts DROP CONSTRAINT system_prompts_scope_model_check;
ALTER TABLE public.system_prompts ADD CONSTRAINT system_prompts_scope_model_check
    CHECK (
        (prompt_scope = 'global' AND model_id IS NULL AND project_id IS NULL)
        OR (prompt_scope = 'model' AND model_id IS NOT NULL AND project_id IS NULL)
        OR (prompt_scope = 'project' AND project_id IS NOT NULL AND model_id IS NULL
            AND model_type IN ('Chat', 'Tagging'))
    );

CREATE UNIQUE INDEX IF NOT EXISTS uq_system_prompts_project_type
    ON public.system_prompts USING btree (project_id, model_type)
    WHERE prompt_scope = 'project';

-- TAGM510-002: per-project tagging model; NULL means "use the system default Tagging model".
ALTER TABLE public.projects ADD COLUMN IF NOT EXISTS tagging_model_id uuid;
ALTER TABLE public.projects ADD CONSTRAINT projects_tagging_model_id_fkey
    FOREIGN KEY (tagging_model_id) REFERENCES public.ai_models(id);
CREATE INDEX IF NOT EXISTS ix_projects_tagging_model_id ON public.projects USING btree (tagging_model_id);
