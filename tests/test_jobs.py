from app import jobs as job_service


def setup_function():
    with job_service.jobs_lock:
        job_service.jobs.clear()


def teardown_function():
    with job_service.jobs_lock:
        job_service.jobs.clear()


def test_create_job_returns_detached_snapshot(tmp_path):
    created = job_service.create_job("file", "track.wav", "mp3", tmp_path)

    created["status"] = "changed outside the service"
    created["warnings"].append("external mutation")

    stored = job_service.get_job(created["id"])
    assert stored["status"] == "queued"
    assert stored["warnings"] == []
    assert stored["output_dir"] == str(tmp_path)


def test_public_jobs_returns_newest_first_detached_snapshots(tmp_path):
    older = job_service.create_job("file", "older.wav", "wav", tmp_path)
    newer = job_service.create_job("file", "newer.wav", "wav", tmp_path)
    job_service.update_job(older["id"], created_at=1)
    job_service.update_job(newer["id"], created_at=2)

    public = job_service.public_jobs()
    public[0]["warnings"].append("external mutation")

    assert [job["id"] for job in public] == [newer["id"], older["id"]]
    assert job_service.get_job(newer["id"])["warnings"] == []


def test_add_warning_preserves_existing_warnings(tmp_path):
    job = job_service.create_job("file", "track.wav", "mp3", tmp_path)
    job_service.update_job(job["id"], warnings=["first"])

    updated = job_service.add_warning(job["id"], "second")

    assert updated["warnings"] == ["first", "second"]
    assert job_service.get_job(job["id"])["warnings"] == ["first", "second"]


def test_run_sync_uses_shared_lifecycle(tmp_path, monkeypatch):
    output_dir = tmp_path / "out"

    def fake_process(job_id):
        job_service.update_job(job_id, status="finished", progress="Done")

    monkeypatch.setattr(job_service, "process_job", fake_process)

    result = job_service.run_sync("file", "track.wav", "mp3", output_dir)

    assert output_dir.is_dir()
    assert result["status"] == "finished"
    assert result["input_value"] == "track.wav"


def test_enqueue_submits_registered_job(tmp_path, monkeypatch):
    submissions = []

    class FakeExecutor:
        def submit(self, function, job_id):
            submissions.append((function, job_id))

    monkeypatch.setattr(job_service, "executor", FakeExecutor())

    result = job_service.enqueue("url", "https://example.com/track", "mp3", tmp_path)

    assert result["status"] == "queued"
    assert submissions == [(job_service.process_job, result["id"])]
