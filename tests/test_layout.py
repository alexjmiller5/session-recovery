import pytest

from session_recovery.layout import plan_layout

SID = "00000000-0000-4000-8000-000000000001"


def fixture():
    return {
        "doc.get": {
            "value": {
                "spaces": [
                    {
                        "tabs": [
                            {
                                "id": "old-tab",
                                "name": "Saved Work",
                                "root": {"id": "leaf", "content": {"terminal": "old-terminal"}},
                            }
                        ]
                    }
                ]
            }
        },
        "sessions": [
            {
                "terminal": "old-terminal",
                "labels": {"session.agent": "codex", "session.id": SID, "session.cwd": "/old/home"},
            }
        ],
    }


def test_layout_rebuilds_exact_native_identity_without_saved_shell_commands(tmp_path):
    path = tmp_path / ".codex/sessions" / (SID + ".jsonl")
    path.parent.mkdir(parents=True)
    path.write_text('{"type":"session_meta","payload":{"id":"' + SID + '"}}\n')
    document = fixture()
    document["sessions"][0]["labels"]["argv"] = "dangerous captured command"
    plan = plan_layout(document, "old-tab", tmp_path, {"/old/home": str(tmp_path)})
    assert plan["name"] == "Saved Work"
    assert plan["records"]["old-terminal"]["argv"] == ["codex", "resume", SID]
    assert plan["records"]["old-terminal"]["cwd"] == str(tmp_path)


def test_layout_refuses_missing_identity_before_creating_tabs(tmp_path):
    document = fixture()
    document["sessions"][0]["labels"]["session.id"] = "not-an-id"
    with pytest.raises(ValueError):
        plan_layout(document, "old-tab", tmp_path, {"/old/home": str(tmp_path)})


def test_valid_uuid_without_restored_transcript_cannot_create_tab(tmp_path):
    with pytest.raises(ValueError, match="Restore"):
        plan_layout(fixture(), "old-tab", tmp_path, {"/old/home": str(tmp_path)})


@pytest.mark.parametrize("alias", [False, True])
def test_layout_refuses_duplicate_codex_identity(tmp_path, alias):
    session_id = "abcdefab-cdef-4abc-8abc-0123456789ab"
    directory = tmp_path / ".codex/sessions"
    directory.mkdir(parents=True)
    (directory / (session_id + ".jsonl")).write_text("{}\n")
    document = fixture()
    document["sessions"][0]["labels"]["session.id"] = session_id
    document["sessions"].append(
        {
            "terminal": "second-terminal",
            "labels": {
                "session.agent": "codex",
                "session.id": session_id.upper() if alias else session_id,
                "session.cwd": "/old/home",
            },
        }
    )
    tab = document["doc.get"]["value"]["spaces"][0]["tabs"][0]
    tab["root"] = {
        "type": "row",
        "children": [tab["root"], {"content": {"terminal": "second-terminal"}}],
    }
    with pytest.raises(ValueError, match="duplicate native identity"):
        plan_layout(document, "old-tab", tmp_path, {"/old/home": str(tmp_path)})


def test_native_app_returns_terminal_and_pane_is_resolved_from_inventory(tmp_path, monkeypatch):
    import json
    import subprocess

    from session_recovery.layout import reopen_layout

    path = tmp_path / ".codex/sessions" / (SID + ".jsonl")
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    replies = iter(
        [
            {"tab": "new-tab", "terminal": "new-terminal"},
            {
                "spaces": [
                    {
                        "tabs": [
                            {
                                "id": "new-tab",
                                "terminals": [{"terminal": "new-terminal", "pane": "new-pane"}],
                            }
                        ]
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(next(replies)), ""),
    )
    result = reopen_layout(
        fixture(), "old-tab", "target-space", tmp_path, {"/old/home": str(tmp_path)}
    )
    assert result["pane"] == "new-pane"


def test_split_uses_callers_installed_agent_path_and_target_directory(tmp_path, monkeypatch):
    import json
    import os
    import subprocess

    from session_recovery.layout import reopen_layout

    agent = tmp_path / "bin/codex"
    agent.parent.mkdir()
    agent.write_text("#!/bin/sh\npwd\n")
    agent.chmod(0o700)
    monkeypatch.setenv("PATH", str(agent.parent) + os.pathsep + os.environ["PATH"])
    path = tmp_path / ".codex/sessions" / (SID + ".jsonl")
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    document = fixture()
    leaf = document["doc.get"]["value"]["spaces"][0]["tabs"][0]["root"]
    second_session = "00000000-0000-4000-8000-000000000002"
    (path.parent / (second_session + ".jsonl")).write_text("{}\n")
    document["sessions"].append(
        {
            "terminal": "second-saved-terminal",
            "labels": {
                "session.agent": "codex",
                "session.id": second_session,
                "session.cwd": "/old/home",
            },
        }
    )
    document["doc.get"]["value"]["spaces"][0]["tabs"][0]["root"] = {
        "type": "row",
        "children": [leaf, {"content": {"terminal": "second-saved-terminal"}}],
    }
    calls = []
    replies = iter(
        [
            {"tab": "new-tab", "terminal": "new-terminal"},
            {
                "spaces": [
                    {
                        "tabs": [
                            {
                                "id": "new-tab",
                                "terminals": [{"terminal": "new-terminal", "pane": "new-pane"}],
                            }
                        ]
                    }
                ]
            },
            {"pane": "second-pane", "terminal": "second-terminal"},
        ]
    )
    real_run = subprocess.run

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(next(replies)), "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    reopen_layout(document, "old-tab", "target-space", tmp_path, {"/old/home": str(tmp_path)})
    launch = json.loads(calls[-1][-1])["argv"]
    result = real_run(launch, env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.strip() == str(tmp_path)
