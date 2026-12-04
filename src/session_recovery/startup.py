"""Checkpoint eligibility and same-host Core startup planning."""

import hashlib
import json
import re
import uuid
from pathlib import Path

from .layout import leaves, plan_layout
from .registry import Registry
from .tasks import UUID

CHECKPOINT = "herdr-resume.json"
AGENTS = {"codex", "claude", "pi"}
LOCAL_TERMINAL = re.compile(r"t[0-9a-z]+")


def _checksum(checkpoint):
    data = {k: v for k, v in checkpoint.items() if k != "checksum"}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def native_identity(labels):
    agent = labels.get("session.agent")
    sid = labels.get("session.id")
    if agent not in AGENTS or not sid:
        raise ValueError("Missing exact native session identity")
    if agent == "pi":
        path = Path(labels.get("session.file") or "")
        if not path.is_absolute() or sid != str(path):
            raise ValueError("Pi identity must match its exact transcript path")
        return agent, str(path)
    return agent, str(uuid.UUID(sid))


def registry_key(machine, agent, sid):
    if agent == "pi":
        match = UUID.search(Path(sid).name)
        if not match:
            raise ValueError("Pi transcript has no native UUID")
        sid = str(uuid.UUID(match.group()))
    return f"{machine}/{agent}/{sid}"


def native_running(terminal, agent):
    foreground = terminal.get("foreground") or {}
    return (
        terminal.get("state") == "live"
        and terminal.get("reason") is None
        and foreground.get("name") == agent
        and type(foreground.get("pid")) is int
        and foreground["pid"] > 0
    )


def _layout_leaves(node, ids):
    node_id = node["id"]
    if not isinstance(node_id, str) or not node_id or node_id in ids:
        raise ValueError("Ambiguous Core layout node")
    ids.add(node_id)
    if isinstance(node.get("content"), dict) and "children" not in node:
        yield node
        return
    children = node.get("children")
    if "content" in node or not isinstance(children, list) or not children:
        raise ValueError("Incomplete Core layout node")
    for child in children:
        yield from _layout_leaves(child, ids)


def index_tabs(document):
    if type(document["version"]) is not int or document["version"] < 1:
        raise ValueError("Missing Core layout document version")
    tabs = {}
    addresses = set()
    spaces = set()
    for space in document["value"]["spaces"]:
        if not space["id"] or space["id"] in spaces:
            raise ValueError("Ambiguous Core space")
        spaces.add(space["id"])
        for tab in space["tabs"]:
            if not tab["id"] or tab["id"] in tabs or not isinstance(tab["name"], str):
                raise ValueError("Ambiguous Core tab")
            tabs[tab["id"]] = (space["id"], tab)
            for pane in _layout_leaves(tab["root"], set()):
                address = pane["content"].get("terminal")
                if address is not None:
                    if not isinstance(address, str) or not address or address in addresses:
                        raise ValueError("Ambiguous terminal placement in Core")
                    addresses.add(address)
    return tabs


def closed_tabs(archive):
    if not isinstance(archive, list):
        raise TypeError("Native close archive unavailable")
    return {entry["original_tab"] for entry in archive if not entry.get("machine")}


def make_checkpoint(config, herdr, inventory, manifests, selected):
    """Return a complete nonempty eligibility set, or defer when evidence is ambiguous."""
    if inventory is None:
        return None
    try:
        return _make_checkpoint(config, herdr, inventory, manifests, selected)
    except (KeyError, TypeError, ValueError, AttributeError):
        # Ordinary backup and manual layout recovery can still retain this inventory.
        return None


