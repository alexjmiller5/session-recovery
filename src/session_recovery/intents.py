"""Reconcile one startup launch through an injected Core adapter."""

import hashlib
import json
import uuid
from pathlib import Path

from .backup import state_lock
from .registry import atomic_json
from .startup import LOCAL_TERMINAL, native_identity, native_running

RESUME_FLAGS = {"codex": "resume", "claude": "--resume", "pi": "--session"}
OWNER = "recovery.intent"


def _spec_identity(spec):
    agent, flag, target = spec["argv"]
    if RESUME_FLAGS.get(agent) != flag:
        raise ValueError("Expected an exact native resume spec")
    cwd = Path(spec["cwd"])
    if not cwd.is_absolute() or not cwd.is_dir():
        raise ValueError("Expected the established native working directory")
    if agent == "pi":
        path = Path(target)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Expected the restored Pi transcript")
        return agent, str(path.resolve())
    return agent, str(uuid.UUID(target))


def intent_path(config, spec):
    key = hashlib.sha256(json.dumps([config.machine, *_spec_identity(spec)]).encode()).hexdigest()
    return config.state_dir / "resume-intents" / f"{key}.json"


def _write_intent(path, intent):
    # Persist the intent before the adapter can issue terminal.run.
    atomic_json(path, intent, durable=True)


def _read_inventory(core):
    inventory = core.inventory()
    if not isinstance(inventory, list):
        raise TypeError("Complete Core inventory unavailable")
    addresses = set()
    for terminal in inventory:
        address = terminal["address"]
        if (
            not LOCAL_TERMINAL.fullmatch(address)
            or address in addresses
            or terminal["state"] not in {"live", "finished"}
            or not isinstance(terminal["labels"], dict)
        ):
            raise ValueError("Invalid local Core inventory")
        addresses.add(address)
    return inventory


def _competing(inventory, identity, source_terminal, lost):
    matching = []
    for terminal in inventory:
        labels = terminal["labels"]
        if terminal["state"] != "live" or labels.get("session.agent") != identity[0]:
            continue
        agent, sid = native_identity(labels)
        if (agent, str(Path(sid).resolve()) if agent == "pi" else sid) != identity:
            continue
        if terminal["address"] == source_terminal and lost and not native_running(terminal, agent):
            continue
        matching.append(terminal)
    return matching


def _adopt(inventory, matches, intent, spec):
    name, token = intent["name"], intent["token"]
    candidates = [t for t in inventory if t.get("name") == name or t["labels"].get(OWNER) == token]
    if len(candidates) != 1 or len(matches) != 1 or candidates[0] is not matches[0]:
        raise ValueError("Core launch outcome needs reconciliation")
    record = candidates[0]
    if (
        intent.get("conflict")
        or record["address"] != intent.get("terminal", record["address"])
        or record.get("name") != name
        or record["labels"].get(OWNER) != token
        or record["labels"].get("session.cwd") != spec["cwd"]
        or not native_running(record, spec["argv"][0])
    ):
        raise ValueError("Core launch ownership or registration does not match")
    return record["address"]


def resume_once(config, source_terminal, spec, core):
    """Use a validated startup spec under the collector lock.

    The caller must admit startup, revalidate the source layout, and provide an
    authoritative local Core adapter. A missing response or terminal never
    implies a failed launch.
    """
    with state_lock(config):
        return reconcile_resume(config, source_terminal, spec, core)


def reconcile_resume(config, source_terminal, spec, core, *, rollover=None):
    """Reconcile an exact identity while the caller holds the state lock."""
    identity = _spec_identity(spec)
    if not LOCAL_TERMINAL.fullmatch(source_terminal):
        raise ValueError("Expected a local source terminal")
    path = intent_path(config, spec)
    inventory = _read_inventory(core)
    lost = core.proves_loss(source_terminal) is True
    matches = _competing(inventory, identity, source_terminal, lost)
    intent = json.loads(path.read_text()) if path.exists() else None
    previous = []
    if intent is not None and (intent["source"] != source_terminal or intent["spec"] != spec):
        if (
            intent.get("conflict")
            or intent["spec"] != spec
            or intent.get("terminal") != source_terminal
            or not lost
            or matches
            or rollover is None
            or not rollover(intent)
        ):
            raise ValueError("Prior Core intent needs reconciliation")
        previous = intent.get("previous", []) + [
            {key: value for key, value in intent.items() if key != "previous"}
        ]
        intent = None

    if intent is not None:
        address = _adopt(inventory, matches, intent, spec)
    else:
        if matches:
            if len(matches) != 1 or not native_running(matches[0], identity[0]):
                raise ValueError("Native startup identity is ambiguous")
            return {"state": "existing", "terminal": matches[0]["address"]}
        if not lost:
            raise ValueError("Core did not prove loss of the original native process")
        token = uuid.uuid4().hex
        intent = {
            "source": source_terminal,
            "spec": spec,
            "token": token,
            "name": "resume-" + token[:25],
        }
        if previous:
            intent["previous"] = previous
        _write_intent(path, intent)
        ack = core.launch(intent["name"], token, spec)
        if not isinstance(ack, str) or not LOCAL_TERMINAL.fullmatch(ack):
            _write_intent(path, {**intent, "conflict": True})
            raise ValueError("Core launch acknowledgment does not identify a local terminal")
        intent["terminal"] = ack
        _write_intent(path, intent)
        inventory = _read_inventory(core)
        matches = _competing(inventory, identity, source_terminal, lost)
        address = _adopt(inventory, matches, intent, spec)
    if "terminal" not in intent:
        _write_intent(path, {**intent, "terminal": address})
    return {"state": "owned", "terminal": address}
