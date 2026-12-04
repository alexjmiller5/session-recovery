import copy
import json
import subprocess
import types

import pytest
import test_backup
from test_capture import fixture_config, write_session

from session_recovery.backup import backup
from session_recovery.registry import Registry
from session_recovery.restic import Restic

restic_fixture = test_backup.configured

SID = "00000000-0000-4000-8000-0000000000ab"
OTHER = "00000000-0000-4000-8000-000000000002"


@pytest.fixture
def synthetic_backup(tmp_path, monkeypatch):
    config = fixture_config(tmp_path)
    tasks = tmp_path / "tasks.json"
    tasks.write_text("[]")
    config.tasks_command = ["/bin/cat", str(tasks)]
    publications = []

    def run(_restic, args, *, cwd):
        assert args[0] == "backup"
        publications.append(cwd)
        return json.dumps({"message_type": "summary", "snapshot_id": str(len(publications))})

    monkeypatch.setattr(Restic, "run", run)
    monkeypatch.setattr(Restic, "snapshots", lambda _restic: [])
    return config, tasks


def terminal(config, address="t1", sid=SID, agent="codex"):
    return {
        "address": address,
        "state": "live",
        "created_ms": 100,
        "pid": 42,
        "reason": None,
        "labels": {
            "session.agent": agent,
            "session.id": sid,
            "session.cwd": str(config.home),
        },
        "foreground": {"name": agent, "pid": 42, "argv": ["old command"]},
    }


def tab(*addresses):
    children = [{"id": "pane" + address, "content": {"terminal": address}} for address in addresses]
    return {
        "id": "tab1",
        "name": "Saved Work",
        "root": children[0]
        if len(children) == 1
        else {
            "id": "split1",
            "type": "row",
            "children": children + [{"id": "pseudo", "content": {"type": "browser"}}],
        },
    }


def core(config, monkeypatch, tabs, terminals, version=3):
    document = {"version": version, "value": {"spaces": [{"id": "space1", "tabs": tabs}]}}
    config.herdr_command = ["fake-core"]

    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv != ["fake-core"]:
            return real_run(argv, **kwargs)
        request = json.loads(kwargs["input"])
        if request["method"] == "doc.get":
            value = document
        elif request["method"] == "server.status":
            value = {"core": {"id": "fixture-core"}}
        else:
            assert request["method"] == "terminal.list"
            value = {"terminals": terminals, "hidden_finished": 0}
        return types.SimpleNamespace(stdout=json.dumps({"id": request["id"], "result": value}))

    monkeypatch.setattr(subprocess, "run", run)
    return document


def test_committed_checkpoint_keeps_live_split_and_excludes_finished_closed_and_pseudo(
    restic_fixture, tmp_path, monkeypatch
):
    from session_recovery.startup import CHECKPOINT, plan_startup

    config, _ = restic_fixture
    write_session(config, sid=SID)
    write_session(config, "claude", OTHER)
    finished = {
        **terminal(config, "t3", "00000000-0000-4000-8000-000000000003"),
        "state": "finished",
    }
    closed = terminal(config, "t4", "00000000-0000-4000-8000-000000000004")
    finished_record = terminal(config, "t5", "00000000-0000-4000-8000-000000000005")
    source = write_session(config, sid=finished_record["labels"]["session.id"])
    pi = write_session(config, "pi", "00000000-0000-4000-8000-000000000006")
    pi_record = terminal(config, "t6", str(pi), "pi")
    pi_record["labels"]["session.file"] = str(pi)
    saved_tab = tab("t1", "t2", "t3", "t5", "t6")
    outer = saved_tab["root"]["children"]
    codex, claude, stopped, done, pi_pane, pseudo = outer
    nested = {"id": "nested", "type": "column", "children": [claude, pi_pane]}
    saved_tab["root"]["children"] = [codex, nested, stopped, done, pseudo]
    registry = Registry(config.state_dir / "registry.json")
    key = "test/codex/" + source.stem
    registry.observe(key, source.stat().st_mtime)
    registry.finish(key, 42)
    registry.save()
    codex_record = terminal(config)
    cwd = config.home.parent / "other-root"
    cwd.mkdir()
    codex_record["labels"]["session.cwd"] = str(cwd)
    current = core(
        config,
        monkeypatch,
        [saved_tab],
        [
            codex_record,
            terminal(config, "t2", OTHER, "claude"),
            finished,
            closed,
            finished_record,
            pi_record,
        ],
    )
    status = backup(config)
    checkpoint = json.loads((config.state_dir / CHECKPOINT).read_text())
    target = tmp_path / "staged"
    Restic(config).run(["restore", status["snapshot_id"], "--target", str(target)])
    assert json.loads((target / CHECKPOINT).read_text()) == checkpoint
    assert "old command" not in json.dumps(checkpoint)

    current = {**current, "version": 4}
    plan = plan_startup(config, current, archive=[])
    assert plan["version"] == 4
    assert len(plan["tabs"]) == 1
    result = plan["tabs"][0]
    assert (result["space"], result["tab"], result["name"]) == ("space1", "tab1", "Saved Work")
    assert result["tree"]["id"] == "split1"
    assert [child["id"] for child in result["tree"]["children"]] == ["panet1", "nested"]
    nested = result["tree"]["children"][1]
    assert nested["type"] == "column"
    assert [child["id"] for child in nested["children"]] == ["panet2", "panet6"]
    assert result["records"] == {
        "t1": {"argv": ["codex", "resume", SID], "cwd": str(cwd)},
        "t2": {"argv": ["claude", "--resume", OTHER], "cwd": str(config.home)},
        "t6": {"argv": ["pi", "--session", str(pi)], "cwd": str(config.home)},
    }


