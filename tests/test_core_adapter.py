import copy
import json
import subprocess

import pytest
from test_capture import fixture_config, write_session
from test_startup import OTHER, SID, tab, terminal

from session_recovery.registry import Registry
from session_recovery.startup import CHECKPOINT, make_checkpoint


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    config = fixture_config(tmp_path)
    config.herdr_command = ["fixture-core", "connect"]
    sessions = [terminal(config), terminal(config, "t2", OTHER, "claude")]
    for source in sessions:
        source["created_ms"] = 100
    original = {
        "version": 3,
        "value": {
            "spaces": [
                {"id": "space1", "tabs": [tab("t1", "t2")]},
                {"id": "space2", "tabs": [{**tab("t3"), "id": "unrelated"}]},
            ],
            "other": {"selection": "unrelated"},
        },
    }
    manifests = {}
    registry = Registry(config.state_dir / "registry.json")
    for source in sessions:
        labels = source["labels"]
        agent, sid = labels["session.agent"], labels["session.id"]
        transcript = write_session(config, agent, sid)
        key = f"test/{agent}/{sid}"
        registry.observe(key, 100)
        manifests[key] = {"key": key, "source_path": str(transcript)}
    registry.save()
    checkpoint = make_checkpoint(
        config,
        {"doc.get": original, "core_id": "fixture-core"},
        [*sessions, {**terminal(config, "t3"), "labels": {}}],
        manifests,
        registry.sessions,
    )
    (config.state_dir / CHECKPOINT).write_text(json.dumps(checkpoint))
    document = copy.deepcopy(original)
    missing = {
        **sessions[0],
        "state": "live",
        "keep": True,
        "pid": None,
        "foreground": None,
        "reason": "stopped_by_restart",
    }
    terms = [missing, sessions[1]]
    calls = []
    modes = {}
    for agent in ("codex", "claude"):
        binary = tmp_path / agent
        binary.write_text("#!/bin/sh\nexit 93\n")
        binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))

    def rpc(command, *, input, **_):
        assert command == config.herdr_command
        request = json.loads(input)
        method, params = request["method"], request["params"]
        calls.append((method, params))
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        match method:
            case "server.status":
                result = {
                    "core": {"id": modes.get("core", "fixture-core")},
                    "pid": modes.get("pid", 123),
                }
            case "doc.get":
                result = copy.deepcopy(document)
            case "terminal.list":
                assert params == {"all": True}
                result = {"hidden_finished": 0, "terminals": copy.deepcopy(terms)}
            case "terminal.get":
                result = copy.deepcopy(next(t for t in terms if t["address"] == params["terminal"]))
            case "terminal.run":
                ordinal = len(mutations(calls, "terminal.run"))
                resumed = terminal(config, f"t{3 + ordinal}")
                resumed.update(created_ms=100 + ordinal, pid=80 + ordinal)
                resumed["foreground"]["pid"] = resumed["pid"]
                resumed.update(name=params["name"])
                resumed["labels"]["recovery.intent"] = params["labels"]["recovery.intent"]
                if modes.get("restart_during_launch"):
                    modes["pid"] = 124
                if modes.get("pending_registration"):
                    resumed["labels"] = {
                        k: v for k, v in resumed["labels"].items() if k == "recovery.intent"
                    }
                if not modes.get("launch_missing"):
                    terms.append(resumed)
                if modes.get("launch_lost"):
                    raise subprocess.TimeoutExpired(command, 30)
                result = resumed
            case "doc.set":
                if modes.get("before"):
                    raise subprocess.TimeoutExpired(command, 30)
                if modes.get("race"):
                    document["version"] += 1
                    document["value"]["other"]["selection"] = "concurrent edit"
                if params["version"] != document["version"]:
                    reply["error"] = {"code": -32000, "data": {"kind": "conflict"}}
                    return subprocess.CompletedProcess(command, 0, json.dumps(reply))
                document.update(version=params["version"] + 1, value=copy.deepcopy(params["value"]))
                if modes.get("after"):
                    raise subprocess.TimeoutExpired(command, 30)
                result = {"version": document["version"]}
            case _:
                pytest.fail(f"Unexpected Core operation {method}")
        return subprocess.CompletedProcess(command, 0, json.dumps({**reply, "result": result}))

    monkeypatch.setattr(subprocess, "run", rpc)
    return config, original, document, terms, calls, modes


def startup(config):
    from session_recovery.core_recovery import recover_startup

    return recover_startup(config)


def mutations(calls, method):
    return [params for name, params in calls if name == method]


