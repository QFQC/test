from ashare.backtest import run_registry


def test_registry_atomic_json_syncs_file_and_parent_directory(tmp_path, monkeypatch):
    calls = []
    real_fsync = run_registry.os.fsync

    def recording_fsync(descriptor):
        calls.append(run_registry.os.fstat(descriptor).st_mode)
        return real_fsync(descriptor)

    monkeypatch.setattr(run_registry.os, "fsync", recording_fsync)
    target = tmp_path / "nested" / "run.json"

    run_registry._atomic_json(target, {"run_id": "run-1", "status": "running"})

    assert run_registry._read_json(target) == {
        "run_id": "run-1",
        "status": "running",
    }
    assert len(calls) == 2
