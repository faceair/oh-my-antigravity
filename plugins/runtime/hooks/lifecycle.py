#!/usr/bin/env python3
"""Lifecycle hooks for runtime plugin: inject runtime rules once per compaction epoch and notify daemon on turn boundaries."""

from __future__ import annotations

import errno
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

INJECTED_MARKER = "# Runtime (`agy-eval`)"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = PLUGIN_ROOT / "prompts" / "rules.md"
CONFIG_PATH = PLUGIN_ROOT / "runtime.json"


def _is_truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


_ENDPOINT_FILE_RE = re.compile(r"^(\d+)-(\d+)$")


def _is_pid_alive(pid: int) -> bool:
    if pid < 1:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            process_query_limited_info = 0x1000
            still_active = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(process_query_limited_info, False, pid)
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == still_active
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _has_live_relay_endpoint(endpoints_dir: Path) -> bool:
    try:
        entries = list(endpoints_dir.iterdir())
    except OSError:
        return False
    for entry in entries:
        match = _ENDPOINT_FILE_RE.match(entry.name)
        if not match:
            continue
        pid = int(match.group(1))
        port = int(match.group(2))
        if 1 <= port <= 65535 and _is_pid_alive(pid):
            return True
    return False


def _has_browser_relay() -> bool:
    if os.environ.get("OMP_BROWSER_RELAY_URL", "").strip():
        return True
    state_dir = _state_dir()
    if (state_dir / "browser-relay" / "extension" / "manifest.json").is_file():
        return True
    if _has_live_relay_endpoint(state_dir / "browser-relay" / "endpoints"):
        return True
    return _has_live_relay_endpoint(Path.home() / ".omp" / "browser-relay" / "endpoints")


def _feature_flags() -> tuple[bool, bool]:
    cfg_browser = True
    cfg_computer = True
    if CONFIG_PATH.is_file():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                if isinstance(loaded.get("browser"), bool):
                    cfg_browser = loaded["browser"]
                if isinstance(loaded.get("computer"), bool):
                    cfg_computer = loaded["computer"]
        except Exception:
            pass
    browser_enabled = False if _is_truthy_env("OMP_RUNTIME_DISABLE_BROWSER") else cfg_browser
    computer_enabled = False if _is_truthy_env("OMP_RUNTIME_DISABLE_COMPUTER") else cfg_computer
    return browser_enabled, computer_enabled


_INLINE_COND_RE = re.compile(
    r"<!--\s*if:([A-Za-z0-9_]+)\s*-->((?:(?!<!--\s*if:|<!--\s*endif\s*-->)[\s\S])*?)<!--\s*endif\s*-->"
)
_BLOCK_COND_RE = re.compile(
    r"(?m)^<!--\s*if:([A-Za-z0-9_]+)\s*-->\n((?:(?!<!--\s*if:|<!--\s*endif\s*-->)[\s\S])*?)^<!--\s*endif\s*-->\n?"
)


def _render_conditionals(text: str, flags: dict[str, bool]) -> str:
    while True:
        new_text, count = _BLOCK_COND_RE.subn(
            lambda m: m.group(2) if flags.get(m.group(1), False) else "",
            text,
        )
        if count == 0:
            new_text, count = _INLINE_COND_RE.subn(
                lambda m: m.group(2) if flags.get(m.group(1), False) else "",
                text,
            )
        if count == 0:
            break
        text = new_text
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _adapt_rules_text(text: str, *, is_windows: bool, browser_enabled: bool, computer_enabled: bool) -> str:
    flags = {
        "windows": is_windows,
        "posix": not is_windows,
        "browser": browser_enabled,
        "no_browser": not browser_enabled,
        "computer": computer_enabled,
        "both_ui": browser_enabled and computer_enabled,
        "browser_only": browser_enabled and not computer_enabled,
        "computer_only": computer_enabled and not browser_enabled,
        "any_ui": browser_enabled or computer_enabled,
        "no_ui": not browser_enabled and not computer_enabled,
    }
    return _render_conditionals(text, flags)


