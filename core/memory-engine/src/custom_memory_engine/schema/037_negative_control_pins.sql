-- Preserve the same tenant-bound, append-only provenance for independently evaluated negative controls.
ALTER TABLE verification_artifact DROP CONSTRAINT verification_artifact_role_check;
ALTER TABLE verification_artifact ADD CONSTRAINT verification_artifact_role_check
  CHECK (role IN ('support', 'held_out', 'negative_control'));
