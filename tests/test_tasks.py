import pytest

from session_recovery.registry import Registry
from session_recovery.tasks import parse_resume, reconcile

SID = "00000000-0000-4000-8000-000000000001"


def test_commands_are_parsed_as_data_without_execution(tmp_path):
    assert parse_resume(f"cd ~ && codex resume {SID}") == [("codex", SID)]
    assert parse_resume(f"cd /workspace && claude --resume {SID}") == [("claude", SID)]
    assert parse_resume(f"pi --session /sessions/2026_{SID}.jsonl") == [("pi", SID)]
    for command in [
        f"codex resume {SID}; touch /tmp/unwanted",
        f"codex resume $(echo {SID})",
        f"echo codex resume {SID}",
    ]:
        with pytest.raises(ValueError):
            parse_resume(command)


def test_deleted_or_missing_task_does_not_release(tmp_path):
    r = Registry(tmp_path / "r.json")
    key = f"machine/codex/{SID}"
    r.observe(key, 0)
    reconcile(r, [{"id": "task", "status": "Completed", "agent_sessions": f"codex resume {SID}"}])
    reconcile(r, [])
    assert r.sessions[key]["tasks"]["task"]["released_at"] is None
    reconcile(
        r, [{"id": "task", "status": "Completed", "deleted_at": "date", "agent_sessions": ""}]
    )
    assert r.sessions[key]["tasks"]["task"]["released_at"] is None


def test_pagination_follows_cursor_even_for_short_pages(tmp_path, monkeypatch):
    import httpx

    from session_recovery import tasks
    from session_recovery.config import Config

    mark = "2026-12-01T00:00:00.000Z"
    marks = {
        "tables": {"tasks": mark},
        "at_mark": {"tasks": 2},
        "pull_batch": {"items": 1, "rows": 200},
    }
    a, b = {"id": "a", "hub_at": mark}, {"id": "b", "hub_at": mark}
    replies = iter(
        [
            marks,
            {"batch": [{"rows": [a], "next_cursor": "a"}]},
            {"batch": [{"rows": [b], "next_cursor": None}]},
            marks,
        ]
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=next(replies)))
    original = httpx.Client
    monkeypatch.setattr(tasks.httpx, "Client", lambda **kw: original(transport=transport, **kw))
    c = Config(
        machine="test",
        state_dir=tmp_path / "state",
        repository="local",
        tasks_url="https://example.test",
        tasks_token_command=["/usr/bin/printf", "test-credential"],
    )
    assert tasks.read_tasks(c) == [a, b]
    assert tasks.read_tasks(c) == [a, b]
    with pytest.raises(StopIteration):
        next(replies)


def test_completed_task_updated_after_release_is_protected_again(tmp_path):
    r = Registry(tmp_path / "r.json")
    key = f"host/codex/{SID}"
    r.observe(key, 0)
    r.link(key, "task", "Completed")
    r.release(key, "task", 1)
    reconcile(
        r,
        [
            {
                "id": "task",
                "status": "Completed",
                "hub_at": "2026-12-01T00:00:00.000Z",
                "agent_sessions": f"codex resume {SID}",
            }
        ],
    )
    assert r.sessions[key]["tasks"]["task"]["released_at"] is None


def test_legacy_labels_and_human_annotations_preserve_task_protection():
    assert parse_resume(f"Agent: cd /workspace && codex resume {SID} (workstation)") == [
        ("codex", SID)
    ]
    assert parse_resume(f"Privacy review: cd /workspace && claude --resume {SID}") == [
        ("claude", SID)
    ]
    assert parse_resume("https://example.test/cloud-conversation") == []
    assert parse_resume("claude --resume abcdefghijklmnopqrstuv") == [
        ("claude", "abcdefghijklmnopqrstuv")
    ]
