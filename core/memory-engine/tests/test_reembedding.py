from custom_memory_engine.worker.reembedding import JOB_KIND, job_for


def test_backfill_job_is_pinned_to_the_target_model() -> None:
    job = job_for(user_id="alice", target_model="new-model", job_id="job-1", idempotency_key="cutover-1")
    assert job.kind == JOB_KIND
    assert job.payload == {"target_model": "new-model"}
