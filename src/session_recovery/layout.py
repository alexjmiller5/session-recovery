"""Explicit native Herdr reconstruction from semantic identities, never old commands."""

import copy
import json
import os
import subprocess
import uuid

from .restore import destination_path


def leaves(node):
    if "content" in node:
        return [node]
    return [leaf for child in node.get("children", []) for leaf in leaves(child)]


def plan_layout(document, tab_id, home, mappings=None):
    matches = [
        t for s in document["doc.get"]["value"]["spaces"] for t in s["tabs"] if t["id"] == tab_id
    ]
    if len(matches) != 1:
        raise ValueError("Select exactly one saved tab")
    tab = copy.deepcopy(matches[0])
    saved = {x["terminal"]: x["labels"] for x in document["sessions"]}
    records = {}
    identities = set()
    for leaf in leaves(tab["root"]):
        terminal = leaf["content"].get("terminal")
        if not terminal or terminal not in saved:
            raise ValueError("Unsupported pane or missing native identity")
        labels = saved[terminal]
        agent, sid = labels.get("session.agent"), labels.get("session.id")
        if agent not in {"codex", "claude", "pi"}:
            raise ValueError("Only known native agent panes can be reconstructed")
        if agent == "pi":
            source = labels.get("session.file")
            if not source:
                raise ValueError("Pi requires its exact restored session file")
            path = destination_path(
                source, document.get("source_home", str(home)), home, mappings or {}
            )
            native_id = str(path.resolve())
        else:
            native_id = str(uuid.UUID(sid))
        identity = (agent, native_id)
        if identity in identities:
            raise ValueError("Refusing duplicate native identity in saved layout")
        identities.add(identity)
        if agent in {"codex", "claude"}:
            roots = (
                [home / ".claude/projects"]
                if agent == "claude"
                else [home / ".codex/sessions", home / ".codex/archived_sessions"]
            )
            if not any(any(root.rglob("*" + sid + ".jsonl*")) for root in roots if root.exists()):
                raise ValueError("Restore the exact native transcript before reopening")
        cwd = destination_path(
            labels.get("session.cwd") or str(home), str(home), home, mappings or {}
        )
        if not cwd.is_dir():
            raise ValueError("Map the saved working directory before reopening")
        argv = [agent, "resume" if agent == "codex" else "--resume", sid]
        if agent == "pi":
            if not path.is_file():
                raise ValueError("Restore the Pi transcript before reopening")
            argv = ["pi", "--session", str(path)]
        records[terminal] = {"argv": argv, "cwd": str(cwd)}
    return {"name": tab["name"], "tree": tab["root"], "records": records}


def reopen_layout(document, tab_id, space_id, home, mappings=None, app="herdr-app"):
    plan = plan_layout(document, tab_id, home, mappings)

    def call(command, **args):
        p = subprocess.run(
            [app, "do", command, json.dumps(args)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        result = json.loads(p.stdout)
        if result.get("error"):
            raise ValueError("Native Herdr rejected reconstruction; inspect created panes")
        return result

    def spec(node):
        return plan["records"][leaves(node)[0]["content"]["terminal"]]

    first = spec(plan["tree"])
    result = call(
        "tab.new", space=space_id, name=plan["name"], argv=first["argv"], folder=first["cwd"]
    )
    tab = result["tab"]
    inventory = subprocess.run([app, "ls"], check=True, capture_output=True, text=True, timeout=30)
    panes = [
        terminal["pane"]
        for space in json.loads(inventory.stdout)["spaces"]
        for item in space["tabs"]
        if item["id"] == tab
        for terminal in item["terminals"]
        if terminal["terminal"] == result["terminal"]
    ]
    if len(panes) != 1:
        raise ValueError("Created tab has no unique native pane; inspect created tab")
    pane = panes[0]

    def split(node, anchor):
        children = node.get("children", [])
        if not children:
            return
        anchors = [anchor]
        direction = "right" if node.get("type") == "row" else "down"
        for child in children[1:]:
            child_spec = spec(child)
            reply = call(
                "pane.split",
                pane=anchors[-1],
                direction=direction,
                argv=[
                    "/usr/bin/env",
                    "PATH=" + os.environ.get("PATH", os.defpath),
                    "/bin/sh",
                    "-c",
                    'cd "$1" && shift && exec "$@"',
                    "session-recovery",
                    child_spec["cwd"],
                    *child_spec["argv"],
                ],
            )
            anchors.append(reply["pane"])
        for child, child_anchor in zip(children, anchors, strict=True):
            split(child, child_anchor)

    split(plan["tree"], pane)
    return {"tab": tab, "pane": pane, "name": plan["name"]}
