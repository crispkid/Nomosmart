-- CHG-567 ACCTEND567-001: record why a server session was revoked, so a session ended by disabling the account
-- reports the account state instead of a plain expiry. Nullable: sessions revoked before this migration keep NULL.
-- Adding a nullable column without a default does not rewrite the table.
ALTER TABLE auth_sessions ADD COLUMN revoke_reason varchar(32);
ALTER TABLE auth_sessions ADD CONSTRAINT auth_session_revoke_reason CHECK (revoke_reason IS NULL OR revoke_reason IN (
    'logout', 'user_disabled', 'directory_disabled', 'emergency_disabled', 'emergency_reissued',
    'auth_settings_changed', 'auth_settings_restored'));