@pytest.mark.parametrize(
    "bad",
    [
        "empty",
        "shell",
        "unversioned",
        "duplicate",
        "coverage",
        "race",
        "restic",
        "missing-transcript",
    ],
)
def test_inappropriate_capture_cannot_replace_checkpoint(synthetic_backup, monkeypatch, bad):
    from session_recovery.startup import CHECKPOINT

    config, tasks = synthetic_backup
    write_session(config, sid=SID)
    core(config, monkeypatch, [tab("t1")], [terminal(config)])
    original = backup(config)
    path = config.state_dir / CHECKPOINT
    before = path.read_bytes()

    match bad:
        case "empty":
            core(config, monkeypatch, [], [])
        case "shell":
            record = terminal(config)
            record["foreground"] = {"name": "zsh", "pid": 43}
            core(config, monkeypatch, [tab("t1")], [record])
        case "unversioned":
            core(config, monkeypatch, [tab("t1")], [terminal(config)], version=None)
        case "duplicate":
            core(
                config,
                monkeypatch,
                [tab("t1")],
                [terminal(config), terminal(config, "t2", SID.upper())],
            )
        case "missing-transcript":
            next(config.home.glob(".codex/sessions/*/*.jsonl")).unlink()
        case "coverage":
            tasks.write_text("not valid JSON")
        case "restic":
            run_restic = Restic.run

            def fail_backup(self, args, **kwargs):
                if args[0] == "backup":
                    raise OSError("interrupted upload")
                return run_restic(self, args, **kwargs)

            core(config, monkeypatch, [tab("t1")], [terminal(config)], version=4)
            monkeypatch.setattr(Restic, "run", fail_backup)
            with pytest.raises(OSError, match="interrupted upload"):
                backup(config)
            assert path.read_bytes() == before
            return
        case "race":
            current = core(config, monkeypatch, [tab("t1")], [terminal(config)])
            run = subprocess.run

            def change(*args, **kwargs):
                result = run(*args, **kwargs)
                if (
                    args[0] == ["fake-core"]
                    and json.loads(kwargs["input"])["method"] == "terminal.list"
                ):
                    current["version"] += 1
                return result

            monkeypatch.setattr(subprocess, "run", change)
    assert backup(config)["snapshot_id"] != original["snapshot_id"]
    assert path.read_bytes() == before
    assert not (config.state_dir / "snapshot" / CHECKPOINT).exists()


@pytest.mark.parametrize(
    "bad", ["legacy", "empty", "wrong-host", "stale", "removed", "closed", "finished", "altered"]
)
def test_startup_refuses_invalid_or_superseded_checkpoint(synthetic_backup, monkeypatch, bad):
    from session_recovery.startup import CHECKPOINT, plan_startup

    config, _ = synthetic_backup
    write_session(config, sid=SID)
    current = core(config, monkeypatch, [tab("t1")], [terminal(config)])
    backup(config)
    checkpoint = json.loads((config.state_dir / CHECKPOINT).read_text())
    current = copy.deepcopy(current)
    archive = []
    match bad:
        case "legacy":
            checkpoint = json.loads((config.state_dir / "snapshot/herdr.json").read_text())
        case "empty":
            del checkpoint["sessions"]
        case "altered":
            checkpoint["sessions"]["t1"]["cwd"] = str(config.home / ".codex")
        case "wrong-host":
            checkpoint["machine"] = "other"
        case "stale":
            current["version"] -= 1
        case "removed":
            current["value"]["spaces"][0]["tabs"] = []
        case "closed":
            archive = [{"original_tab": "tab1"}]
        case "finished":
            registry = Registry(config.state_dir / "registry.json")
            registry.finish("test/codex/" + SID, 100)
            registry.save()
    (config.state_dir / CHECKPOINT).write_text(json.dumps(checkpoint))
    with pytest.raises(ValueError):
        plan_startup(config, current, archive=archive)