@pytest.mark.parametrize("cut", [None, "launch_lost", "before", "after", "race"])
def test_core_resume_never_relaunches_or_rewrites_an_attached_session(runtime, cut):
    config, original, document, _, calls, modes = runtime
    if cut:
        modes[cut] = True
        with pytest.raises((ValueError, subprocess.TimeoutExpired)):
            startup(config)
        modes.clear()
    if cut == "race":
        assert document["value"]["other"]["selection"] == "concurrent edit"
        assert document["value"]["spaces"] == original["value"]["spaces"]

    receipt = startup(config)
    attached = copy.deepcopy(document)
    assert receipt["terminals"] == {"t1": "t4"}
    assert startup(config)["terminals"] == {"t1": "t4"}
    assert document == attached
    expected = copy.deepcopy(original["value"])
    expected["spaces"][0]["tabs"][0]["root"]["children"][0]["content"]["terminal"] = "t4"
    if cut == "race":
        expected["other"]["selection"] = "concurrent edit"
    assert document["value"] == expected
    (launch,) = mutations(calls, "terminal.run")
    assert launch["argv"][0] == str(config.home.parent / "codex")
    assert launch["argv"][1:] == ["resume", SID]
    assert (
        "line" not in launch and "env" not in launch and launch["no_parent"] and launch["no_notify"]
    )
    assert set(launch["labels"]) == {"recovery.intent"}
    assert len(mutations(calls, "doc.set")) == (2 if cut in {"race", "before"} else 1)


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "shell",
        "same-root",
        "clean-stop",
        "wrong-core",
        "reused",
        "cwd",
    ],
)
def test_core_resume_requires_loss_of_the_exact_checkpoint_process(runtime, change):
    config, original, document, terms, calls, modes = runtime
    source = terms[0]
    match change:
        case "missing":
            terms.remove(source)
        case "shell":
            source.update(reason=None, pid=43, foreground={"name": "sh", "pid": 43})
        case "same-root":
            source.update(reason=None, pid=42, argv=["/bin/sh", "-l"])
        case "clean-stop":
            source.update(state="finished", reason="exited", exit_code=0)
        case "wrong-core":
            modes["core"] = "different-core"
        case "reused":
            source["created_ms"] += 1
        case "cwd":
            source["labels"]["session.cwd"] = "/different"
    with pytest.raises(ValueError):
        startup(config)
    assert not mutations(calls, "terminal.run")
    assert not mutations(calls, "doc.set")
    assert document == original


def test_core_never_replays_launch_without_its_exact_owned_terminal(runtime):
    config, original, document, _, calls, modes = runtime
    modes.update(launch_lost=True, launch_missing=True)
    with pytest.raises(subprocess.TimeoutExpired):
        startup(config)
    modes.clear()
    with pytest.raises(ValueError, match="reconciliation"):
        startup(config)
    assert len(mutations(calls, "terminal.run")) == 1
    assert document == original


def test_core_does_not_attach_terminal_already_placed_elsewhere(runtime):
    config, _, document, _, calls, modes = runtime
    modes["before"] = True
    with pytest.raises(subprocess.TimeoutExpired):
        startup(config)
    modes.clear()
    document["version"] += 1
    document["value"]["spaces"][1]["tabs"][0]["root"]["content"]["terminal"] = "t4"
    before = copy.deepcopy(document)
    with pytest.raises(ValueError, match="placement"):
        startup(config)
    assert mutations(calls, "doc.set")[0]["version"] == 3
    assert len(mutations(calls, "doc.set")) == 1
    assert document == before


def test_core_rechecks_its_process_before_writing_the_layout(runtime):
    config, original, document, _, calls, modes = runtime
    modes["restart_during_launch"] = True
    with pytest.raises(ValueError, match="restarted"):
        startup(config)
    assert document == original
    assert not mutations(calls, "doc.set")


def test_core_waits_for_exact_native_registration_without_relaunching(runtime):
    config, original, document, terms, calls, modes = runtime
    modes["pending_registration"] = True
    with pytest.raises(ValueError, match="reconciliation"):
        startup(config)
    assert document == original
    assert not mutations(calls, "doc.set")

    resumed = terms[-1]
    resumed["labels"].update(terminal(config)["labels"])
    assert startup(config)["terminals"] == {"t1": "t4"}
    assert len(mutations(calls, "terminal.run")) == 1


def test_core_keeps_a_concurrently_closed_tab_unmodified(runtime):
    config, original, document, _, calls, modes = runtime
    modes["before"] = True
    with pytest.raises(subprocess.TimeoutExpired):
        startup(config)
    archive = config.home / ".local/state/herdr-native/archive.json"
    archive.parent.mkdir(parents=True)
    archive.write_text('[{"original_tab": "tab1"}]')
    modes.clear()
    with pytest.raises(ValueError, match="closed"):
        startup(config)
    assert document == original
    assert len(mutations(calls, "terminal.run")) == 1
    assert len(mutations(calls, "doc.set")) == 1


def test_core_accepts_a_settled_kept_shell_with_a_different_root_pid(runtime):
    config, _, _, terms, calls, _ = runtime
    terms[0].update(reason=None, pid=70, argv=["/bin/sh", "-l"])
    assert startup(config)["terminals"] == {"t1": "t4"}
    assert len(mutations(calls, "terminal.run")) == 1


def test_core_preserves_an_exact_live_identity_in_a_kept_shell(runtime):
    config, original, document, terms, calls, _ = runtime
    terms[0].update(
        reason=None,
        pid=70,
        argv=["/bin/sh", "-l"],
        foreground={"name": "codex", "pid": 71},
    )
    assert startup(config)["terminals"] == {}
    assert document == original
    assert not mutations(calls, "terminal.run")
    assert not mutations(calls, "doc.set")