def _state_dir() -> Path:
    raw = os.environ.get("OMP_RUNTIME_STATE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gemini" / "omp-runtime"


def _safe_session_key(conv_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", conv_id)[:120]
    return cleaned or "default"


def _read_prev_snapshot(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(path.parent, 0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        pass


def _resolve_cwd_and_model(payload: dict[str, Any]) -> tuple[str, str]:
    cwd = str(payload.get("cwd") or "").strip()
    if not cwd:
        workspaces = payload.get("workspacePaths")
        if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str):
            cwd = workspaces[0]
    model_name = str(payload.get("modelName") or "auto").strip() or "auto"
    return cwd, model_name


def _notify_daemon(message: dict[str, Any]) -> None:
    state_dir = _state_dir()
    use_tcp = (
        os.environ.get("OMP_RUNTIME_TRANSPORT", "").strip().lower() == "tcp"
        or os.name == "nt"
        or not hasattr(socket, "AF_UNIX")
    )
    if use_tcp:
        ep_path = state_dir / "runtime.endpoint.json"
        if not ep_path.is_file():
            return
        try:
            info = json.loads(ep_path.read_text(encoding="utf-8"))
            payload = {**message, "token": str(info["token"])}
            raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.25)
                s.connect((str(info["host"]), int(info["port"])))
                s.sendall(raw)
        except Exception:
            pass
        return

    sock_path = state_dir / "runtime.sock"
    if not sock_path.exists():
        return
    raw = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            s.connect(str(sock_path))
            s.sendall(raw)
    except OSError as exc:
        if exc.errno in (errno.ECONNREFUSED, errno.ENOENT):
            try:
                sock_path.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _transcript_epoch_state(transcript_path: Any, marker: str) -> tuple[int, bool]:
    """Return (checkpoint_count, has_marker_after_last_checkpoint) from transcript.jsonl."""
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return 0, False
    p = Path(transcript_path.strip())
    if not p.is_file():
        return 0, False
    checkpoints = 0
    has_marker = False
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"CHECKPOINT"' not in line and '"SYSTEM_MESSAGE"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_type = obj.get("type")
                if step_type == "CHECKPOINT":
                    checkpoints += 1
                    has_marker = False
                elif step_type == "SYSTEM_MESSAGE" and marker in str(obj.get("content") or ""):
                    has_marker = True
    except OSError:
        pass
    return checkpoints, has_marker


def _prev_injected_epoch(prev: dict[str, Any]) -> int:
    raw = prev.get("rulesInjectedEpoch")
    if isinstance(raw, int):
        return raw
    return 0 if prev.get("rulesInjected") else -1


def _maybe_build_rules_injection(payload: dict[str, Any], prev: dict[str, Any]) -> tuple[str | None, int]:
    prev_epoch = _prev_injected_epoch(prev)
    epoch, has_marker = _transcript_epoch_state(payload.get("transcriptPath"), INJECTED_MARKER)
    if epoch == 0 and payload.get("invocationNum", 0) != 0:
        return None, prev_epoch
    if has_marker or prev_epoch >= epoch:
        return None, max(prev_epoch, epoch if has_marker else prev_epoch)
    if not RULES_PATH.is_file():
        return None, prev_epoch
    try:
        text = RULES_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None, prev_epoch
    if not text:
        return None, prev_epoch
    browser_enabled, computer_enabled = _feature_flags()
    browser_rules_enabled = browser_enabled and _has_browser_relay()
    text = _adapt_rules_text(
        text,
        is_windows=(os.name == "nt"),
        browser_enabled=browser_rules_enabled,
        computer_enabled=computer_enabled,
    )
    return text, epoch


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return

    if not isinstance(payload, dict):
        print("{}")
        return

    event = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or "").strip() or "default"
    snap_path = _state_dir() / "sessions" / f"{_safe_session_key(conv_id)}.json"
    prev = _read_prev_snapshot(snap_path)
    cwd, model_name = _resolve_cwd_and_model(payload)

    if event == "PreInvocation":
        prev_in_flight = bool(prev.get("turnInFlight"))
        begin_turn = not prev_in_flight
        rules_text, injected_epoch = _maybe_build_rules_injection(payload, prev)

        snap = {
            "sessionId": conv_id,
            "cwd": cwd or str(prev.get("cwd") or ""),
            "modelName": model_name,
            "turnInFlight": True,
            "rulesInjected": injected_epoch >= 0,
            "rulesInjectedEpoch": injected_epoch,
            "updatedAt": time.time(),
        }
        _atomic_write_json(snap_path, snap)
        _notify_daemon(
            {
                "op": "turn_start",
                "sessionId": conv_id,
                "cwd": snap["cwd"],
                "modelName": snap["modelName"],
                "beginTurn": begin_turn,
            }
        )
        if rules_text:
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": rules_text}}]}, ensure_ascii=False))
        else:
            print("{}")
        return

    if event == "Stop":
        fully_idle = payload.get("fullyIdle") is True
        reason = str(payload.get("terminationReason") or "")
        if fully_idle or reason in ("USER_CANCELED", "ERROR"):
            snap = {
                "sessionId": conv_id,
                "cwd": cwd or str(prev.get("cwd") or ""),
                "modelName": model_name,
                "turnInFlight": False,
                "rulesInjected": bool(prev.get("rulesInjected")),
                "rulesInjectedEpoch": _prev_injected_epoch(prev),
                "updatedAt": time.time(),
            }
            _atomic_write_json(snap_path, snap)
            _notify_daemon(
                {
                    "op": "turn_end",
                    "sessionId": conv_id,
                    "reason": reason,
                }
            )
        print("{}")
        return

    print("{}")


if __name__ == "__main__":
    main()
