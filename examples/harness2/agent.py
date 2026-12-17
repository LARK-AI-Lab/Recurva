"""Lightweight tool-calling agent that drives a docker Sandbox.

The same loop serves two roles:

* the *executor* solving a WorkBuddy task under a harness tree, and
* the Harness^2 *improver/selector/reflector* sessions that read evidence and
  edit a harness tree on disk.

Tools: ``bash``, ``read_file``, ``write_file``, ``finish``.  Observations are
truncated; old observations are compacted once the transcript grows large.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .llm import ChatClient, LLMError, Usage
from .workbuddy import Sandbox

WRAPUP = (
    "[budget notice] Your time/turn budget is nearly exhausted. Stop exploring now: make sure "
    "everything you must leave on disk is written, then call `finish` with the reply your "
    "instructions require."
)
TRUNCATED = (
    "[notice] Your last reply hit the output-token limit before any tool call and was cut off. "
    "Do not restate your reasoning. Continue now by calling a tool: write the deliverable "
    "(or the next concrete step), or call `finish`."
)
MAX_TRUNCATIONS = 3  # consecutive length-truncated replies before giving up
EMPTY = (
    "[notice] Your last reply was empty: no visible text and no tool call (only hidden "
    "reasoning). Continue now: call a tool, or call `finish` with the reply your instructions "
    "require."
)
EMPTY_FINAL = (
    "[notice] Your last reply was empty. Reply now, in plain text, with exactly the final reply "
    "your instructions require."
)
MAX_EMPTY = 3  # consecutive empty replies (reasoning only) before giving up
WRAPUP_FINAL = (
    "[budget exhausted] No more tool calls are possible. Reply now, in plain text, with exactly "
    "the final reply your instructions require."
)
OBS_CAP = 20_000
# A failed chat call has already been retried by the client; an endpoint outage can
# outlast that (relay 502s of ~1000s each). Keep the session alive: wait and retry
# the same turn, a few more rounds, before giving up with ``llm_error``.
OUTAGE_ROUNDS = 6
OUTAGE_WAIT_S = (60.0, 120.0, 300.0, 600.0, 900.0, 1200.0)

# Set on experiment shutdown: sessions running in worker threads stop at the
# next turn (asyncio cancellation cannot reach code running in a thread).
SHUTDOWN = threading.Event()
TRANSCRIPT_CAP = 350_000
COMPACT_TO = 1_500

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": (
                "Run a bash command (login shell). Returns combined stdout/stderr and exit code."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout_s": {"type": "integer", "description": "default 300, max 1200"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file. Optional 1-based line offset and line limit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Create or overwrite a text file with the given content (parent dirs are created)."
            ),
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "End the session. Put your final reply/notes in 'summary'.",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
            },
        },
    },
]


@dataclass
class Step:
    tool: str
    args: dict[str, Any]
    observation: str
    duration_s: float


@dataclass
class Session:
    steps: list[Step] = field(default_factory=list)
    final: str = ""
    stop_reason: str = ""
    usage: Usage = field(default_factory=Usage)
    turns: int = 0
    duration_s: float = 0.0
    error: str | None = None
    llm_calls: list[dict[str, float]] = field(default_factory=list)
    truncations: int = 0  # replies cut off by the output-token limit (and continued)
    empty_replies: int = 0  # reasoning-only replies (no text, no tool call) asked again
    outage_retries: int = 0  # turns re-sent after the client gave up (endpoint outage)
    outage_errors: list[str] = field(default_factory=list)
    lost_s: float = 0.0  # wall time lost to failed model calls, backoff and outage waits
    infra_reruns: list[dict[str, Any]] = field(default_factory=list)  # set by rollout.execute

    def trajectory_md(self, obs_trunc: int = 50_000) -> str:
        """Harness^2 grammar: [ACTION]/[OBSERVATION]/[ERROR]."""
        out = []
        for i, s in enumerate(self.steps, 1):
            args = json.dumps(s.args, ensure_ascii=False)
            if len(args) > obs_trunc:
                args = args[:obs_trunc] + "...[truncated]"
            obs = (
                s.observation
                if len(s.observation) <= obs_trunc
                else s.observation[:obs_trunc] + "...[truncated]"
            )
            out.append(f"### step {i}\n[ACTION] {s.tool} {args}\n[OBSERVATION]\n{obs}\n")
        if self.final:
            out.append(f"[FINAL]\n{self.final}\n")
        if self.error:
            out.append(f"[ERROR] {self.error}\n")
        out.append(
            f"[STOP] {self.stop_reason}; turns={self.turns}; duration={self.duration_s:.0f}s"
        )
        return "\n".join(out)

    def to_json(self) -> dict[str, Any]:
        return {
            "stop_reason": self.stop_reason,
            "turns": self.turns,
            "duration_s": round(self.duration_s, 1),
            "usage": self.usage.__dict__,
            "final": self.final,
            "error": self.error,
            "llm_calls": self.llm_calls,
            "truncations": self.truncations,
            "empty_replies": self.empty_replies,
            "outage_retries": self.outage_retries,
            "outage_errors": self.outage_errors,
            "lost_s": round(self.lost_s, 1),
            "infra_reruns": self.infra_reruns,
            "steps": [s.__dict__ for s in self.steps],
        }


def _trunc(text: str, cap: int = OBS_CAP) -> str:
    if len(text) <= cap:
        return text
    return text[: cap // 2] + f"\n...[{len(text) - cap} chars truncated]...\n" + text[-cap // 2 :]


def write_file(sb: Sandbox, path: str, content: str, *, user: str = "dev") -> None:
    with tempfile.NamedTemporaryFile("wb", delete=False) as fh:
        fh.write(content.encode("utf-8"))
        local = fh.name
    try:
        parent = str(Path(path).parent)
        sb.exec(f"mkdir -p {shlex.quote(parent)}", user=user, timeout_s=30)
        subprocess.run(
            ["docker", "cp", local, f"{sb.name}:{path}"],
            check=True,
            capture_output=True,
            timeout=120,
        )
        sb.exec(f"chown {user}:{user} {shlex.quote(path)}", user="root", timeout_s=30)
    finally:
        Path(local).unlink(missing_ok=True)


_READ = (
    "import sys\n"
    "p, off, lim = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])\n"
    "lines = open(p, encoding='utf-8', errors='replace').read().splitlines()\n"
    "sel = lines[off-1: off-1+lim] if lim > 0 else lines[off-1:]\n"
    "print('\\n'.join(f'{i:>6}\\t{l}' for i, l in enumerate(sel, off)))\n"
    "print(f'[{len(lines)} lines total]')\n"
)


def run_tool(
    sb: Sandbox, name: str, args: dict[str, Any], *, user: str, cwd: str, deadline: float
) -> str:
    remaining = max(5.0, deadline - time.monotonic())
    if name == "bash":
        cmd = str(args.get("command", ""))
        t = min(float(args.get("timeout_s") or 300), 1200.0, remaining)
        r = sb.exec(cmd, user=user, cwd=cwd, timeout_s=t)
        suffix = " (TIMED OUT)" if r.timed_out else ""
        return f"{r.output}\n[exit code {r.exit_code}{suffix}]"
    if name == "read_file":
        path = str(args.get("path", ""))
        off = max(1, int(args.get("offset") or 1))
        lim = int(args.get("limit") or 0)
        r = sb.exec(
            f"python3 -c {shlex.quote(_READ)} {shlex.quote(path)} {off} {lim}",
            user=user,
            cwd=cwd,
            timeout_s=min(60.0, remaining),
        )
        return r.output
    if name == "write_file":
        path = str(args.get("path", ""))
        if not path.startswith("/"):
            path = f"{cwd.rstrip('/')}/{path}"
        write_file(sb, path, str(args.get("content", "")), user=user)
        return f"wrote {len(str(args.get('content', '')))} chars to {path}"
    return f"unknown tool {name!r}"


def run_session(
    client: ChatClient,
    sb: Sandbox,
    *,
    system: str,
    user_prompt: str,
    max_turns: int = 80,
    wall_s: float = 1800.0,
    user: str = "dev",
    cwd: str = "/workspace",
    max_tokens: int = 32768,
    transcript_cap: int = TRANSCRIPT_CAP,
    keep_recent: int = 6,
) -> Session:
    started = time.monotonic()
    deadline = started + wall_s
    session = Session()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_prompt},
    ]
    tool_msg_idx: list[int] = []
    wrapup_sent = False
    truncations = 0
    empties = 0
    wrapup_margin = max(0.15 * wall_s, 240.0)
    try:
        while True:
            if SHUTDOWN.is_set():
                session.stop_reason = "shutdown"
                break
            if session.turns >= max_turns or time.monotonic() >= deadline:
                session.stop_reason = "max_turns" if session.turns >= max_turns else "wall_timeout"
                # One last tool-free turn so the session still yields its reply.
                if not session.final:
                    messages.append({"role": "user", "content": WRAPUP_FINAL})
                    for _ in range(1 + MAX_EMPTY):
                        _compact(messages, tool_msg_idx, transcript_cap, keep_recent)
                        res = _chat(client, session, messages, max_tokens=max_tokens)
                        session.turns += 1
                        session.usage = session.usage + res.usage
                        session.final = res.content
                        if session.final.strip():
                            break
                        session.empty_replies += 1
                        messages.append({"role": "assistant", "content": ""})
                        messages.append({"role": "user", "content": EMPTY_FINAL})
                break
            if not wrapup_sent and (
                deadline - time.monotonic() < wrapup_margin or session.turns >= max_turns - 3
            ):
                messages.append({"role": "user", "content": WRAPUP})
                wrapup_sent = True
            _compact(messages, tool_msg_idx, transcript_cap, keep_recent)
            res = _chat(client, session, messages, tools=TOOLS, max_tokens=max_tokens)
            session.llm_calls.append(
                {
                    "latency_s": round(res.latency_s, 2),
                    "input_tokens": res.usage.input_tokens,
                    "output_tokens": res.usage.output_tokens,
                }
            )
            session.turns += 1
            session.usage = session.usage + res.usage
            msg = {
                k: v
                for k, v in res.message.items()
                if k in ("role", "content", "tool_calls", "reasoning_content")
            }
            msg.setdefault("role", "assistant")
            if msg.get("content") is None:
                msg["content"] = ""
            calls = res.tool_calls
            if not calls and res.finish_reason == "length" and truncations < MAX_TRUNCATIONS:
                # Cut off mid-reply (usually by long reasoning): keep the visible part,
                # drop the reasoning so it does not bloat the transcript, and continue.
                truncations += 1
                session.truncations += 1
                msg.pop("reasoning_content", None)
                messages.append(msg)
                messages.append({"role": "user", "content": TRUNCATED})
                continue
            truncations = 0
            if not calls and not str(msg.get("content") or "").strip() and empties < MAX_EMPTY:
                # Reasoning-only reply: neither an answer nor an action. Ask again.
                empties += 1
                session.empty_replies += 1
                msg.pop("reasoning_content", None)
                messages.append(msg)
                messages.append({"role": "user", "content": EMPTY})
                continue
            empties = 0
            messages.append(msg)
            if not calls:
                session.final = res.content
                session.stop_reason = "no_tool_call" if res.finish_reason != "length" else "length"
                break
            finished = False
            for call in calls:
                fn = call.get("function") or {}
                name = str(fn.get("name", ""))
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be an object")
                except (json.JSONDecodeError, ValueError) as exc:
                    args, obs = {}, f"invalid JSON arguments: {exc}"
                    t0 = time.monotonic()
                else:
                    t0 = time.monotonic()
                    if name == "finish":
                        session.final = str(args.get("summary", ""))
                        obs = "session finished"
                        finished = True
                    else:
                        try:
                            obs = run_tool(sb, name, args, user=user, cwd=cwd, deadline=deadline)
                        except (subprocess.SubprocessError, OSError) as exc:
                            obs = f"tool error: {exc!r}"
                obs = _trunc(obs)
                session.steps.append(Step(name, args, obs, time.monotonic() - t0))
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": obs}
                )
                tool_msg_idx.append(len(messages) - 1)
            if finished:
                session.stop_reason = "finish"
                break
    except LLMError as exc:
        session.error = str(exc)[:1000]
        session.stop_reason = "llm_error"
    session.duration_s = time.monotonic() - started
    return session


def _chat(client: Any, session: Session, messages: list[dict[str, Any]], **kw: Any) -> Any:
    """``client.chat`` that rides out endpoint outages longer than the client's retries."""
    for rnd in range(OUTAGE_ROUNDS + 1):
        t0 = time.monotonic()
        try:
            res = client.chat(messages, **kw)
        except LLMError as exc:
            session.lost_s += time.monotonic() - t0
            if rnd == OUTAGE_ROUNDS or SHUTDOWN.is_set():
                raise
            session.outage_retries += 1
            session.outage_errors.append(str(exc)[:300])
            wait = OUTAGE_WAIT_S[min(rnd, len(OUTAGE_WAIT_S) - 1)]
            session.lost_s += wait
            if SHUTDOWN.wait(wait):
                raise
        else:
            session.lost_s += float(getattr(res, "failed_s", 0.0) or 0.0)
            return res
    raise AssertionError("unreachable")


def _compact(
    messages: list[dict[str, Any]], tool_idx: list[int], cap: int = TRANSCRIPT_CAP, keep: int = 6
) -> None:
    total = sum(
        len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or []))
        for m in messages
    )
    if total <= cap:
        return
    for i in tool_idx[: max(0, len(tool_idx) - keep)]:
        content = str(messages[i].get("content") or "")
        if len(content) > COMPACT_TO:
            messages[i]["content"] = content[:COMPACT_TO] + "\n...[older observation compacted]"
            total -= len(content) - COMPACT_TO
            if total <= cap:
                return
