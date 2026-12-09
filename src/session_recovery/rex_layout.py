"""Portable Rex tiled layouts through its supported CLI."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SHELL = "com.superlogical.terminal.shell"
SNAPSHOT = "rex.json"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Pane(Record):
    label: str = Field(default="", max_length=128)
    cwd: str | None = None

    @field_validator("cwd")
    @classmethod
    def absolute_directory(cls, cwd):
        if cwd is not None and (not PurePosixPath(cwd).is_absolute() or "\0" in cwd):
            raise ValueError("Rex working directory must be an absolute path")
        return cwd


class Split(Record):
    direction: Literal["horizontal", "vertical"]
    ratio: float = Field(gt=0, lt=1)
    before: Node
    after: Node


class PaneNode(Record):
    pane: Pane


class SplitNode(Record):
    split: Split


Node = PaneNode | SplitNode
Split.model_rebuild()


class Window(Record):
    label: str = Field(max_length=128)
    layout: Node


class Session(Record):
    session_id: Annotated[str, Field(pattern=r"^session:[a-zA-Z0-9-]+$")]
    label: str = Field(max_length=128)
    windows: list[Window]


class Archive(Record):
    version: Literal[1]
    sessions: list[Session]


def rex(command, *args, payload=None, timeout=10):
    proc = subprocess.run(
        [*command, "--autostart=false", *args],
        input=json.dumps(payload) if payload is not None else "",
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    )
    return json.loads(proc.stdout)


def capture_rex_layout(command):
    deadline = time.monotonic() + 20

    def query(*args, payload=None):
        return rex(command, *args, payload=payload, timeout=max(0, deadline - time.monotonic()))

    def node(layout, blocks):
        if "split" in layout:
            split = layout["split"]
            return SplitNode(
                split=Split(
                    direction=split["direction"],
                    ratio=split["ratio"],
                    before=node(split["before"], blocks),
                    after=node(split["after"], blocks),
                )
            )
        block_id = layout["block_id"]
        block = blocks[block_id]
        cwd = None
        if block.get("flavor") == SHELL:
            process = query("block", "call", "-b", block_id, "process")
            for key in ("foreground", "child"):
                path = (process.get(key) or {}).get("cwd")
                if isinstance(path, str) and PurePosixPath(path).is_absolute() and "\0" not in path:
                    cwd = path
                    break
        return PaneNode(pane=Pane(label=block.get("label", ""), cwd=cwd))

    sessions = []
    for item in query("ls", "--json")["sessions"] or []:
        session_id = item["session_id"]
        view = query("api", "call", "session.view", "-", payload={"session_id": session_id})
        if view["session_id"] != session_id:
            raise ValueError("Rex session inventory changed during capture")
        windows = []
        for window in view.get("windows") or []:
            for layer in window["layers"] or []:
                if layer["kind"] == "tiled" and layer["layout"]:
                    blocks = {block["block_id"]: block for block in layer["blocks"]}
                    windows.append(
                        Window(label=window.get("label", ""), layout=node(layer["layout"], blocks))
                    )
        sessions.append(
            Session(session_id=session_id, label=view.get("label", ""), windows=windows)
        )
    return Archive(version=1, sessions=sessions)


def read_rex_layout(root):
    return Archive.model_validate_json((root / SNAPSHOT).read_text())


def recreate_rex_session(command, server, session):
    def build(node):
        if isinstance(node, SplitNode):
            split = node.split
            return {
                "split": {
                    "direction": split.direction,
                    "ratio": split.ratio,
                    "before": build(split.before),
                    "after": build(split.after),
                }
            }
        pane = node.pane
        block = {"flavor": SHELL, "label": pane.label}
        if pane.cwd:
            block["options"] = {"cwd": pane.cwd}
        return {"block": block}

    initial_windows = [
        {"window_label": window.label, "layout": build(window.layout)} for window in session.windows
    ]
    key = hashlib.sha256(session.model_dump_json().encode()).hexdigest()
    return rex(
        command,
        "--server",
        server,
        "api",
        "call",
        "session.create",
        "-",
        payload={
            "label": session.label,
            "initial_windows": initial_windows,
            "idempotency_key": key,
        },
    )
