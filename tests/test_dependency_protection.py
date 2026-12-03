from session_recovery.registry import protected_keys


def test_task_pin_protects_transitive_native_dependencies():
    old = {"activity": 0, "tasks": {}, "pinned": False}
    sessions = {
        "parent": {
            **old,
            "tasks": {"task": {"status": "Completed", "released_at": None}},
            "dependencies": ["child"],
        },
        "child": {**old, "dependencies": ["grandchild"]},
        "grandchild": old,
    }
    assert protected_keys(sessions, 400 * 86400) == {"parent", "child", "grandchild"}
    sessions["parent"]["tasks"]["task"]["released_at"] = 0
    assert protected_keys(sessions, 400 * 86400) == set()
