-- CHG-586 UPLOAD586-001: the default per-file upload limit becomes 45 MB, the native PDF OCR input limit
-- (the deployment default NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB moves from 100 to 45 in the same release).
-- The system parameter must stay at or below the deployment value, so a value still at the old default of 100
-- moves with it. A value an administrator chose is kept; only its recorded default changes.
UPDATE system_parameters
   SET value = '45'::jsonb
 WHERE key = 'max_upload_size_mb' AND value = '100'::jsonb;
UPDATE system_parameters
   SET default_value = '45'::jsonb
 WHERE key = 'max_upload_size_mb' AND default_value = '100'::jsonb;
