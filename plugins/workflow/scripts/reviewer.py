#!/usr/bin/env python3
"""Zero-dependency CLI wrapper for an independent read-only Codex reviewer.

Designed to run as an Antigravity background command (`run_command` with
WaitMsBeforeAsync=500) so Antigravity natively wakes the main agent on exit
and supports cancellation via `manage_task(kill)`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def _resolve_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin:
        return os.path.expanduser(env_bin)
    found = shutil.which("codex")
    if found:
        return found
    candidates = [
        Path.home() / ".local" / "bin" / ("codex.cmd" if os.name == "nt" else "codex"),
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.insert(0, Path(appdata) / "npm" / "codex.cmd")
    if os.name == "nt":
        candidates.append(Path.home() / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return "codex"


def _parse_optional_timeout(env_name: str, default: float | None = None) -> float | None:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    val = float(raw)
    return val if val > 0 else None


CODEX_BIN = _resolve_codex_bin()
DEFAULT_MODEL = os.environ.get("REVIEWER_MODEL", "gpt-6.2-sol")
DEFAULT_EFFORT = os.environ.get("REVIEWER_EFFORT", "medium")
DEFAULT_TIMEOUT: float | None = _parse_optional_timeout("REVIEWER_TIMEOUT_SECONDS", None)
PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "reviewer_prompt.md"

ISOLATION_FLAGS = [
    "--ignore-user-config",
    "--ignore-rules",
    "-c",
    "memories.use_memories=false",
    "-c",
    "memories.generate_memories=false",
    "--disable",
    "memories",
    "--disable",
    "goals",
    "--disable",
    "apps",
    "--disable",
    "plugins",
    "--disable",
    "skill_search",
    "--disable",
    "hooks",
    "--enable",
    "skip_host_skill_discovery",
]


def _resolve_transcript_path(explicit: str | None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if not conv_id:
        return None
    app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip() or str(Path.home() / ".gemini" / "antigravity")
    cand = Path(app_dir).expanduser() / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    return str(cand) if cand.is_file() else None


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def extract_conversation_history(transcript_path: str, max_chars: int = 7000) -> str:
    """Distill User + final Assistant replies from transcript.jsonl within max_chars.

    Drops system messages, tool calls/outputs, and Auto-Learn capture turns.
    Preserves the opening exchange plus as many recent turns as fit in budget.
    """
    path = Path(transcript_path)
    if not path.is_file():
        return ""

    by_step: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step = obj.get("step_index")
                if isinstance(step, int):
                    if step not in by_step:
                        order.append(step)
                    by_step[step] = obj
                else:
                    idx = -(len(order) + 1)
                    order.append(idx)
                    by_step[idx] = obj
    except OSError:
        return ""

    entries: list[str] = []
    in_autolearn = False
    for key in order:
        obj = by_step[key]
        tp = obj.get("type")
        content = obj.get("content")
        if tp == "SYSTEM_MESSAGE":
            if isinstance(content, str) and "Automated capture turn" in content:
                in_autolearn = True
            continue
        if tp == "USER_INPUT":
            in_autolearn = False
            if not isinstance(content, str) or not content.strip():
                continue
            m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
            clean = m.group(1).strip() if m else content.strip()
            if clean:
                entries.append(f"[User] {_clip(clean, 1200)}")
        elif tp == "PLANNER_RESPONSE":
            if in_autolearn or obj.get("tool_calls"):
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            if content.strip() == "No new memory.":
                continue
            entries.append(f"[Assistant] {_clip(content, 500)}")

    if not entries:
        return ""

    joined = "\n\n".join(entries)
    if len(joined) <= max_chars:
        return joined

    # Keep opening turn(s) (first User + optional first Assistant) + most recent turns within budget.
    head_count = 2 if len(entries) >= 2 and entries[0].startswith("[User]") and entries[1].startswith("[Assistant]") else 1
    head = entries[:head_count]
    rest = entries[head_count:]

    head_text = "\n\n".join(head)
    marker_budget = 64
    avail = max_chars - len(head_text) - marker_budget
    tail: list[str] = []
    used = 0
    for item in reversed(rest):
        add = len(item) + (2 if tail else 0)
        if used + add > avail:
            break
        tail.append(item)
        used += add
    tail.reverse()

    omitted = len(rest) - len(tail)
    parts = [head_text]
    if omitted > 0:
        parts.append(f"... [{omitted} earlier messages omitted] ...")
    if tail:
        parts.append("\n\n".join(tail))
    return "\n\n".join(parts)


def parse_codex_jsonl(stdout: str) -> tuple[str | None, str]:
    """Extract session/thread ID and fallback assistant reply from `codex exec --json` output."""
    session_id: str | None = None
    last_message = ""
    for raw_line in stdout.splitlines():
        raw_line = raw_line.strip()
        if not raw_line.startswith("{"):
            continue
        try:
            ev = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not session_id:
            for key in ("thread_id", "session_id", "conversation_id"):
                val = ev.get(key)
                if isinstance(val, str) and val:
                    session_id = val
                    break
            if not session_id and isinstance(ev.get("thread"), dict):
                val = ev["thread"].get("id")
                if isinstance(val, str) and val:
                    session_id = val
        item = ev.get("item")
        if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                last_message = text
    return session_id, last_message


def _kill_proc_group(proc: subprocess.Popen[str], sig: int) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(proc.pid, sig)
        else:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_codex(cmd: list[str], prompt: str, cwd: str | None = None) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(prefix="codex-reviewer-", suffix=".md", delete=False) as tf:
        out_path = tf.name

    proc: subprocess.Popen[str] | None = None
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)

    def _on_signal(signum: int, _frame: Any) -> None:
        if proc is not None:
            _kill_proc_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                _kill_proc_group(proc, sigkill)
        raise SystemExit(128 + signum)

    prev_term = signal.signal(signal.SIGTERM, _on_signal)
    prev_int = signal.signal(signal.SIGINT, _on_signal)
    try:
        json_idx = cmd.index("--json") + 1
        full_cmd = cmd[:json_idx] + ["-o", out_path] + cmd[json_idx:]
        proc = subprocess.Popen(
            full_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            start_new_session=(os.name != "nt"),
        )
        try:
            stdout, stderr = proc.communicate(input=prompt, timeout=DEFAULT_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_proc_group(proc, sigkill)
            proc.communicate()
            raise

        session_id, fallback_reply = parse_codex_jsonl(stdout)
        reply = ""
        try:
            reply = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        if not reply:
            reply = fallback_reply.strip()

        if proc.returncode != 0 and not reply:
            err_detail = (stderr or stdout).strip()[-2000:]
            raise RuntimeError(f"codex exited with code {proc.returncode}: {err_detail}")

        result: dict[str, Any] = {
            "session_id": session_id,
            "reply": reply,
        }
        if proc.returncode != 0:
            result["warning"] = f"codex exited with code {proc.returncode}"
        return result
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
        try:
            os.unlink(out_path)
        except OSError:
            pass


def _read_stdin_text(label: str) -> str:
    if not sys.stdin.isatty():
        text = sys.stdin.read().strip()
        if text:
            return text
    hint = "@' ... '@ | agy-reviewer" if os.name == "nt" else "agy-reviewer <<'EOF' ... EOF"
    raise ValueError(f"{label} is required on stdin (e.g. {hint}).")


def cmd_start(ns: argparse.Namespace) -> dict[str, Any]:
    cwd = os.path.abspath(os.path.expanduser(ns.cwd or "."))
    if not Path(cwd).is_dir():
        raise ValueError(f"--cwd does not exist or is not a directory: {cwd}")
    packet = _read_stdin_text("packet")
    effort = ns.effort or DEFAULT_EFFORT

    system_prompt = PROMPT_PATH.read_text(encoding="utf-8").strip()
    sections = [system_prompt]
    if ns.mode:
        sections.append(f"<requested_mode>{ns.mode}</requested_mode>")
    transcript_path = _resolve_transcript_path(ns.transcript)
    if transcript_path:
        history = extract_conversation_history(transcript_path)
        if history:
            sections.append(f'<conversation_history transcript_path="{transcript_path}">\n{history}\n</conversation_history>')
    sections.append(f"<assignment_packet>\n{packet}\n</assignment_packet>")
    full_prompt = "\n\n".join(sections)

    cmd = [
        CODEX_BIN,
        "exec",
        "-m",
        DEFAULT_MODEL,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-s",
        "read-only",
        "-C",
        cwd,
        "--skip-git-repo-check",
        *ISOLATION_FLAGS,
        "--json",
        "-",
    ]
    res = run_codex(cmd, full_prompt, cwd=cwd)
    res["model"] = DEFAULT_MODEL
    res["effort"] = effort
    return res


def cmd_resume(ns: argparse.Namespace) -> dict[str, Any]:
    session_id = ns.resume.strip()
    if not session_id:
        raise ValueError("-r/--resume session_id must be non-empty.")
    message = _read_stdin_text("follow-up message")
    effort = ns.effort or DEFAULT_EFFORT

    cmd = [
        CODEX_BIN,
        "exec",
        "resume",
        "-m",
        DEFAULT_MODEL,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "--skip-git-repo-check",
        *ISOLATION_FLAGS,
        "--json",
        session_id,
        "-",
    ]
    res = run_codex(cmd, message)
    if not res.get("session_id"):
        res["session_id"] = session_id
    res["model"] = DEFAULT_MODEL
    res["effort"] = effort
    return res


def _format_output(res: dict[str, Any]) -> str:
    header = [
        f"session_id: {res.get('session_id') or ''}",
        f"model: {res.get('model')} (effort: {res.get('effort')})",
    ]
    if res.get("warning"):
        header.append(f"warning: {res['warning']}")
    return "\n".join(header) + "\n---\n" + str(res.get("reply") or "")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agy-reviewer",
        description="Independent read-only Codex technical reviewer (reads packet/message from stdin).",
    )
    p.add_argument("-r", "--resume", help="Resume an existing reviewer session by session_id.")
    p.add_argument("-m", "--mode", choices=["design", "review", "triage"], help="Optional mode hint.")
    p.add_argument("-t", "--transcript", help="Optional path to current transcript.jsonl for raw user intent.")
    p.add_argument("-e", "--effort", choices=["low", "medium", "high", "xhigh", "max"], help="Reasoning effort.")
    p.add_argument("--cwd", default=".", help="Working directory to inspect (defaults to '.').")
    return p


def main(argv: list[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    try:
        res = cmd_resume(ns) if ns.resume else cmd_start(ns)
        sys.stdout.write(_format_output(res) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
