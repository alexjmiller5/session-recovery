"""Headless reconciliation of a same-host checkpoint against local Herdr Core."""

import copy
import json
import shutil
from pathlib import Path

from .backup import core_archive_path, core_rpc, state_lock
from .intents import OWNER, intent_path, reconcile_resume
from .layout import leaves
from .registry import atomic_json
from .startup import CHECKPOINT, _plan_startup, closed_tabs, index_tabs, native_identity

LAYOUT = "herdr-app"
LOSS_REASONS = {"stopped_by_restart", "server_stop", "host_shutdown", "holder_lost"}
SHELLS = {"sh", "bash", "dash", "zsh", "fish", "ksh", "csh", "tcsh", "nu"}


def _process_lost(record, root_pid):
    reason = record.get("reason")
    foreground = record.get("foreground")
    if record.get("exit_code") is not None:
        return False
    if record["state"] == "finished":
        return reason in LOSS_REASONS and foreground is None
    if record["state"] != "live" or record.get("keep") is not True:
        return False
    pid = record.get("pid")
    if reason in LOSS_REASONS:
        return pid is None and foreground is None
    if reason is not None or type(pid) is not int or pid < 1 or pid == root_pid:
        return False
    # Core clears the loss reason after installing the replacement shell.
    argv = record.get("argv")
    shell = Path(argv[0]).name if argv else None
    return shell in SHELLS and (
        foreground is None or (foreground["pid"] == pid and foreground["name"] == shell)
    )


class Core:
    def __init__(self, config, checkpoint):
        self.config = config
        self.checkpoint = checkpoint
        self.terminals = {}
        self.pid = None

    def require_identity(self):
        status = self.call("server.status")
        expected = self.checkpoint.get("core_id")
        if not expected or expected != status["core"]["id"]:
            raise ValueError("Checkpoint has no matching local Core identity")
        pid = status["pid"]
        if type(pid) is not int or pid < 1 or self.pid not in (None, pid):
            raise ValueError("Core restarted during recovery or its process is unknown")
        self.pid = pid

    def call(self, method, **params):
        return core_rpc(self.config, method, **params)

    def inventory(self):
        result = self.call("terminal.list", all=True)
        if result.get("hidden_finished") != 0:
            raise ValueError("Complete Core terminal inventory unavailable")
        terminals = result["terminals"]
        self.terminals = {terminal["address"]: terminal for terminal in terminals}
        return terminals

    def proves_loss(self, address, *, intent=None):
        source = self.checkpoint["sessions"][address]
        record = self.terminals.get(address)
        if (
            record is None
            or type(source.get("root_pid")) is not int
            or source["root_pid"] < 1
            or not _process_lost(record, source["root_pid"])
        ):
            return False
        self.require_identity()
        current = self.call("terminal.get", terminal=address)
        labels = current["labels"]
        return (
            current["address"] == address
            and type(source.get("created_ms")) is int
            and current.get("created_ms") == source["created_ms"]
            and native_identity(labels) == (source["agent"], source["id"])
            and labels.get("session.cwd") == source["cwd"]
            and (
                intent is None
                or (labels.get(OWNER) == intent["token"] and current.get("name") == intent["name"])
            )
            and _process_lost(current, source["root_pid"])
        )

    def allows_rollover(self, source, slot, intent):
        attachment = intent.get("attachment")
        if not isinstance(attachment, dict):
            return False
        checkpoint = self.checkpoint
        owner_records = [
            terminal["address"]
            for terminal in self.terminals.values()
            if terminal.get("name") == intent["name"]
            or terminal["labels"].get(OWNER) == intent["token"]
        ]
        return (
            owner_records == [source]
            and attachment.get("core_id") == checkpoint["core_id"]
            and attachment.get("checkpoint") != checkpoint["checksum"]
            and bool(attachment.get("checkpoint"))
            and type(attachment.get("version")) is int
            and 1 <= attachment["version"] <= checkpoint["document"]["version"]
            and attachment.get("slot") == slot
            and attachment.get("terminal") == source
            and attachment.get("created_ms") == checkpoint["sessions"][source]["created_ms"]
            and attachment.get("token") == intent["token"]
            and self.proves_loss(source, intent=intent)
        )

    def launch(self, name, token, spec):
        executable = shutil.which(spec["argv"][0])
        if not executable or not Path(executable).is_absolute():
            raise ValueError("Native agent executable unavailable")
        self.require_identity()
        reply = self.call(
            "terminal.run",
            name=name,
            argv=[executable, *spec["argv"][1:]],
            cwd=spec["cwd"],
            labels={OWNER: token},
            no_parent=True,
            no_notify=True,
            keep=True,
        )
        if reply.get("template") is not None or reply.get("first_message") is not None:
            raise ValueError("Core resumed through an unexpected template")
        return reply["address"]


