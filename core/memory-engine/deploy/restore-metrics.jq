# Input: scripts/rehearse_restore.py --json. Do not publish on a partial or failed drill.
if .post_restore_migration_state == "applied" and .post_restore_deleted_count == 0
   and .post_restore_kept_count == 1 and .post_restore_digest_verified == true
   and .pre_restore_resurrected_count == 1 and .replayed_resurrected_count == 0
   and .worker_blocked_re_extraction == true and .marked_turn_erased_by_replay == true
   and .scan_leaks_before_replay > 0 and .scan_leaks_after_replay == 0
   and .scan_measured_channels_after_replay > 0
then "cme_restore_last_success_timestamp_seconds \(now | floor)"
else error("restore_rehearsal_failed") end