def test_core_respects_the_native_close_archive_override(runtime, monkeypatch):
    config, original, document, _, calls, _ = runtime
    archive = config.home.parent / "native-state" / "archive.json"
    archive.parent.mkdir()
    archive.write_text('[{"original_tab": "tab1"}]')
    monkeypatch.setenv("HOME", str(config.home))
    monkeypatch.setenv("HERDR_NATIVE_STATE_DIR", str(archive.parent))
    with pytest.raises(ValueError, match="closed"):
        startup(config)
    assert document == original
    assert not mutations(calls, "terminal.run")
    assert not mutations(calls, "doc.set")


def next_loss(runtime, *, checkpoint_version=None):
    config, _, layout, terms, _, modes = runtime
    path = config.state_dir / CHECKPOINT
    prior = json.loads(path.read_text())
    terms[0].update(state="finished", foreground=None)
    owned = terms[2]
    registry = Registry(config.state_dir / "registry.json")
    manifests = {}
    for record in prior["sessions"].values():
        key = f"{config.machine}/{record['agent']}/{record['id']}"
        manifests[key] = {"key": key, "source_path": record["transcript"]}
    unrelated = {**terms[1], "address": "t3", "labels": {}}
    captured = {**layout, "version": checkpoint_version or layout["version"]}
    fresh = make_checkpoint(
        config,
        {"doc.get": captured, "core_id": "fixture-core"},
        [*terms, unrelated],
        manifests,
        registry.sessions,
    )
    assert fresh and fresh["checksum"] != prior["checksum"]
    assert set(fresh["sessions"]) == {"t2", "t4"}
    path.write_text(json.dumps(fresh))
    owned.update(state="live", keep=True, reason="stopped_by_restart", pid=None, foreground=None)
    modes["pid"] = 125


def test_rollover_preserves_completed_attempt_and_launches_once_per_loss(runtime):
    config, _, layout, _, calls, _ = runtime
    assert startup(config)["terminals"] == {"t1": "t4"}
    next_loss(runtime)
    assert startup(config)["terminals"] == {"t4": "t5"}
    assert startup(config)["terminals"] == {"t4": "t5"}
    assert layout["version"] == 5
    assert len(mutations(calls, "terminal.run")) == 2
    assert len(mutations(calls, "doc.set")) == 2
    (path,) = (config.state_dir / "resume-intents").glob("[0-9a-f]" * 64 + ".json")
    current = json.loads(path.read_text())
    assert current["terminal"] == "t5"
    (previous,) = current["previous"]
    assert previous["terminal"] == "t4"
    assert previous["attachment"]["version"] == 4


@pytest.mark.parametrize(
    "issue", ["lost-ack", "stale-cas", "old-checkpoint", "legacy", "owner", "competing"]
)
def test_rollover_refuses_uncertain_or_competing_evidence(runtime, issue):
    config, _, layout, terms, calls, modes = runtime
    if issue == "lost-ack":
        modes["after"] = True
        with pytest.raises(subprocess.TimeoutExpired):
            startup(config)
        modes.clear()
        # Same-generation readback may reconcile without authorizing a later loss.
        assert startup(config)["terminals"] == {"t1": "t4"}
    elif issue == "stale-cas":
        modes["race"] = True
        with pytest.raises(ValueError, match="doc.set"):
            startup(config)
        modes.clear()
        layout["value"]["spaces"][0]["tabs"][0]["root"]["children"][0]["content"]["terminal"] = "t4"
        layout["version"] += 1
    else:
        startup(config)
    if issue == "legacy":
        (path,) = (config.state_dir / "resume-intents").glob("[0-9a-f]" * 64 + ".json")
        record = json.loads(path.read_text())
        del record["attachment"]
        path.write_text(json.dumps(record))
    next_loss(runtime, checkpoint_version=3 if issue == "old-checkpoint" else None)
    if issue == "owner":
        terms[2]["labels"]["recovery.intent"] = "unexpected-owner"
    if issue == "competing":
        terms.append(terminal(config, "t6"))
    before = copy.deepcopy(layout)
    with pytest.raises(ValueError, match="reconciliation"):
        startup(config)
    assert layout == before
    assert len(mutations(calls, "terminal.run")) == 1
    assert len(mutations(calls, "doc.set")) == 1


def test_rollover_refuses_when_acknowledgment_could_not_be_saved(runtime, monkeypatch):
    from session_recovery import core_recovery

    config, _, layout, _, calls, _ = runtime
    write = core_recovery.atomic_json

    def interrupt(path, value, **kwargs):
        if "attachment" in value:
            raise OSError("receipt persistence interrupted")
        return write(path, value, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(core_recovery, "atomic_json", interrupt)
        with pytest.raises(OSError, match="persistence interrupted"):
            startup(config)
    assert layout["version"] == 4
    next_loss(runtime)
    with pytest.raises(ValueError, match="reconciliation"):
        startup(config)
    assert len(mutations(calls, "terminal.run")) == 1
    assert len(mutations(calls, "doc.set")) == 1
