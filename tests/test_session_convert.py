"""session-recovery convert: conversation survives, injected context does not."""

import glob
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def run(direction, *args, home, **env):
    out = subprocess.run(
        [sys.executable, "-m", "session_recovery.cli", "convert", direction, *args],
        env={
            **{k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME")},
            "HOME": home,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            **env,
        },
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    return out.split()[0]


def test_conversation_survives_injected_context_does_not():
    with tempfile.TemporaryDirectory() as home:
        cwd = os.path.join(home, "my.project")
        os.makedirs(cwd)
        slug = "".join(c if c.isalnum() else "-" for c in cwd)
        src = Path(home, ".claude/projects", slug, "11111111-1111-4111-8111-111111111111.jsonl")
        src.parent.mkdir(parents=True)
        lines = [
            ("user", "plan the trip"),
            ("user", "Base directory for this skill: /x/travel\n\n# Travel\nlong skill body"),
            (
                "assistant",
                [
                    {"type": "text", "text": "Draft plan."},
                    {"type": "tool_use", "name": "Bash", "input": {}},
                ],
            ),
            ("assistant", "Two options: A or B."),
            ("user", "<command-name>/model</command-name>"),
            ("user", "B please"),
        ]
        with src.open("w") as fh:
            for role, content in lines:
                fh.write(
                    json.dumps(
                        {"type": role, "cwd": cwd, "message": {"role": role, "content": content}}
                    )
                    + "\n"
                )

        codex_id = run("claude-to-codex", str(src), home=home)
        rollout = glob.glob(f"{home}/.codex/sessions/*/*/*/rollout-*-{codex_id}.jsonl")
        assert len(rollout) == 1, rollout
        texts = [
            r["payload"]["content"][0]["text"]
            for r in map(json.loads, Path(rollout[0]).read_text().splitlines())
            if r["type"] == "response_item"
        ]
        assert texts[1:] == ["plan the trip", "Draft plan.\n\nTwo options: A or B.", "B please"], (
            texts
        )

        # Codex injects instructions and environment as user/developer messages; they must not survive.
        with open(rollout[0], "a") as fh:
            for role, text in (
                ("developer", "<permissions instructions>"),
                ("user", "# AGENTS.md instructions for /x\n<INSTRUCTIONS>...</INSTRUCTIONS>"),
                ("user", "<environment_context>cwd</environment_context>"),
                ("assistant", "Booked B."),
                ("user", "<send_user_message_question_reply>[]"),
                ("user", "thanks"),
            ):
                kind = "output_text" if role == "assistant" else "input_text"
                fh.write(
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": role,
                                "content": [{"type": kind, "text": text}],
                            },
                        }
                    )
                    + "\n"
                )

        claude_id = run("codex-to-claude", rollout[0], home=home)
        out = Path(home, ".claude/projects", slug, f"{claude_id}.jsonl")
        records = [json.loads(line) for line in out.open()]
        turns = [(r["type"], r["message"]["content"][0]["text"]) for r in records]
        assert [t for _, t in turns][1:] == [
            "Draft plan.\n\nTwo options: A or B.",
            "B please",
            "Booked B.",
            "<send_user_message_question_reply>[]\n\nthanks",
        ], turns
        assert turns[0][0] == "user" and turns[0][1].startswith("[Imported from Codex session")
        assert turns[0][1].endswith("plan the trip"), turns[0]
        assert all(r["sessionId"] == claude_id and r["cwd"] == cwd for r in records)
        assert [r["parentUuid"] for r in records[1:]] == [r["uuid"] for r in records[:-1]]
        assert [r["type"] for r in records] == ["user", "assistant", "user", "assistant", "user"]

    # A resumed or rewound thread continues in segment files; each names the history it builds on.
    with tempfile.TemporaryDirectory() as home:
        day = Path(home, ".codex/sessions/2026/01/02")
        day.mkdir(parents=True)
        tid = "22222222-2222-4222-8222-222222222222"
        seg = "33333333-3333-4333-8333-333333333333"
        tip = "44444444-4444-4444-8444-444444444444"

        def segment(name, base, messages):
            meta = {"id": tid, "cwd": home, **({"history_base": base} if base else {})}
            rows = [{"ordinal": 0, "type": "session_meta", "payload": meta}]
            rows += [
                {
                    "ordinal": n,
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": role,
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
                for n, role, text in messages
            ]
            (day / f"rollout-{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

        segment(
            f"2026-01-02T01-00-00-{tid}",
            None,
            [(1, "user", "one"), (2, "assistant", "two"), (3, "user", "rewound")],
        )
        segment(
            f"2026-01-02T02-00-00-{tid}_{seg}",
            {"thread_id": tid, "end_ordinal_exclusive": 3},
            [(3, "user", "three"), (4, "assistant", "four"), (5, "user", "also rewound")],
        )
        child = {"id": "55555555-5555-4555-8555-555555555555", "parent_thread_id": tid}
        (day / f"rollout-2026-01-02T02-30-00-{child['id']}.jsonl").write_text(
            json.dumps({"ordinal": 0, "type": "session_meta", "payload": child}) + "\n"
        )
        segment(
            f"2026-01-02T03-00-00-{tid}_{tip}",
            {"thread_id": seg, "end_ordinal_exclusive": 5},
            [(5, "user", "five")],
        )
        with next(day.glob(f"*_{tip}.jsonl")).open("a") as fh:
            for n, payload in (
                (6, {"type": "custom_tool_call", "name": "exec", "input": "ls /evidence"}),
                (
                    7,
                    {
                        "type": "custom_tool_call_output",
                        "output": [{"type": "input_text", "text": "receipt.pdf"}],
                    },
                ),
                (
                    8,
                    {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {"type": "input_image", "image_url": "data:image/png;base64,aGk="}
                        ],
                    },
                ),
            ):
                fh.write(
                    json.dumps({"ordinal": n, "type": "response_item", "payload": payload}) + "\n"
                )
        claude_id = run("codex-to-claude", tid, home=home)
        out = glob.glob(f"{home}/.claude/projects/*/{claude_id}.jsonl")[0]
        texts = [
            json.loads(line)["message"]["content"][0]["text"]
            for line in Path(out).read_text().splitlines()
        ]
        assert texts[0].endswith("one") and texts[1:] == ["two", "three", "four", "five"], texts
        archive = Path(home, ".claude/codex-imports", claude_id)
        record = (archive / "record.md").read_text()
        assert str(archive) in texts[0]
        assert all(
            t in record for t in ("one", "five", "ls /evidence", "receipt.pdf", "[image-1.png]")
        ), record
        assert "rewound" not in record
        assert (archive / "image-1.png").read_bytes() == b"hi"
        assert len(list((archive / "raw").iterdir())) == 4


def test_agent_homes_follow_the_environment():
    with tempfile.TemporaryDirectory() as home:
        claude, codex = os.path.join(home, "c-home"), os.path.join(home, "x-home")
        src = Path(claude, "projects/-work/11111111-1111-4111-8111-111111111111.jsonl")
        src.parent.mkdir(parents=True)
        src.write_text(
            json.dumps(
                {"type": "user", "cwd": "/work", "message": {"role": "user", "content": "hello"}}
            )
            + "\n"
        )
        env = {"CLAUDE_CONFIG_DIR": claude, "CODEX_HOME": codex}
        listed = subprocess.run(
            [sys.executable, "-m", "session_recovery.cli", "convert", "claude-to-codex", "--list"],
            env={**os.environ, "HOME": home, "PYTHONPATH": "src", **env},
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            check=True,
        ).stdout
        assert "11111111" in listed, listed
        codex_id = run("claude-to-codex", "--limit", "1", home=home, **env)
        assert glob.glob(f"{codex}/sessions/*/*/*/rollout-*-{codex_id}.jsonl")
        claude_id = run("codex-to-claude", codex_id, home=home, **env)
        assert Path(claude, "projects/-work", f"{claude_id}.jsonl").exists()
        assert Path(claude, "codex-imports", claude_id, "record.md").exists()
        assert not Path(home, ".claude").exists() and not Path(home, ".codex").exists()
