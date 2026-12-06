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
    for cand in (
        Path.home() / ".local" / "bin" / "codex",
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
    ):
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


def extract_user_history(transcript_path: str, limit: int = 8) -> str:
    """Extract the last `limit` unique USER_INPUT turns from Antigravity's transcript.jsonl."""
    path = Path(transcript_path)
    if not path.is_file():
        return ""

    by_step: dict[int, str] = {}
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
                if obj.get("type") != "USER_INPUT":
                    continue
                step = obj.get("step_index")
                content = obj.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue
                m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
                clean = m.group(1).strip() if m else content.strip()
                if not clean:
                    continue
                if isinstance(step, int):
                    if step not in by_step:
                        order.append(step)
                    by_step[step] = clean
                else:
                    idx = -(len(order) + 1)
                    order.append(idx)
                    by_step[idx] = clean
    except OSError:
        return ""

    recent = [by_step[k] for k in order[-limit:]]
    if not recent:
        return ""
    return "\n\n".join(f"[Turn {i}] {text}" for i, text in enumerate(recent, 1))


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
        elif sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()
    except OSError:
        pass


def run_codex(cmd: list[str], prompt: str, cwd: str | None = None) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(prefix="codex-reviewer-", suffix=".md", delete=False) as tf:
        out_path = tf.name

    proc: subprocess.Popen[str] | None = None

    def _on_signal(signum: int, _frame: Any) -> None:
        if proc is not None:
            _kill_proc_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                _kill_proc_group(proc, signal.SIGKILL)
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
            _kill_proc_group(proc, signal.SIGKILL)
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


def _read_text_arg(file_path: str | None, inline: str | None, label: str) -> str:
    if inline is not None and inline.strip():
        return inline.strip()
    if file_path:
        p = Path(file_path).expanduser()
        if not p.is_file():
            raise ValueError(f"{label} file does not exist: {file_path}")
        text = p.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
        raise ValueError(f"{label} file is empty: {file_path}")
    if not sys.stdin.isatty():
        text = sys.stdin.read().strip()
        if text:
            return text
    raise ValueError(f"{label} is required (pass via stdin, --{label}-file, or inline flag).")


def cmd_start(ns: argparse.Namespace) -> dict[str, Any]:
    cwd = ns.cwd.strip()
    if not cwd or not Path(cwd).is_dir():
        raise ValueError(f"--cwd does not exist or is not a directory: {cwd}")
    packet = _read_text_arg(ns.packet_file, ns.packet, "packet")
    effort = ns.effort or DEFAULT_EFFORT

    system_prompt = PROMPT_PATH.read_text(encoding="utf-8").strip()
    sections = [system_prompt]
    if ns.mode:
        sections.append(f"<requested_mode>{ns.mode}</requested_mode>")
    if ns.transcript:
        history = extract_user_history(ns.transcript.strip())
        if history:
            sections.append(f"<user_history>\n{history}\n</user_history>")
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
    if ns.label:
        res["label"] = ns.label
    return res


def cmd_resume(ns: argparse.Namespace) -> dict[str, Any]:
    session_id = ns.session.strip()
    if not session_id:
        raise ValueError("--session is required.")
    message = _read_text_arg(ns.message_file, ns.message, "message")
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


def _format_output(res: dict[str, Any], as_json: bool) -> str:
    if as_json:
        return json.dumps(res, ensure_ascii=False, indent=2)
    header = [
        f"session_id: {res.get('session_id') or ''}",
        f"model: {res.get('model')} (effort: {res.get('effort')})",
    ]
    if res.get("label"):
        header.append(f"label: {res['label']}")
    if res.get("warning"):
        header.append(f"warning: {res['warning']}")
    return "\n".join(header) + "\n---\n" + str(res.get("reply") or "")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Independent read-only Codex technical reviewer CLI.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output instead of text.")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("start", help="Start a new independent read-only review session.")
    s.add_argument("--cwd", required=True, help="Repository or working directory to inspect (read-only).")
    s.add_argument("--mode", choices=["design", "review", "triage"], help="Optional review mode hint.")
    s.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="Reasoning effort override.")
    s.add_argument("--transcript", help="Optional path to current transcript.jsonl for raw user intent.")
    s.add_argument("--label", help="Optional slice label (e.g. 'protocol', 'concurrency').")
    s.add_argument("--packet", help="Inline review packet text (or pipe via stdin).")
    s.add_argument("--packet-file", help="Path to a file containing the review packet.")

    r = sub.add_parser("resume", help="Resume an existing reviewer session by session_id.")
    r.add_argument("--session", required=True, help="session_id returned by a previous start run.")
    r.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="Reasoning effort override.")
    r.add_argument("--message", help="Inline follow-up message (or pipe via stdin).")
    r.add_argument("--message-file", help="Path to a file containing the follow-up message.")
    return p


def main(argv: list[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    try:
        res = cmd_start(ns) if ns.command == "start" else cmd_resume(ns)
        sys.stdout.write(_format_output(res, ns.as_json) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
