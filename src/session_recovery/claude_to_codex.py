"""Port Claude Code sessions into resumable Codex rollouts.

Claude transcripts (~/.claude/projects/<slug>/<uuid>.jsonl) become Codex
rollouts (~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl), resumable
with `codex resume <id>`.

Ported: user turns and assistant prose, in order.
Dropped: tool calls, tool results, thinking blocks. They are model- and
harness-bound (Claude Code's Read/Edit/Task have no Codex equivalent) and are
the bulk of the bytes, so carrying them would cost a large share of a weekly
cap to import noise. What survives is the conversation, which is what a
resumed session actually needs.

  claude-to-codex --list              # candidates, newest first
  claude-to-codex --limit 10          # port the 10 most recent
  claude-to-codex <transcript.jsonl>  # port specific ones
"""

import argparse
import datetime as dt
import glob
import json
import os
import uuid
from pathlib import Path

CLAUDE = os.path.expanduser("~/.claude/projects")
CODEX = os.path.expanduser("~/.codex/sessions")
SKILL_BODY = "Base directory for this skill:"  # harness-injected skill text


def uuid7(ms):
    b = bytearray(os.urandom(16))
    b[0:6] = int(ms).to_bytes(6, "big")
    b[6] = (b[6] & 0x0F) | 0x70
    b[8] = (b[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(b)))


def text_of(content):
    """Flatten Claude content to prose, dropping tool plumbing."""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "text":
            out.append(b.get("text", ""))
    return "\n".join(out).strip()


def read_session(path):
    """-> (cwd, branch, [(role, text), ...])"""
    turns, cwd, branch = [], None, None
    for line in Path(path).read_text(errors="ignore").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        cwd = d.get("cwd") or cwd
        branch = d.get("gitBranch") or branch
        role = d.get("type")
        if role not in ("user", "assistant"):
            continue
        m = d.get("message")
        if not isinstance(m, dict):
            continue
        t = text_of(m.get("content"))
        if not t or t.startswith("<") and t.endswith(">") or t.startswith(SKILL_BODY):
            continue
        if turns and turns[-1][0] == role:
            turns[-1] = (role, turns[-1][1] + "\n\n" + t)
        else:
            turns.append((role, t))
    return cwd, branch, turns


def write_rollout(path, cwd, branch, turns, src):
    now = dt.datetime.now(dt.UTC)
    ms = int(now.timestamp() * 1000)
    sid = uuid7(ms)
    stamp = now.strftime("%Y-%m-%dT%H-%M-%S")
    day = os.path.join(CODEX, now.strftime("%Y/%m/%d"))
    os.makedirs(day, exist_ok=True)
    out = os.path.join(day, f"rollout-{stamp}-{sid}.jsonl")

    def iso(o):
        return (now + dt.timedelta(milliseconds=o)).strftime(
            "%Y-%m-%dT%H:%M:%S."
        ) + f"{(now.microsecond // 1000):03d}Z"

    recs, n = [], 0

    def rec(kind, payload):
        nonlocal n
        recs.append({"timestamp": iso(n), "ordinal": n, "type": kind, "payload": payload})
        n += 1

    rec(
        "session_meta",
        {
            "session_id": sid,
            "id": sid,
            "timestamp": iso(0),
            "cwd": cwd or os.path.expanduser("~"),
            "originator": "claude_import",
            "cli_version": "0.149.0",
            "source": "exec",
            "thread_source": "user",
            "model_provider": "openai",
        },
    )
    rec(
        "turn_context",
        {
            "turn_id": uuid7(ms),
            "cwd": cwd or os.path.expanduser("~"),
            "workspace_roots": [cwd] if cwd else [],
            "current_date": now.strftime("%Y-%m-%d"),
        },
    )

    head = (
        f"[Imported from a Claude Code session: {os.path.basename(src)}"
        + (f", branch {branch}" if branch else "")
        + ".] The conversation below is the prior history. Tool calls and "
        "results were not portable and were dropped, so file state on disk "
        "may be ahead of what the transcript shows - re-read before acting. "
        "Continue from where it left off."
    )
    rec(
        "response_item",
        {
            "type": "message",
            "id": f"msg_{uuid7(ms)}",
            "role": "user",
            "content": [{"type": "input_text", "text": head}],
        },
    )

    for role, text in turns:
        ctype = "input_text" if role == "user" else "output_text"
        rec(
            "response_item",
            {
                "type": "message",
                "id": f"msg_{uuid7(ms)}",
                "role": role,
                "content": [{"type": ctype, "text": text}],
            },
        )

    with open(out, "w") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in recs)
    return out, sid, len(turns), os.path.getsize(out)


def candidates():
    rows = []
    for p in glob.glob(os.path.join(CLAUDE, "*", "*.jsonl")):
        try:
            st = os.stat(p)
        except OSError:
            continue
        rows.append((st.st_mtime, p))
    rows.sort(reverse=True)
    return [p for _, p in rows]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--list", action="store_true")
    ap.add_argument(
        "--cwd", help="destination working root; otherwise retain the recorded directory"
    )
    a = ap.parse_args()

    paths = a.paths or candidates()
    picked = []
    for p in paths:
        cwd, branch, turns = read_session(p)
        if not any(r == "user" for r, _ in turns):
            continue
        picked.append((p, cwd, branch, turns))
        if a.limit and len(picked) >= a.limit:
            break

    if a.list:
        for p, cwd, branch, turns in picked:
            mt = dt.datetime.fromtimestamp(os.stat(p).st_mtime).strftime("%m-%d %H:%M")
            print(f"{mt}  {len(turns):>4} turns  {cwd or '?'}  {os.path.basename(p)[:8]}")
        return

    for p, cwd, branch, turns in picked:
        destination = os.path.abspath(os.path.expanduser(a.cwd)) if a.cwd else cwd
        _out, sid, n, size = write_rollout(p, destination, branch, turns, p)
        print(f"{sid}  {n:>4} turns  {size / 1024:>7.0f} KB  {destination or '?'}")


if __name__ == "__main__":
    main()
