-- CHG-514 PROLE514-001..007: custom project role templates.
-- Additive only: a new table, a nullable member column and permission rows. Existing members keep exactly
-- their current permissions (editor and viewer map to the built-in templates with the same operations).

CREATE TABLE public.project_role_templates (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name character varying(100) NOT NULL,
    description text,
    operations text[] DEFAULT '{}'::text[] NOT NULL,
    builtin_key character varying(16),
    is_active boolean DEFAULT true NOT NULL,
    lock_version integer DEFAULT 1 NOT NULL,
    created_by uuid,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    deleted_by uuid,
    CONSTRAINT project_role_templates_pkey PRIMARY KEY (id),
    CONSTRAINT project_role_templates_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id),
    CONSTRAINT project_role_templates_deleted_by_fkey FOREIGN KEY (deleted_by) REFERENCES public.users(id),
    CONSTRAINT project_role_templates_operations_check CHECK (
        cardinality(operations) >= 1
        AND operations <@ ARRAY['upload', 'update_source', 'extract', 'edit_content', 'references', 'submit_review',
                                'manage_documents', 'validation_questions', 'chat_test', 'view_graph']::text[]
    ),
    CONSTRAINT project_role_templates_builtin_check CHECK (builtin_key IS NULL OR builtin_key IN ('editor', 'viewer')),
    CONSTRAINT project_role_templates_builtin_state_check CHECK (builtin_key IS NULL OR (is_active AND deleted_at IS NULL)),
    CONSTRAINT project_role_templates_lock_version_check CHECK (lock_version >= 1)
);

CREATE UNIQUE INDEX uq_project_role_templates_name_live
    ON public.project_role_templates (name) WHERE deleted_at IS NULL;
CREATE UNIQUE INDEX uq_project_role_templates_builtin
    ON public.project_role_templates (builtin_key) WHERE builtin_key IS NOT NULL;

INSERT INTO public.project_role_templates (name, description, operations, builtin_key)
VALUES
    ('編輯者', 'Built-in Editor: every project operation.',
     ARRAY['upload', 'update_source', 'extract', 'edit_content', 'references', 'submit_review',
           'manage_documents', 'validation_questions', 'chat_test', 'view_graph']::text[], 'editor'),
    ('檢視者', 'Built-in Viewer: ask questions, run validations and view the knowledge graph.',
     ARRAY['chat_test', 'view_graph']::text[], 'viewer');

-- Members: owners never use a template; editor and viewer point to the matching built-in template.
-- A null template on an editor or viewer row also means that built-in template (D514-04).
ALTER TABLE public.project_members
    ADD COLUMN role_template_id uuid,
    ADD CONSTRAINT project_members_role_template_id_fkey
        FOREIGN KEY (role_template_id) REFERENCES public.project_role_templates(id),
    ADD CONSTRAINT project_members_owner_template_check
        CHECK (project_role <> 'owner' OR role_template_id IS NULL);

CREATE INDEX ix_project_members_role_template ON public.project_members (role_template_id) WHERE role_template_id IS NOT NULL;

UPDATE public.project_members AS member
SET role_template_id = template.id
FROM public.project_role_templates AS template
WHERE member.project_role IN ('editor', 'viewer') AND template.builtin_key = member.project_role;

-- CHG-514 D514-07: the new system management area; only system-admin holds it after the upgrade.
INSERT INTO public.role_permissions (role_id, module_name, function_name, can_view, can_create, can_edit, can_delete, can_execute)
SELECT role.id, 'System', 'ProjectRoles', true, true, true, true, false
FROM public.roles AS role
WHERE role.name = 'system-admin' AND role.is_system AND role.deleted_at IS NULL
ON CONFLICT (role_id, module_name, function_name)
DO UPDATE SET can_view = true, can_create = true, can_edit = true, can_delete = true, can_execute = false, updated_at = now();

INSERT INTO public.audit_logs (action, resource_type, result, summary, created_at)
SELECT
    'migration.chg514.project_role_templates',
    'system',
    'success',
    jsonb_build_object(
        'change_id', 'CHG-514',
        'editor_members', (SELECT count(*) FROM public.project_members WHERE project_role = 'editor'),
        'viewer_members', (SELECT count(*) FROM public.project_members WHERE project_role = 'viewer')
    ),
    now();
