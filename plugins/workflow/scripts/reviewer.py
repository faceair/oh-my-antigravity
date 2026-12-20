#!/usr/bin/env python3
"""Zero-dependency CLI wrapper for an independent read-only Codex reviewer.

Designed to run as an Antigravity background command (`run_command` with
WaitMsBeforeAsync=500) so Antigravity natively wakes the main agent on exit
and supports cancellation via `manage_task(kill)`.
"""

from __future__ import annotations

import argparse
import json
import locale
import os
import signal
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from transcript import extract_conversation_history  # noqa: E402
from workflow_config import cfg_str, env_str, load_workflow_config, resolve_codex_bin  # noqa: E402

TRANSCRIPT_SCRIPT = Path(__file__).resolve().parent / "transcript.py"
PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "reviewer.md"
_DEFAULT_MODEL = "gpt-6.2-sol"
_DEFAULT_EFFORT = "medium"
BASE_ISOLATION_FLAGS = (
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
    "hooks",
    "--enable",
    "skip_host_skill_discovery",
)


def _parse_optional_timeout(env_name: str, default: float | None = None) -> float | None:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return val if val > 0 else None


@dataclass(frozen=True)
class ReviewerConfig:
    codex_bin: str
    model: str
    effort: str
    base_url: str
    api_key: str
    wire_api: str
    model_catalog_json: str
    timeout: float | None

    def isolation_flags(self) -> list[str]:
        flags = list(BASE_ISOLATION_FLAGS)
        if self.base_url and self.api_key:
            flags.extend(
                [
                    "-c",
                    'model_provider="reviewer"',
                    "-c",
                    'model_providers.reviewer.name="reviewer"',
                    "-c",
                    f"model_providers.reviewer.base_url={json.dumps(self.base_url)}",
                    "-c",
                    'model_providers.reviewer.env_key="REVIEWER_API_KEY"',
                    "-c",
                    f"model_providers.reviewer.wire_api={json.dumps(self.wire_api)}",
                ]
            )
        elif self.base_url:
            flags.extend(["-c", f"openai_base_url={json.dumps(self.base_url)}"])
        if self.model_catalog_json:
            flags.extend(["-c", f"model_catalog_json={json.dumps(self.model_catalog_json)}"])
        return flags

    def subprocess_env(self) -> dict[str, str]:
        proc_env = os.environ.copy()
        if self.api_key:
            proc_env["REVIEWER_API_KEY"] = self.api_key
        if self.base_url:
            host = (urllib.parse.urlparse(self.base_url).hostname or "").lower()
            if host in ("127.0.0.1", "localhost", "::1"):
                for key in ("NO_PROXY", "no_proxy"):
                    existing = [v.strip() for v in proc_env.get(key, "").split(",") if v.strip()]
                    for item in ("127.0.0.1", "localhost"):
                        if item not in existing:
                            existing.append(item)
                    proc_env[key] = ",".join(existing)
        return proc_env


def resolve_reviewer_config(cfg: dict[str, Any] | None = None) -> ReviewerConfig:
    if cfg is None:
        cfg = load_workflow_config()
    return ReviewerConfig(
        codex_bin=resolve_codex_bin(),
        model=cfg_str(cfg, "REVIEWER_MODEL", "reviewer_model", _DEFAULT_MODEL),
        effort=cfg_str(cfg, "REVIEWER_EFFORT", "reviewer_effort", _DEFAULT_EFFORT),
        base_url=cfg_str(cfg, "REVIEWER_BASE_URL", "reviewer_base_url", ""),
        api_key=env_str("REVIEWER_API_KEY"),
        wire_api=cfg_str(cfg, "REVIEWER_WIRE_API", "reviewer_wire_api", "responses"),
        model_catalog_json=cfg_str(cfg, "REVIEWER_MODEL_CATALOG_JSON", "reviewer_model_catalog_json", ""),
        timeout=_parse_optional_timeout("REVIEWER_TIMEOUT_SECONDS", None),
    )


def build_codex_cmd(
    *,
    config: ReviewerConfig | None = None,
    effort: str | None = None,
    cwd: str | None = None,
    resume_session_id: str | None = None,
) -> list[str]:
    cfg = config or resolve_reviewer_config()
    cmd = [cfg.codex_bin, "exec"]
    if resume_session_id:
        cmd.append("resume")
    cmd.extend(
        [
            "-m",
            cfg.model,
            "-c",
            f'model_reasoning_effort="{effort or cfg.effort}"',
        ]
    )
    if not resume_session_id:
        cmd.extend(["-s", "read-only"])
        if cwd:
            cmd.extend(["-C", cwd])
    cmd.extend(["--skip-git-repo-check", *cfg.isolation_flags(), "--json"])
    if resume_session_id:
        cmd.append(resume_session_id)
    cmd.append("-")
    return cmd


