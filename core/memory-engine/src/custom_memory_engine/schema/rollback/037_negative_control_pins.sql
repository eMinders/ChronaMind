-- Existing negative-control pins make the previous catalog incompatible. The CHECK refuses that downgrade atomically.
ALTER TABLE verification_artifact DROP CONSTRAINT verification_artifact_role_check;
ALTER TABLE verification_artifact ADD CONSTRAINT verification_artifact_role_check
  CHECK (role IN ('support', 'held_out'));
DELETE FROM _cme_schema_migrations WHERE version = 37;
