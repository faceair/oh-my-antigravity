#!/usr/bin/env python3
"""Zero-dependency CLI wrapper for an independent read-only Codex reviewer.

Each invocation runs `codex exec` inside a detached background worker job and
waits up to a configurable wait slice (default 240s / 4 minutes). When run via
`run_command(..., WaitMsBeforeAsync=500)`, Antigravity wakes the main agent
automatically once the review completes or the wait slice elapses (returning
`status: running` + `job_id` so the caller can continue with
`agy-reviewer wait <job_id>` or abort with `agy-reviewer cancel <job_id>`).
"""

from __future__ import annotations

import argparse
import ctypes
import functools
import json
import locale
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid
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
_DEFAULT_WAIT_SECONDS = 240.0
_POLL_INTERVAL_SECONDS = 0.25
_JOB_TTL_SECONDS = 24 * 3600
_JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")
BASE_ISOLATION_FLAGS = (
    "--ignore-user-config",
    "--ignore-rules",
    "-c",
    'approval_policy="never"',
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


@functools.lru_cache(maxsize=4)
def _codex_exec_flags(codex_bin: str) -> frozenset[str]:
    try:
        proc = subprocess.run(
            [codex_bin, "exec", "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        help_text = proc.stdout + "\n" + proc.stderr
    except Exception:
        return frozenset()
    return frozenset(flag for flag in ("--effort", "--no-read-memories") if flag in help_text)


def _parse_optional_timeout(env_name: str, default: float | None = None) -> float | None:
    raw = env_str(env_name)
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return val if val > 0 else None


def _parse_wait_seconds(raw: str | int | float | None, default: float = _DEFAULT_WAIT_SECONDS) -> float:
    if raw is None:
        return default
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return max(0.0, val)


def _jobs_root() -> Path:
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    return Path(tempfile.gettempdir()) / f"agy-reviewer-jobs{suffix}"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _signal_pid_tree(pid: int, sig: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name != "nt":
            os.killpg(pid, sig)
        else:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    except OSError:
        if os.name != "nt":
            try:
                os.kill(pid, sig)
            except OSError:
                pass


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
    wait_seconds: float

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
    raw_wait = env_str("REVIEWER_WAIT_SECONDS")
    if not raw_wait:
        cfg_wait = cfg.get("reviewer_wait_seconds")
        raw_wait = str(cfg_wait).strip() if cfg_wait is not None else ""
    return ReviewerConfig(
        codex_bin=resolve_codex_bin(),
        model=cfg_str(cfg, "REVIEWER_MODEL", "reviewer_model", _DEFAULT_MODEL),
        effort=cfg_str(cfg, "REVIEWER_EFFORT", "reviewer_effort", _DEFAULT_EFFORT),
        base_url=cfg_str(cfg, "REVIEWER_BASE_URL", "reviewer_base_url", ""),
        api_key=env_str("REVIEWER_API_KEY"),
        wire_api=cfg_str(cfg, "REVIEWER_WIRE_API", "reviewer_wire_api", "responses"),
        model_catalog_json=cfg_str(cfg, "REVIEWER_MODEL_CATALOG_JSON", "reviewer_model_catalog_json", ""),
        timeout=_parse_optional_timeout("REVIEWER_TIMEOUT_SECONDS", None),
        wait_seconds=_parse_wait_seconds(raw_wait, _DEFAULT_WAIT_SECONDS),
    )


def build_codex_cmd(
    *,
    config: ReviewerConfig | None = None,
    effort: str | None = None,
    cwd: str | None = None,
    resume_session_id: str | None = None,
) -> list[str]:
    cfg = config or resolve_reviewer_config()
    supported = _codex_exec_flags(cfg.codex_bin)
    effort_val = effort or cfg.effort
    cmd = [cfg.codex_bin, "exec"]
    if resume_session_id:
        cmd.append("resume")
    cmd.extend(["-m", cfg.model])
    if "--effort" in supported:
        cmd.extend(["--effort", effort_val])
    else:
        cmd.extend(["-c", f'model_reasoning_effort="{effort_val}"'])
    if not resume_session_id:
        cmd.extend(["-s", "read-only"])
        if cwd:
            cmd.extend(["-C", cwd])
        if "--no-read-memories" in supported:
            cmd.append("--no-read-memories")
        else:
            cmd.extend(["-c", "memories.use_memories=false"])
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


def parse_codex_jsonl(stdout: str) -> tuple[str | None, str, str]:
    """Extract (session_id, fallback_reply, error_message) from `codex exec --json` output."""
    session_id: str | None = None
    final_message = ""
    commentary_message = ""
    error_message = ""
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
        ev_type = ev.get("type")
        if ev_type == "error":
            msg = ev.get("message")
            if isinstance(msg, str) and msg.strip():
                error_message = msg.strip()
        elif ev_type == "turn.failed":
            err_obj = ev.get("error")
            if isinstance(err_obj, dict):
                msg = err_obj.get("message")
                if isinstance(msg, str) and msg.strip():
                    error_message = msg.strip()
        item = ev.get("item")
        if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                if item.get("phase") == "commentary":
                    commentary_message = text
                else:
                    final_message = text
    reply = final_message or ("" if error_message else commentary_message)
    return session_id, reply, error_message


def run_codex(
    cmd: list[str],
    prompt: str,
    cwd: str | None = None,
    timeout: float | None = None,
    *,
    config: ReviewerConfig | None = None,
    same_process_group: bool = False,
) -> dict[str, Any]:
    cfg = config or resolve_reviewer_config()
    effective_timeout = timeout if timeout is not None else cfg.timeout
    with tempfile.NamedTemporaryFile(prefix="codex-reviewer-", suffix=".md", delete=False) as tf:
        out_path = tf.name

    proc: subprocess.Popen[str] | None = None
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)

    def _stop_proc(sig: int) -> None:
        if proc is None or proc.poll() is not None:
            return
        if same_process_group and os.name != "nt":
            try:
                proc.send_signal(sig)
            except OSError:
                pass
        else:
            _signal_pid_tree(proc.pid, sig)

    def _on_signal(signum: int, _frame: Any) -> None:
        if proc is not None and proc.poll() is None:
            _stop_proc(signal.SIGTERM)
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                _stop_proc(sigkill)
        raise SystemExit(128 + signum)

    prev_term = signal.signal(signal.SIGTERM, _on_signal)
    prev_int = signal.signal(signal.SIGINT, _on_signal)
    try:
        json_idx = cmd.index("--json") + 1
        full_cmd = cmd[:json_idx] + ["-o", out_path] + cmd[json_idx:]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": cfg.subprocess_env(),
            "cwd": cwd,
            "start_new_session": (os.name != "nt" and not same_process_group),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(full_cmd, **popen_kwargs)
        try:
            stdout, stderr = proc.communicate(input=prompt, timeout=effective_timeout)
        except subprocess.TimeoutExpired:
            _stop_proc(sigkill)
            proc.communicate()
            raise

        session_id, fallback_reply, jsonl_error = parse_codex_jsonl(stdout)
        reply = ""
        try:
            reply = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        if not reply:
            reply = fallback_reply.strip()

        if proc.returncode != 0 and not reply:
            parts: list[str] = []
            if jsonl_error:
                parts.append(jsonl_error)
            clean_stderr = stderr.strip()
            if clean_stderr and clean_stderr not in jsonl_error:
                parts.append(clean_stderr)
            if not parts:
                clean_stdout = stdout.strip()
                if clean_stdout:
                    parts.append(clean_stdout)
            err_detail = "\n".join(parts)[-2000:]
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


@dataclass(frozen=True)
class ReviewJob:
    """File-backed detached Codex review job owning its temp directory lifecycle."""

    job_id: str
    job_dir: Path

    @property
    def request_path(self) -> Path:
        return self.job_dir / "request.json"

    @property
    def pid_path(self) -> Path:
        return self.job_dir / "pid.json"

    @property
    def result_path(self) -> Path:
        return self.job_dir / "result.json"

    @property
    def cancelled_path(self) -> Path:
        return self.job_dir / "cancelled"

    @property
    def log_path(self) -> Path:
        return self.job_dir / "worker.log"

    @classmethod
    def _ensure_root(cls) -> Path:
        root = _jobs_root()
        root.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(root, 0o700)
            except OSError:
                pass
        return root

    @classmethod
    def prune_stale(cls) -> None:
        root = _jobs_root()
        if not root.is_dir():
            return
        cutoff = time.time() - _JOB_TTL_SECONDS
        try:
            entries = list(root.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir() or not _JOB_ID_RE.match(entry.name):
                continue
            try:
                mtime = entry.stat().st_mtime
                result_file = entry / "result.json"
                if result_file.exists():
                    mtime = max(mtime, result_file.stat().st_mtime)
                if mtime >= cutoff:
                    continue
                job = cls(entry.name, entry)
                if not result_file.exists() and job.is_worker_alive():
                    continue
                shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue

    @classmethod
    def create(
        cls,
        *,
        prompt: str,
        effort: str,
        cwd: str | None = None,
        resume_session_id: str | None = None,
    ) -> ReviewJob:
        cls.prune_stale()
        root = cls._ensure_root()
        job_id = uuid.uuid4().hex[:12]
        job_dir = root / job_id
        job_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        if os.name != "nt":
            try:
                os.chmod(job_dir, 0o700)
            except OSError:
                pass
        job = cls(job_id=job_id, job_dir=job_dir)
        _atomic_write_json(
            job.request_path,
            {
                "job_id": job_id,
                "cwd": cwd,
                "effort": effort,
                "resume_session_id": resume_session_id,
                "prompt": prompt,
                "started_at": time.time(),
            },
        )
        return job

    @classmethod
    def open(cls, job_id: str) -> ReviewJob:
        clean = job_id.strip()
        if not _JOB_ID_RE.match(clean):
            raise ValueError(f"Invalid job_id: {job_id!r}")
        job_dir = _jobs_root() / clean
        if not job_dir.is_dir() or not (job_dir / "request.json").is_file():
            raise ValueError(f"Unknown or expired job_id: {clean}")
        return cls(job_id=clean, job_dir=job_dir)

    @classmethod
    def from_dir(cls, job_dir: Path) -> ReviewJob:
        resolved = job_dir.resolve()
        if not resolved.is_dir() or not (resolved / "request.json").is_file():
            raise ValueError(f"Invalid job directory: {job_dir}")
        return cls(job_id=resolved.name, job_dir=resolved)

    def started_at(self) -> float:
        req = _read_json(self.request_path) or {}
        val = req.get("started_at")
        return float(val) if isinstance(val, (int, float)) else time.time()

    def elapsed_seconds(self) -> int:
        return max(0, int(round(time.time() - self.started_at())))

    def worker_pid(self) -> int:
        data = _read_json(self.pid_path) or {}
        pid = data.get("worker_pid")
        return int(pid) if isinstance(pid, int) and pid > 0 else 0

    def is_worker_alive(self, proc: subprocess.Popen[bytes] | None = None) -> bool:
        if proc is not None:
            return proc.poll() is None
        pid = self.worker_pid()
        return _pid_alive(pid) if pid > 0 else False

    def read_result(self) -> dict[str, Any] | None:
        return _read_json(self.result_path)

    def spawn(self) -> subprocess.Popen[bytes]:
        script = str(Path(__file__).resolve())
        cmd = [sys.executable, "-X", "utf8", script, "_worker", str(self.job_dir)] if os.name == "nt" else [
            sys.executable,
            script,
            "_worker",
            str(self.job_dir),
        ]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        with open(self.log_path, "ab") as log_fh:
            popen_kwargs["stderr"] = log_fh
            proc = subprocess.Popen(cmd, **popen_kwargs)

        _atomic_write_json(
            self.pid_path,
            {
                "worker_pid": proc.pid,
                "started_at": self.started_at(),
            },
        )
        return proc

    def running_payload(self) -> dict[str, Any]:
        elapsed = self.elapsed_seconds()
        return {
            "status": "running",
            "job_id": self.job_id,
            "elapsed_seconds": elapsed,
            "message": (
                f"Reviewer job {self.job_id} is still running ({elapsed}s elapsed). "
                f"Run `agy-reviewer wait {self.job_id}` to keep waiting, "
                f"or `agy-reviewer cancel {self.job_id}` to abort."
            ),
        }

    def wait(self, wait_seconds: float, *, proc: subprocess.Popen[bytes] | None = None) -> dict[str, Any]:
        existing = self.read_result()
        if existing is not None:
            return existing

        deadline = time.monotonic() + max(0.0, wait_seconds)
        interrupted_sig: list[int] = []

        def _on_signal(signum: int, _frame: Any) -> None:
            interrupted_sig.append(signum)

        prev_term = signal.signal(signal.SIGTERM, _on_signal)
        prev_int = signal.signal(signal.SIGINT, _on_signal)
        try:
            while True:
                existing = self.read_result()
                if existing is not None:
                    return existing
                if interrupted_sig:
                    payload = self.running_payload()
                    payload["_exit_code"] = 128 + interrupted_sig[0]
                    return payload
                if not self.is_worker_alive(proc):
                    # Re-check once after worker exit to avoid racing atomic result write.
                    existing = self.read_result()
                    if existing is not None:
                        return existing
                    if self.cancelled_path.exists():
                        return {"status": "cancelled", "job_id": self.job_id}
                    log_tail = ""
                    try:
                        log_tail = self.log_path.read_text(encoding="utf-8", errors="replace").strip()[-1500:]
                    except OSError:
                        pass
                    detail = f": {log_tail}" if log_tail else ""
                    return {
                        "status": "failed",
                        "job_id": self.job_id,
                        "error": f"Reviewer background worker exited unexpectedly without producing a result{detail}",
                    }
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.running_payload()
                time.sleep(min(_POLL_INTERVAL_SECONDS, remaining))
        finally:
            signal.signal(signal.SIGTERM, prev_term)
            signal.signal(signal.SIGINT, prev_int)

    def cancel(self) -> dict[str, Any]:
        existing = self.read_result()
        if existing is not None:
            return {
                "status": "already_finished",
                "job_id": self.job_id,
                "final_status": existing.get("status") or "completed",
            }
        self.cancelled_path.touch(exist_ok=True)
        pid = self.worker_pid()
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        if pid > 0 and _pid_alive(pid):
            _signal_pid_tree(pid, signal.SIGTERM)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and _pid_alive(pid):
                time.sleep(0.05)
            if _pid_alive(pid):
                _signal_pid_tree(pid, sigkill)
        existing = self.read_result()
        if existing is not None:
            return {
                "status": "already_finished",
                "job_id": self.job_id,
                "final_status": existing.get("status") or "completed",
            }
        res = {"status": "cancelled", "job_id": self.job_id}
        _atomic_write_json(self.result_path, res)
        return res

    def run_worker(self) -> int:
        req = _read_json(self.request_path)
        if not req:
            _atomic_write_json(
                self.result_path,
                {"status": "failed", "job_id": self.job_id, "error": "Missing or invalid request.json"},
            )
            return 1
        try:
            cfg = resolve_reviewer_config()
            effort = str(req.get("effort") or cfg.effort)
            cwd = req.get("cwd")
            resume_session_id = req.get("resume_session_id")
            prompt = str(req.get("prompt") or "")

            cmd = build_codex_cmd(
                config=cfg,
                effort=effort,
                cwd=cwd if isinstance(cwd, str) else None,
                resume_session_id=resume_session_id if isinstance(resume_session_id, str) else None,
            )
            res = run_codex(
                cmd,
                prompt,
                cwd=cwd if isinstance(cwd, str) else None,
                config=cfg,
                same_process_group=True,
            )
            if resume_session_id and not res.get("session_id"):
                res["session_id"] = resume_session_id
            res["status"] = "completed"
            res["job_id"] = self.job_id
            res["model"] = cfg.model
            res["effort"] = effort
            if not self.cancelled_path.exists():
                _atomic_write_json(self.result_path, res)
            return 0
        except BaseException as exc:
            if not self.cancelled_path.exists() and not self.result_path.exists():
                _atomic_write_json(
                    self.result_path,
                    {
                        "status": "failed",
                        "job_id": self.job_id,
                        "error": str(exc) or exc.__class__.__name__,
                    },
                )
            return 1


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


def _effective_wait_seconds(cli_value: float | None, cfg: ReviewerConfig) -> float:
    return cfg.wait_seconds if cli_value is None else max(0.0, cli_value)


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

    job = ReviewJob.create(prompt=full_prompt, effort=effort, cwd=cwd)
    proc = job.spawn()
    return job.wait(_effective_wait_seconds(ns.wait_seconds, cfg), proc=proc)


def cmd_resume(ns: argparse.Namespace) -> dict[str, Any]:
    session_id = ns.resume.strip()
    if not session_id:
        raise ValueError("-r/--resume session_id must be non-empty.")
    message = _read_stdin_text("follow-up message")
    cfg = resolve_reviewer_config()
    effort = ns.effort or cfg.effort

    job = ReviewJob.create(prompt=message, effort=effort, resume_session_id=session_id)
    proc = job.spawn()
    return job.wait(_effective_wait_seconds(ns.wait_seconds, cfg), proc=proc)


def cmd_wait(ns: argparse.Namespace) -> dict[str, Any]:
    cfg = resolve_reviewer_config()
    job = ReviewJob.open(ns.job_id)
    return job.wait(_effective_wait_seconds(ns.wait_seconds, cfg))


def cmd_cancel(ns: argparse.Namespace) -> dict[str, Any]:
    job = ReviewJob.open(ns.job_id)
    return job.cancel()


def _format_output(res: dict[str, Any]) -> str:
    status = res.get("status")
    if status == "running":
        return (
            f"status: running\n"
            f"job_id: {res.get('job_id') or ''}\n"
            f"elapsed_seconds: {res.get('elapsed_seconds', 0)}\n"
            f"---\n"
            f"{res.get('message') or ''}"
        )
    if status == "cancelled":
        return f"status: cancelled\njob_id: {res.get('job_id') or ''}"
    if status == "already_finished":
        return (
            f"status: already_finished\n"
            f"job_id: {res.get('job_id') or ''}\n"
            f"final_status: {res.get('final_status') or 'completed'}"
        )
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
        description=(
            "Independent read-only Codex technical reviewer (reads packet/message from stdin). "
            "Also supports `agy-reviewer wait <job_id> [-w sec]` and `agy-reviewer cancel <job_id>`."
        ),
    )
    p.add_argument("-r", "--resume", help="Resume an existing reviewer session by session_id.")
    p.add_argument("-m", "--mode", choices=["design", "review", "triage"], help="Optional mode hint.")
    p.add_argument("-t", "--transcript", help="Optional path to current transcript.jsonl for raw user intent.")
    p.add_argument("-e", "--effort", choices=["low", "medium", "high", "xhigh", "max"], help="Reasoning effort.")
    p.add_argument(
        "-w",
        "--wait-seconds",
        type=float,
        default=None,
        help=f"Seconds to wait before returning running job_id (default: {int(_DEFAULT_WAIT_SECONDS)}s; 0 returns immediately).",
    )
    p.add_argument("--cwd", default=".", help="Working directory to inspect (defaults to '.').")
    return p


def _build_wait_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agy-reviewer wait", description="Wait for a running reviewer job.")
    p.add_argument("job_id", help="The job_id returned when a review exceeded its wait slice.")
    p.add_argument(
        "-w",
        "--wait-seconds",
        type=float,
        default=None,
        help=f"Seconds to wait before returning running status again (default: {int(_DEFAULT_WAIT_SECONDS)}s).",
    )
    return p


def _build_cancel_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agy-reviewer cancel", description="Cancel a running reviewer job.")
    p.add_argument("job_id", help="The job_id to abort.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] == "_worker":
            if len(args) != 2:
                raise ValueError("_worker requires <job_dir>.")
            return ReviewJob.from_dir(Path(args[1])).run_worker()
        if args and args[0] == "wait":
            res = cmd_wait(_build_wait_parser().parse_args(args[1:]))
        elif args and args[0] == "cancel":
            res = cmd_cancel(_build_cancel_parser().parse_args(args[1:]))
        else:
            ns = build_parser().parse_args(args)
            res = cmd_resume(ns) if ns.resume else cmd_start(ns)

        if res.get("status") == "failed":
            sys.stderr.write(f"Error: {res.get('error') or 'reviewer failed'}\n")
            return 1
        sys.stdout.write(_format_output(res) + "\n")
        sys.stdout.flush()
        return int(res.get("_exit_code", 0))
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