def _load_reviewer_prompt() -> str:
    text = PROMPT_PATH.read_text(encoding="utf-8")
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5 :]
    return text.strip()


def _resolve_transcript_path(explicit: str | None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if not conv_id:
        return None
    app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip() or str(Path.home() / ".gemini" / "antigravity")
    cand = Path(app_dir).expanduser() / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    return str(cand) if cand.is_file() else None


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


def run_codex(
    cmd: list[str],
    prompt: str,
    cwd: str | None = None,
    timeout: float | None = None,
    *,
    config: ReviewerConfig | None = None,
) -> dict[str, Any]:
    cfg = config or resolve_reviewer_config()
    effective_timeout = timeout if timeout is not None else cfg.timeout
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
            encoding="utf-8",
            errors="replace",
            env=cfg.subprocess_env(),
            cwd=cwd,
            start_new_session=(os.name != "nt"),
        )
        try:
            stdout, stderr = proc.communicate(input=prompt, timeout=effective_timeout)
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


def _decode_stdin_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    enc = locale.getpreferredencoding(False)
    if enc and enc.lower().replace("_", "-") not in ("utf-8", "utf8"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            pass
    if os.name == "nt":
        for fallback in ("oem", "mbcs", "gb18030"):
            try:
                return raw.decode(fallback)
            except (LookupError, UnicodeDecodeError):
                pass
    return raw.decode("utf-8", errors="replace")


def _read_stdin_text(label: str) -> str:
    if not sys.stdin.isatty():
        buf = getattr(sys.stdin, "buffer", None)
        raw_text = _decode_stdin_bytes(buf.read()) if buf is not None else sys.stdin.read()
        text = raw_text.strip()
        if text:
            return text
    hint = (
        "$OutputEncoding = [Text.UTF8Encoding]::new($false); @' ... '@ | agy-reviewer"
        if os.name == "nt"
        else "agy-reviewer <<'EOF' ... EOF"
    )
    raise ValueError(f"{label} is required on stdin (e.g. {hint}).")


def cmd_start(ns: argparse.Namespace) -> dict[str, Any]:
    cwd = os.path.abspath(os.path.expanduser(ns.cwd or "."))
    if not Path(cwd).is_dir():
        raise ValueError(f"--cwd does not exist or is not a directory: {cwd}")
    packet = _read_stdin_text("packet")
    cfg = resolve_reviewer_config()
    effort = ns.effort or cfg.effort

    system_prompt = _load_reviewer_prompt()
    sections = [system_prompt]
    if ns.mode:
        sections.append(f"<requested_mode>{ns.mode}</requested_mode>")
    transcript_path = _resolve_transcript_path(ns.transcript)
    if transcript_path:
        history = extract_conversation_history(transcript_path)
        if history:
            sections.append(
                f'<conversation_history transcript_path="{transcript_path}" transcript_tool="python3 {TRANSCRIPT_SCRIPT} {transcript_path} [--turn|--calls|--step N --full]">\n'
                f"{history}\n"
                f"</conversation_history>"
            )
    sections.append(f"<assignment_packet>\n{packet}\n</assignment_packet>")
    full_prompt = "\n\n".join(sections)

    cmd = build_codex_cmd(config=cfg, effort=effort, cwd=cwd)
    res = run_codex(cmd, full_prompt, cwd=cwd, config=cfg)
    res["model"] = cfg.model
    res["effort"] = effort
    return res


def cmd_resume(ns: argparse.Namespace) -> dict[str, Any]:
    session_id = ns.resume.strip()
    if not session_id:
        raise ValueError("-r/--resume session_id must be non-empty.")
    message = _read_stdin_text("follow-up message")
    cfg = resolve_reviewer_config()
    effort = ns.effort or cfg.effort

    cmd = build_codex_cmd(config=cfg, effort=effort, resume_session_id=session_id)
    res = run_codex(cmd, message, config=cfg)
    if not res.get("session_id"):
        res["session_id"] = session_id
    res["model"] = cfg.model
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
