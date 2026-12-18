"""Port Codex rollouts into resumable Claude Code sessions (inverse of claude-to-codex).

Codex rollouts (~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<id>.jsonl) become
Claude transcripts (~/.claude/projects/<cwd-slug>/<uuid>.jsonl), resumable
with `claude --resume <uuid>` from the same cwd.

Ported: user turns and assistant prose, in order. The instructions and
environment Codex injects are dropped; the new harness injects its own.
Everything else is kept in ~/.claude/codex-imports/<uuid>/, which the first
message points at: record.md (messages, tool calls and outputs in order),
pasted images, and the raw rollouts including subagents. Codex encrypts its
reasoning and compaction summaries, so those stay unreadable.

  codex-to-claude --list               # candidates, newest first
  codex-to-claude <rollout.jsonl|id>   # port specific ones
"""

import argparse
import base64
import datetime as dt
import glob
import json
import os
import shutil
import uuid
from pathlib import Path

CODEX = os.path.expanduser("~/.codex/sessions")
CLAUDE = os.path.expanduser("~/.claude/projects")
IMPORTS = os.path.expanduser("~/.claude/codex-imports")
INJECTED = (
    "<environment_context",
    "<skill>",
    "<permissions",
    "<user_instructions",
    "<turn_aborted",
    "# AGENTS.md instructions",
    "Base directory for this skill:",
    "[Imported from a Claude Code session",
)


def records(path, end=float("inf")):
    """Records before ordinal `end`, preceded by the earlier segments this one builds on."""
    for line in Path(path).read_text(errors="ignore").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("ordinal", 0) >= end:
            return
        base = (
            (r.get("payload") or {}).get("history_base")
            if r.get("type") == "session_meta"
            else None
        )
        if base:
            yield from records(segment(base["thread_id"]), base["end_ordinal_exclusive"])
        yield r


def read_rollout(path):
    """-> (codex id, cwd, [(role, text), ...])"""
    sid, cwd, turns = None, None, []
    for r in records(path):
        p = r.get("payload") or {}
        if r.get("type") == "session_meta":
            sid, cwd = p.get("id") or p.get("session_id"), p.get("cwd") or cwd
        elif r.get("type") == "turn_context":
            cwd = cwd or p.get("cwd")
        if r.get("type") != "response_item" or p.get("type") != "message":
            continue
        role = p.get("role")
        if role not in ("user", "assistant"):
            continue
        t = "\n".join(
            c.get("text", "")
            for c in p.get("content") or []
            if c.get("type") in ("input_text", "output_text")
        ).strip()
        if not t or t.startswith(INJECTED):
            continue
        if turns and turns[-1][0] == role:
            turns[-1] = (role, turns[-1][1] + "\n\n" + t)
        else:
            turns.append((role, t))
    if turns and turns[0][0] == "assistant":
        turns.insert(0, ("user", "(conversation continues)"))
    stem = os.path.basename(path).removesuffix(".jsonl")
    return sid or "-".join(stem.split("-")[-5:]), cwd, turns


def sources(path):
    """Every rollout file of this thread and, recursively, of its subagents."""
    heads = []
    for p in glob.glob(os.path.join(CODEX, "*", "*", "*", "rollout-*.jsonl")):
        try:
            with open(p, errors="ignore") as fh:
                heads.append((p, json.loads(fh.readline()).get("payload") or {}))
        except ValueError:
            continue
    ids, size = {read_rollout(path)[0]}, 0
    while len(ids) != size:
        size = len(ids)
        ids |= {h["id"] for _, h in heads if h.get("id") and h.get("parent_thread_id") in ids}
    return sorted({path} | {p for p, h in heads if h.get("id") in ids})


def write_archive(path, sid):
    out = os.path.join(IMPORTS, sid)
    os.makedirs(os.path.join(out, "raw"), mode=0o700)
    for p in sources(path):  # -c: APFS clones take no extra space
        shutil.copy2(p, os.path.join(out, "raw"))
    images = 0
    with open(os.path.join(out, "record.md"), "w") as fh:
        for r in records(path):
            p = r.get("payload") or {}
            kind = p.get("type")
            if r.get("type") != "response_item" or kind in (
                "reasoning",
                "additional_tools",
                "configuration_update",
            ):
                continue
            body = (
                p.get("content")
                or p.get("output")
                or p.get("input")
                or p.get("arguments")
                or p.get("action")
                or ""
            )
            parts = body if isinstance(body, list) else [body]
            text = []
            for c in parts:
                url = c.get("image_url") if isinstance(c, dict) else None
                if isinstance(url, str) and url.startswith("data:image/"):
                    images += 1
                    name = f"image-{images}.{url[11:].split(';')[0]}"
                    with open(os.path.join(out, name), "wb") as img:
                        img.write(base64.b64decode(url.split(",", 1)[1]))
                    text.append(f"[{name}]")
                elif isinstance(c, dict):
                    text.append(
                        c.get("text")
                        or ("[encrypted by Codex]" if "encrypted_content" in c else json.dumps(c))
                    )
                else:
                    text.append(str(c))
            who = " ".join(
                filter(
                    None, (kind, p.get("role") or p.get("author"), p.get("name"), p.get("call_id"))
                )
            )
            fh.write(f"\n## {r.get('timestamp', '')} {who}\n\n" + "\n".join(text) + "\n")
    return out


