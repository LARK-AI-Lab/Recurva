"""Run the pinned synchronous LAB actor in its original Python environment."""

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path


def main():
    folder = Path(sys.argv[1])
    cfg = json.loads((folder / "actor.json").read_text())
    sys.path.insert(0, cfg["task_package"])
    from gear_tasks.harvey.online.backend import verify_inventory
    from gear_tasks.harvey.online.worker import actor_sync

    verify_inventory(cfg["lab_source"], cfg["lab_code_inventory"])
    sys.path.insert(0, cfg["lab_source"])
    from harness.adapters.base import ModelAdapter, ModelResponse, ToolCall

    channel = sys.stdout

    class RecurvaAdapter(ModelAdapter):
        def chat(self, messages, tools):
            self.recorded_messages = messages
            print(json.dumps({"messages": messages, "tools": tools}), file=channel, flush=True)
            line = sys.stdin.buffer.readline()
            if not line:
                raise EOFError("Recurva execution ended")
            response = json.loads(line)
            message = response["message"]
            self.recorded_messages = [*messages, message]
            calls = [
                ToolCall(call["id"], call["function"]["name"], call["function"]["arguments"])
                for call in message.get("tool_calls") or []
            ]
            return ModelResponse(
                message,
                calls,
                message.get("content") or "",
                response["input_tokens"],
                response["output_tokens"],
            )

        def make_system_message(self, content):
            return {"role": "system", "content": content}

        def make_user_message(self, content):
            return {"role": "user", "content": content}

        def make_tool_result_messages(self, results):
            return [{"role": "tool", "tool_call_id": key, "content": text} for key, text in results]

    with redirect_stdout(sys.stderr):
        result = actor_sync(cfg["claim"], RecurvaAdapter(cfg["role"]))
    (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
