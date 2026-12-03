from datetime import UTC, datetime

from session_recovery.registry import Registry, eligible

NOW = datetime(2026, 12, 1, tzinfo=UTC).timestamp()


def test_completed_task_still_protects_session(tmp_path):
    r = Registry(tmp_path / "registry.json")
    r.observe("host/codex/conversation", NOW - 400 * 86400)
    r.link("host/codex/conversation", "task-a", "Completed")
    r.finish("host/codex/conversation", NOW)
    r.save()
    restored = Registry(r.path)
    assert not eligible(restored.sessions["host/codex/conversation"], NOW)


def test_each_task_must_be_released_and_open_task_blocks_expiry(tmp_path):
    r = Registry(tmp_path / "state.json")
    key = "host/pi/conversation"
    r.observe(key, NOW - 400 * 86400)
    r.link(key, "task-a", "Completed")
    r.link(key, "task-b", "To Do")
    r.release(key, "task-a", NOW - 100 * 86400)
    assert not eligible(r.sessions[key], NOW)
    r.release(key, "task-b", NOW - 100 * 86400)
    assert not eligible(r.sessions[key], NOW)
    r.link(key, "task-b", "Completed")
    assert eligible(r.sessions[key], NOW)


def test_release_grace_pin_and_resumed_activity(tmp_path):
    r = Registry(tmp_path / "state.json")
    key = "host/claude/conversation"
    r.observe(key, NOW - 200 * 86400)
    r.link(key, "task", "Completed")
    r.release(key, "task", NOW - 89 * 86400)
    assert not eligible(r.sessions[key], NOW)
    r.release(key, "task", NOW - 91 * 86400)
    assert eligible(r.sessions[key], NOW)
    r.pin(key, True)
    assert not eligible(r.sessions[key], NOW)
    r.pin(key, False)
    r.observe(key, NOW)
    assert not eligible(r.sessions[key], NOW + 200 * 86400)


def test_recent_boundary_and_machine_forks(tmp_path):
    r = Registry(tmp_path / "state.json")
    r.observe("one/codex/same", NOW - 30 * 86400)
    r.observe("two/codex/same", NOW)
    assert eligible(r.sessions["one/codex/same"], NOW)
    assert not eligible(r.sessions["two/codex/same"], NOW)


def test_reopened_task_cancels_release(tmp_path):
    r = Registry(tmp_path / "state.json")
    key = "host/codex/conversation"
    r.observe(key, NOW - 400 * 86400)
    r.link(key, "task", "Completed")
    r.release(key, "task", NOW - 100 * 86400)
    r.link(key, "task", "In Progress")
    r.link(key, "task", "Completed")
    assert not eligible(r.sessions[key], NOW)