def write_session(codex_id, cwd, turns, path):
    cwd = cwd or os.path.expanduser("~")
    sid = str(uuid.uuid4())
    archive = write_archive(path, sid)
    slug = "".join(c if c.isalnum() else "-" for c in cwd)
    os.makedirs(os.path.join(CLAUDE, slug), exist_ok=True)
    out = os.path.join(CLAUDE, slug, f"{sid}.jsonl")
    now = dt.datetime.now(dt.UTC)
    head = (
        f"[Imported from Codex session {codex_id} on {now:%Y-%m-%d}. This is the "
        f"conversation text. The full record is in {archive}: record.md has every message, "
        "tool call and output in order, raw/ has the original rollouts including subagents, and "
        "pasted images sit beside them. Before continuing the work, read the end of record.md and "
        "search it for anything you are missing instead of guessing or redoing it. Codex ids, panes "
        "and wakes in the text belong to the old session. Re-read files before assuming state.]\n\n"
    )
    parent = None
    with open(out, "w") as fh:
        for i, (role, text) in enumerate(turns):
            u = str(uuid.uuid4())
            text = head + text if i == 0 else text
            msg = (
                {"role": "user", "content": [{"type": "text", "text": text}]}
                if role == "user"
                else {
                    "id": f"msg_{u[:12]}",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-opus-5-5",
                    "content": [{"type": "text", "text": text}],
                }
            )
            ts = (now + dt.timedelta(milliseconds=i)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            fh.write(
                json.dumps(
                    {
                        "parentUuid": parent,
                        "isSidechain": False,
                        "userType": "external",
                        "cwd": cwd,
                        "sessionId": sid,
                        "version": "2.1.283",
                        "gitBranch": "",
                        "type": role,
                        "uuid": u,
                        "timestamp": ts,
                        "message": msg,
                    }
                )
                + "\n"
            )
            parent = u
    return out, sid


def segment(sid):
    hits = glob.glob(os.path.join(CODEX, "*", "*", "*", f"rollout-*[-_]{sid}.jsonl"))
    if len(hits) != 1:
        raise SystemExit(f"codex-to-claude: no unique rollout for {sid}")
    return hits[0]


def resolve(arg):
    if os.path.exists(arg):
        return arg
    # A resumed thread continues in rollout-<ts>-<id>_<segment>.jsonl; the newest is the live one.
    later = glob.glob(os.path.join(CODEX, "*", "*", "*", f"rollout-*-{arg}_*.jsonl"))
    return max(later, key=os.path.basename) if later else segment(arg)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("rollouts", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument(
        "--cwd", help="destination working root; otherwise retain the recorded directory"
    )
    a = ap.parse_args()
    if a.list or not a.rollouts:
        paths = sorted(
            glob.glob(os.path.join(CODEX, "*", "*", "*", "rollout-*.jsonl")),
            key=os.path.getmtime,
            reverse=True,
        )[:30]
        for p in paths:
            cid, cwd, turns = read_rollout(p)
            mt = dt.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%m-%d %H:%M")
            print(f"{mt}  {len(turns):>4} turns  {cwd or '?'}  {cid}")
        return
    for arg in a.rollouts:
        path = resolve(arg)
        cid, cwd, turns = read_rollout(path)
        if not any(r == "user" for r, _ in turns):
            raise SystemExit(f"codex-to-claude: {arg} has no conversation to port")
        destination = os.path.abspath(os.path.expanduser(a.cwd)) if a.cwd else cwd
        out, sid = write_session(cid, destination, turns, path)
        print(
            f"{sid}  {len(turns):>4} turns  {os.path.getsize(out) / 1024:>7.0f} KB  {destination or '?'}"
        )


if __name__ == "__main__":
    main()
