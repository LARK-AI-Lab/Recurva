import json

from examples.harvey.harness_audit import direct_script, tool_uses


def test_tool_success_and_content_have_separate_evidence():
    script = "skills/check.py"
    manual = "skills/finance/SKILL.md"
    files = {script: "print(1)", manual: "Check the dates."}
    for cmd in (
        "echo python3 skills/check.py",
        "python3 -c 'pass' skills/check.py",
        "false && python3 skills/check.py",
        "bash other.sh",
        "",
    ):
        assert direct_script(cmd, files) is None
    messages = []

    def tool(name, args, reply):
        messages.extend(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "abc", "function": {"name": name, "arguments": json.dumps(args)}}
                    ],
                },
                {"role": "tool", "tool_call_id": "abc", "content": reply},
            ]
        )

    tool("read", {"file_path": "/workspace/" + manual}, files[manual])
    tool("bash", {"command": "python3 /workspace/" + script}, "ok")
    tool("bash", {"command": "python3 " + script}, "(exit code 2)")
    tool("read", {"file_path": manual}, "other file content")
    tool("read", {"file_path": manual, "limit": 1}, files[manual])
    assert [(t["kind"], t["status"]) for t in tool_uses(messages, files)] == [
        ("full_read", "verified"),
        ("script", "returned"),
        ("script", "error"),
        ("full_read", "unconfirmed"),
    ]