def _retarget(document, replacements):
    result = copy.deepcopy(document)
    for _, tab in index_tabs(result).values():
        for pane in leaves(tab["root"]):
            address = pane["content"].get("terminal")
            if address in replacements:
                pane["content"]["terminal"] = replacements[address]
    index_tabs(result)
    return result


def _slots(document):
    return {
        pane["content"]["terminal"]: [space, tab["id"], pane["id"]]
        for space, tab in index_tabs(document).values()
        for pane in leaves(tab["root"])
        if pane["content"].get("terminal") is not None
    }


def _archive(config):
    try:
        return json.loads(core_archive_path(config).read_text())
    except FileNotFoundError:
        return []


def recover_startup(config):
    """Recover a same-host checkpoint after startup has been explicitly admitted."""
    with state_lock(config):
        checkpoint = json.loads((config.state_dir / CHECKPOINT).read_text())
        core = Core(config, checkpoint)
        core.require_identity()
        current = core.call("doc.get", name=LAYOUT)

        path = config.state_dir / "resume-intents" / "attach.json"
        receipt = json.loads(path.read_text()) if path.exists() else {}
        previous = (
            receipt["terminals"] if receipt.get("checkpoint") == checkpoint["checksum"] else {}
        )
        original = _retarget(current, {target: source for source, target in previous.items()})
        if current != original and current != _retarget(original, previous):
            raise ValueError("Core startup layout was partially attached or changed")
        plan = _plan_startup(config, checkpoint, original, _archive(config))

        planned_slots = _slots(original)
        current_slots = _slots(current)
        replacements = {}
        acknowledgments = []
        for tab in plan["tabs"]:
            for source, spec in tab["records"].items():
                slot = planned_slots[source]
                outcome = reconcile_resume(
                    config,
                    source,
                    spec,
                    core,
                    rollover=lambda intent, source=source, slot=slot: core.allows_rollover(
                        source, slot, intent
                    ),
                )
                if outcome["state"] != "owned":
                    continue
                target = outcome["terminal"]
                replacements[source] = target
                if current_slots.get(source) != slot:
                    continue
                intent_file = intent_path(config, spec)
                intent = json.loads(intent_file.read_text())
                record = core.terminals[target]
                created = record.get("created_ms")
                if type(created) is not int or created < 1:
                    raise ValueError("Core attachment terminal has no creation identity")
                acknowledgments.append(
                    (
                        intent_file,
                        intent,
                        {
                            "checkpoint": checkpoint["checksum"],
                            "core_id": checkpoint["core_id"],
                            "created_ms": created,
                            "slot": slot,
                            "terminal": target,
                            "token": intent["token"],
                        },
                    )
                )

        if any(replacements.get(source) != target for source, target in previous.items()):
            raise ValueError("Core attachment needs reconciliation")
        updated = _retarget(original, replacements)
        if updated == current:
            core.require_identity()
            return {"version": current["version"], "terminals": replacements}

        if closed_tabs(_archive(config)) & {tab["tab"] for tab in plan["tabs"]}:
            raise ValueError("Saved Core tab was closed")
        atomic_json(
            path, {"checkpoint": checkpoint["checksum"], "terminals": replacements}, durable=True
        )
        core.require_identity()
        reply = core.call(
            "doc.set", name=LAYOUT, version=current["version"], value=updated["value"]
        )
        version = reply.get("version")
        if type(version) is not int or version != current["version"] + 1:
            raise ValueError("Core did not acknowledge the layout version")
        core.require_identity()
        for intent_file, intent, attachment in acknowledgments:
            atomic_json(
                intent_file,
                {**intent, "attachment": {**attachment, "version": version}},
                durable=True,
            )
        return {"version": version, "terminals": replacements}