class MockCore:
    def __init__(self, config):
        self.config = config
        self.terminals = []
        self.calls = []
        self.mode = "ack"
        self.lost = True

    def inventory(self):
        return self.terminals

    def proves_loss(self, address):
        return self.lost and address == "t1"

    def launch(self, name, token, spec):
        assert list((self.config.state_dir / "resume-intents").glob("*.json"))
        self.calls.append((name, token, spec))
        record = terminal(self.config, "t2")
        record["name"] = name
        record["labels"]["recovery.intent"] = token
        if self.mode != "missing":
            self.terminals.append(record)
        if self.mode in {"missing", "interrupted"}:
            raise TimeoutError("lost response")
        return "t9" if self.mode == "wrong-address" else "t2"


@pytest.mark.parametrize("mode", ["ack", "interrupted"])
def test_resume_once_adopts_exact_identity_after_ack_or_interruption(tmp_path, mode):
    from session_recovery.intents import resume_once

    config = fixture_config(tmp_path)
    write_session(config, sid=SID)
    spec = {"argv": ["codex", "resume", SID], "cwd": str(config.home)}
    runtime = MockCore(config)
    runtime.mode = mode

    if mode == "interrupted":
        with pytest.raises(TimeoutError):
            resume_once(config, "t1", spec, runtime)
    assert resume_once(config, "t1", spec, runtime) == {"state": "owned", "terminal": "t2"}
    assert resume_once(config, "t1", spec, runtime) == {"state": "owned", "terminal": "t2"}
    assert len(runtime.calls) == 1


@pytest.mark.parametrize(
    "fault", ["missing", "wrong-address", "wrong-owner", "wrong-session", "wrong-cwd"]
)
def test_resume_once_never_replays_uncertain_or_conflicting_launch(tmp_path, fault):
    from session_recovery.intents import resume_once

    config = fixture_config(tmp_path)
    write_session(config, sid=SID)
    spec = {"argv": ["codex", "resume", SID], "cwd": str(config.home)}
    runtime = MockCore(config)
    runtime.mode = fault if fault in {"missing", "wrong-address"} else "interrupted"
    with pytest.raises((TimeoutError, ValueError)):
        resume_once(config, "t1", spec, runtime)
    if fault == "wrong-owner":
        runtime.terminals[0]["labels"]["recovery.intent"] = "someone-else"
    elif fault == "wrong-session":
        runtime.terminals[0]["labels"]["session.id"] = OTHER
    elif fault == "wrong-cwd":
        runtime.terminals[0]["labels"]["session.cwd"] = "/different"
    for _ in range(2):
        with pytest.raises(ValueError):
            resume_once(config, "t1", spec, runtime)
    assert len(runtime.calls) == 1


def test_resume_once_preserves_external_match_and_requires_proof_of_loss(tmp_path):
    from session_recovery.intents import resume_once

    config = fixture_config(tmp_path)
    write_session(config, sid=SID)
    spec = {"argv": ["codex", "resume", SID], "cwd": str(config.home)}
    runtime = MockCore(config)
    runtime.terminals.append(terminal(config, "t3"))
    assert resume_once(config, "t1", spec, runtime) == {"state": "existing", "terminal": "t3"}
    runtime.terminals.clear()
    runtime.lost = False
    with pytest.raises(ValueError, match="loss"):
        resume_once(config, "t1", spec, runtime)
    assert runtime.calls == []


def test_persisted_finish_survives_later_transcript_activity(tmp_path):
    registry = Registry(tmp_path / "registry.json")
    key = "test/codex/" + SID
    registry.observe(key, 100)
    registry.finish(key, 110)
    registry.observe(key, 120)
    registry.save()
    assert Registry(registry.path).sessions[key]["recovery_finished_at"] == 110


def test_malformed_split_cannot_silently_drop_a_pane():
    from session_recovery.startup import index_tabs

    malformed = tab("t1", "t2")
    malformed["root"]["children"][1] = {"id": "missing-content"}
    document = {"version": 3, "value": {"spaces": [{"id": "space1", "tabs": [malformed]}]}}
    with pytest.raises(ValueError, match="layout"):
        index_tabs(document)
