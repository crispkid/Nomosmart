-- CHG-586 UPLOAD586-001, CHG-588 UPDEF588-001: the deployment ceiling NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB moves
-- from 100 to 45 MB (the native PDF OCR input limit), and the per-file upload limit administrators set on the
-- settings page defaults to 20 MB below it. The system parameter must stay at or below the deployment value, so a
-- value still at the old default of 100 moves to 20. A value an administrator chose is kept; only its recorded
-- default changes.
UPDATE system_parameters
   SET value = '20'::jsonb
 WHERE key = 'max_upload_size_mb' AND value = '100'::jsonb;
UPDATE system_parameters
   SET default_value = '20'::jsonb
 WHERE key = 'max_upload_size_mb' AND default_value = '100'::jsonb;
