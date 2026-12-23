import pytest
from test_capture import fixture_config

from session_recovery.maintenance import maintenance


def test_pruning_is_disabled_without_explicit_configuration(tmp_path):
    c = fixture_config(tmp_path)
    with pytest.raises(ValueError, match="disabled"):
        maintenance(c, apply=True)


def test_pruning_requires_recent_restore_and_integrity_evidence(tmp_path):
    c = fixture_config(tmp_path)
    c.pruning_enabled = True
    with pytest.raises(ValueError, match="verification"):
        maintenance(c, apply=True)


def test_restic_cache_over_cap_is_cleared(tmp_path):
    from session_recovery.backup import trim_restic_cache

    c = fixture_config(tmp_path)
    c.restic_cache_max_bytes = 10
    pack = c.state_dir / "restic-cache/repo/data/ab/pack"
    pack.parent.mkdir(parents=True)
    pack.write_bytes(b"x" * 11)
    assert trim_restic_cache(c) == 11
    assert not (c.state_dir / "restic-cache").exists()


def test_restic_cache_under_cap_is_kept(tmp_path):
    from session_recovery.backup import trim_restic_cache

    c = fixture_config(tmp_path)
    c.restic_cache_max_bytes = 10
    pack = c.state_dir / "restic-cache/repo/data/ab/pack"
    pack.parent.mkdir(parents=True)
    pack.write_bytes(b"x" * 10)
    assert trim_restic_cache(c) == 0
    assert pack.exists()


def test_scheduled_maintenance_waits_for_running_backup(tmp_path, mocker):
    import time

    from session_recovery import maintenance as m

    c = fixture_config(tmp_path)
    c.pruning_enabled = True
    m.verification(c, "checked_at")
    m.verification(c, "restored_at")
    fresh = mocker.patch.object(m, "backup", return_value={"coverage_complete": True})
    mocker.patch.object(m, "Restic")
    mocker.patch.object(m, "check")
    assert time.time() and m.maintenance(c, apply=True) == {"pruned": True}
    fresh.assert_called_once_with(c, blocking=True)


def test_maintenance_clears_stale_locks_before_pruning(tmp_path, mocker):
    from session_recovery import maintenance as m

    c = fixture_config(tmp_path)
    c.pruning_enabled = True
    m.verification(c, "checked_at")
    m.verification(c, "restored_at")
    mocker.patch.object(m, "backup", return_value={"coverage_complete": True})
    restic = mocker.patch.object(m, "Restic")
    mocker.patch.object(m, "check")
    m.maintenance(c, apply=True)
    operations = [call.args[0][0] for call in restic.return_value.run.call_args_list]
    assert operations == ["unlock", "forget"]