def _make_checkpoint(config, herdr, inventory, manifests, selected):
    document = herdr["doc.get"]
    tabs = index_tabs(document)
    core_id = herdr["core_id"]
    if not isinstance(core_id, str) or not core_id:
        raise ValueError("Missing Core identity")
    closed = closed_tabs(herdr.get("archive", []))
    terminals = {t["address"]: t for t in inventory}
    if len(terminals) != len(inventory):
        raise ValueError("Ambiguous Core terminal inventory")
    counts = {}
    for record in inventory:
        labels = record.get("labels", {})
        if (
            LOCAL_TERMINAL.fullmatch(record["address"])
            and record.get("state") != "finished"
            and labels.get("session.agent") in AGENTS
            and labels.get("session.id")
        ):
            identity = native_identity(labels)
            counts[identity] = counts.get(identity, 0) + 1

    sessions = {}
    for tab_id, (_, tab) in tabs.items():
        if tab_id in closed:
            continue
        for pane in leaves(tab["root"]):
            address = pane["content"].get("terminal")
            if not address or not LOCAL_TERMINAL.fullmatch(address):
                continue
            record = terminals[address]
            if record["state"] not in {"live", "finished"}:
                raise ValueError("Unknown Core terminal state")
            labels = record["labels"]
            if record["state"] == "finished" or not (
                labels.get("session.agent") or labels.get("session.id")
            ):
                continue
            agent, sid = identity = native_identity(labels)
            key = registry_key(config.machine, agent, sid)
            entry = selected.get(key, {})
            if (
                entry.get("finished_at") is not None
                or entry.get("recovery_finished_at") is not None
            ):
                continue
            cwd = labels["session.cwd"]
            manifest = manifests[key]
            if (
                counts[identity] != 1
                or not native_running(record, agent)
                or type(record.get("created_ms")) is not int
                or record["created_ms"] < 1
                or type(record.get("pid")) is not int
                or record["pid"] < 1
                or not Path(cwd).is_absolute()
                or manifest["key"] != key
                or (agent == "pi" and sid != manifest["source_path"])
            ):
                raise ValueError("Unconfirmed Core session eligibility")
            sessions[address] = {
                "agent": agent,
                "id": sid,
                "cwd": cwd,
                "transcript": manifest["source_path"],
                "created_ms": record["created_ms"],
                "root_pid": record["pid"],
            }
    if not sessions:
        return None
    checkpoint = {
        "format": 1,
        "machine": config.machine,
        "core_id": core_id,
        "source_home": str(config.home),
        "document": document,
        "sessions": sessions,
    }
    return {**checkpoint, "checksum": _checksum(checkpoint)}


def eligible_tree(node, terminals):
    if "content" in node:
        return node if node["content"].get("terminal") in terminals else None
    children = [
        child for item in node["children"] if (child := eligible_tree(item, terminals)) is not None
    ]
    return {**node, "children": children} if children else None


def plan_startup(config, current_document, *, archive):
    """Build exact resume specs, without contacting Core or assuming source processes are lost."""
    try:
        checkpoint = json.loads((config.state_dir / CHECKPOINT).read_text())
        return _plan_startup(config, checkpoint, current_document, archive)
    except (OSError, AttributeError, KeyError, TypeError) as exc:
        raise ValueError("Incomplete Core startup checkpoint or inventory") from exc


def _plan_startup(config, checkpoint, current_document, archive):
    if (
        type(checkpoint.get("format")) is not int
        or checkpoint["format"] != 1
        or checkpoint["machine"] != config.machine
        or Path(checkpoint["source_home"]) != config.home
        or not isinstance(checkpoint["sessions"], dict)
        or not checkpoint["sessions"]
        or checkpoint.get("checksum") != _checksum(checkpoint)
    ):
        raise ValueError("Expected a nonempty eligible checkpoint from this Core host")
    saved = index_tabs(checkpoint["document"])
    current = index_tabs(current_document)
    if current_document["version"] < checkpoint["document"]["version"]:
        raise ValueError("Core document predates the eligibility checkpoint")
    closed = closed_tabs(archive)
    registry = Registry(config.state_dir / "registry.json")
    seen = set()
    identities = set()
    plans = []
    for tab_id, (space_id, tab) in saved.items():
        tree = eligible_tree(tab["root"], checkpoint["sessions"])
        if not tree:
            continue
        if tab_id in closed or current.get(tab_id) != (space_id, tab):
            raise ValueError("Saved Core tab was closed or changed")
        sessions = []
        cwd_mappings = {}
        for pane in leaves(tree):
            address = pane["content"]["terminal"]
            if not LOCAL_TERMINAL.fullmatch(address):
                raise ValueError("Expected a local Core terminal")
            record = checkpoint["sessions"][address]
            labels = {f"session.{k}": record[k] for k in ("agent", "id", "cwd")}
            if record["agent"] == "pi":
                labels["session.file"] = record["id"]
            agent, sid = identity = native_identity(labels)
            key = registry_key(config.machine, agent, sid)
            entry = registry.sessions[key]
            if (
                identity in identities
                or not Path(record["cwd"]).is_absolute()
                or not Path(record["transcript"]).is_absolute()
                or not Path(record["transcript"]).is_file()
                or Path(record["transcript"]).is_symlink()
                or entry.get("finished_at") is not None
                or entry.get("recovery_finished_at") is not None
            ):
                raise ValueError("Duplicate or ineligible native startup identity")
            identities.add(identity)
            seen.add(address)
            sessions.append({"terminal": address, "labels": labels})
            cwd_mappings[record["cwd"]] = record["cwd"]
        view = {
            "source_home": checkpoint["source_home"],
            "doc.get": {"value": {"spaces": [{"tabs": [{**tab, "root": tree}]}]}},
            "sessions": sessions,
        }
        plans.append(
            {
                "space": space_id,
                "tab": tab_id,
                **plan_layout(view, tab_id, config.home, cwd_mappings),
            }
        )
    if seen != checkpoint["sessions"].keys():
        raise ValueError("Checkpoint identities lack a saved Core layout")
    return {"version": current_document["version"], "tabs": plans}
