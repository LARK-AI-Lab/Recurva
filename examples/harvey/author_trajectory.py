"""Map recorded LAB chat turns to the pinned Harness² OpenCode event renderer."""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

RENDERER = "harness2/substrate/opencode.py"
RENDERER_SHA256 = "dfa11f244fc86769a64ddf5017692bc653500cbb8a596481699744646a820d03"
FORMAT = "harness2-opencode-events/v1"


# Stable identifier embedded in the original sealed run declarations.
COMPACT_FORMAT = "gear-harvey-compact/v1"
TOOL_BYTES = 4096
ROLLOUT_BYTES = 96 * 1024
HISTORY_BYTES = 64 * 1024
EDITOR_REQUEST_BYTES = 256 * 1024
MARKER = "\n[... excerpt; middle omitted ...]\n"


def excerpt(text, limit):
    """Keep both ends on UTF-8 character boundaries, including the marker in the cap."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    available = limit - len(MARKER.encode())
    if available < 2:
        return ""
    head = available // 2
    return (
        data[:head].decode("utf-8", "ignore")
        + MARKER
        + data[-(available - head) :].decode("utf-8", "ignore")
    )


def editor_messages(messages):
    """Project tool replies for one outbound request. Keep original calls and IDs."""
    projected = list(messages)
    remaining = HISTORY_BYTES
    tools = [i for i, msg in enumerate(messages) if msg["role"] == "tool"]
    # Reserve space for an excerpt of every older result before spending on newer ones.
    floor = min(512, remaining // max(1, len(tools)))
    for older, i in reversed(list(enumerate(tools))):
        msg = messages[i]
        content = excerpt(msg["content"], min(TOOL_BYTES, remaining - older * floor))
        projected[i] = {**msg, "content": content}
        remaining -= len(content.encode("utf-8"))
    return projected


def events(messages, *, compact=False):
    """Pair tool calls with their own returns, including incomplete final turns."""
    output, pending = [], {}
    for msg in messages:
        if "attempt" in msg:
            pending.clear()
            if msg.get("execution_error"):
                output.append({"error": {"message": msg["execution_error"]}})
        elif msg.get("role") == "assistant":
            pending.clear()
            for key, label in (("reasoning_content", "reasoning"), ("content", "text")):
                if msg.get(key):
                    output.append({"type": label, "text": msg[key]})
            for call in msg.get("tool_calls") or ():
                fn = call["function"]
                try:
                    args = json.loads(fn["arguments"])
                except (TypeError, ValueError):
                    args = fn["arguments"]
                frame = {"type": "tool", "tool": fn["name"], "state": {"input": args}}
                if call["id"] in pending:
                    raise ValueError("Duplicate LAB tool call ID within a turn")
                pending[call["id"]] = frame
                output.append(frame)
        elif msg.get("role") == "tool":
            frame = pending.pop(msg["tool_call_id"], None)
            if frame is None:
                raise ValueError("LAB tool response has no matching call")
            # LAB supplies a textual result, including error messages.
            frame["state"]["output"] = (
                excerpt(msg["content"], TOOL_BYTES) if compact else msg["content"]
            )
    return output


class AuthorTrajectory:
    def __init__(self, source, inventory, *, compact=False):
        self.compact = compact
        self.source = Path(source).resolve()
        files = {
            str(p.relative_to(self.source)): p for p in (self.source / "harness2").rglob("*.py")
        }
        expected = {
            k: v for k, v in inventory.items() if k.startswith("harness2/") and k.endswith(".py")
        }
        if expected.get(RENDERER) != RENDERER_SHA256 or files.keys() != expected.keys():
            raise ValueError("Harness² renderer package differs from its pinned inventory")
        for name, path in files.items():
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected[name]:
                raise ValueError(f"Pinned Harness² Python source differs: {name}")

    def render(self, raw_trajectory):
        # Import the author's package only in the helper process. Recurva keeps its
        # original module search path and the raw trajectory remains available.
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                __file__,
                str(self.source),
                str(raw_trajectory),
                "compact" if self.compact else "author",
            ],
            stdout=subprocess.PIPE,
            check=True,
            encoding="utf-8",
        )
        return result.stdout


if __name__ == "__main__":
    sys.path.insert(0, sys.argv[1])
    from harness2.substrate.opencode import render_events

    messages = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "events.jsonl"
        frames = events(messages, compact=sys.argv[3] == "compact")
        with path.open("w", encoding="utf-8") as writer:
            for event in frames:
                writer.write(json.dumps(event, ensure_ascii=False) + "\n")
        rendered = render_events(path, obs_trunc=50_000, max_chars=10**9, args_trunc=400)
        if sys.argv[3] == "compact" and len(rendered.encode()) > ROLLOUT_BYTES:
            # Retain the sequence of tools and recorded failures even if a middle section is cut.
            index = []
            for event in frames:
                if event.get("type") == "tool":
                    index.append(event["tool"])
                elif "error" in event:
                    index.append("ERROR " + excerpt(event["error"]["message"], 512))
            heading = "Recorded tools and errors: " + excerpt(" | ".join(index), 8192) + "\n\n"
            rendered = heading + excerpt(rendered, ROLLOUT_BYTES - len(heading.encode()))
        sys.stdout.write(rendered)
