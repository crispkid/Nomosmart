-- CHG-513 SYSPERM513-006: system management permissions are split into one row per settings area.
-- Additive only: no row is deleted. The former Menu.SystemManagement rows stay for traceability but are no
-- longer read (D513-02). Only system-admin receives the new rows (Peter Q3B); other roles are re-granted by
-- a system-admin after the upgrade.

WITH managed (module_name, function_name, can_view, can_create, can_edit, can_delete, can_execute) AS (
    VALUES
        ('Menu', 'KnowledgeProjects', true, true, false, false, false),
        ('Menu', 'Reports', true, false, false, false, false),
        ('Project', 'ProjectArchive', false, false, false, false, true),
        ('Report', 'ModelReport', true, false, false, false, false),
        ('Report', 'AllProjects', true, false, false, false, false),
        ('Approval', 'ApprovalAdministration', false, false, false, false, true),
        ('System', 'People', true, true, true, true, false),
        ('System', 'Identity', true, false, true, false, false),
        ('System', 'AI', true, true, true, true, false),
        ('System', 'Documents', true, false, true, false, false),
        ('System', 'QuestionAnswering', true, false, true, false, false),
        ('System', 'ProjectSettings', true, false, true, false, false),
        ('System', 'Approvals', true, false, true, false, false),
        ('System', 'ApiKeys', true, true, true, true, false),
        ('System', 'General', true, false, true, false, false),
        ('System', 'Status', true, false, false, false, false)
)
INSERT INTO public.role_permissions (role_id, module_name, function_name, can_view, can_create, can_edit, can_delete, can_execute)
SELECT role.id, managed.module_name, managed.function_name, managed.can_view, managed.can_create, managed.can_edit, managed.can_delete, managed.can_execute
FROM public.roles AS role
CROSS JOIN managed
WHERE role.name = 'system-admin' AND role.is_system AND role.deleted_at IS NULL
ON CONFLICT (role_id, module_name, function_name)
DO UPDATE SET
    can_view = EXCLUDED.can_view,
    can_create = EXCLUDED.can_create,
    can_edit = EXCLUDED.can_edit,
    can_delete = EXCLUDED.can_delete,
    can_execute = EXCLUDED.can_execute,
    updated_at = now();

-- Which roles lost system management access, and what they had, so a system-admin can re-grant it.
INSERT INTO public.audit_logs (action, resource_type, result, summary, created_at)
SELECT
    'migration.chg513.system_management_area_permissions',
    'system',
    'success',
    jsonb_build_object(
        'change_id', 'CHG-513',
        'retired_permission', 'Menu.SystemManagement',
        'affected_roles', COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                'role_id', role.id,
                'role_name', role.name,
                'is_active', role.is_active,
                'can_view', permission.can_view,
                'can_create', permission.can_create,
                'can_edit', permission.can_edit,
                'can_delete', permission.can_delete
            ) ORDER BY role.name, role.id)
            FROM public.role_permissions AS permission
            JOIN public.roles AS role ON role.id = permission.role_id
            WHERE permission.module_name = 'Menu'
              AND permission.function_name = 'SystemManagement'
              AND role.deleted_at IS NULL
              AND NOT (role.name = 'system-admin' AND role.is_system)
              AND (permission.can_view OR permission.can_create OR permission.can_edit OR permission.can_delete)
        ), '[]'::jsonb)
    ),
    now();
