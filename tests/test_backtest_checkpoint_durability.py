from ashare.backtest import checkpoint


def test_checkpoint_save_syncs_file_and_parent_directory(tmp_path, monkeypatch):
    calls = []
    real_fsync = checkpoint.os.fsync

    def recording_fsync(descriptor):
        calls.append(checkpoint.os.fstat(descriptor).st_mode)
        return real_fsync(descriptor)

    monkeypatch.setattr(checkpoint.os, "fsync", recording_fsync)
    target = tmp_path / "nested" / "run.checkpoint.json"

    checkpoint.BacktestCheckpointStore.save(target, {"run_id": "run-1"})

    assert checkpoint.BacktestCheckpointStore.load(target) == {"run_id": "run-1"}
    # One fsync makes the temporary file contents durable; the second makes
    # the atomic rename durable in the containing directory.
    assert len(calls) == 2
