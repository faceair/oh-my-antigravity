#!/usr/bin/env python3
"""Lifecycle hooks for runtime plugin: inject runtime rules once and notify daemon on turn boundaries."""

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

INJECTED_MARKER = "## Runtime (`agy-eval`)"
RULES_PATH = Path(__file__).resolve().parent.parent / "prompts" / "runtime_rules.md"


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


def _maybe_build_rules_injection(payload: dict[str, Any], prev: dict[str, Any]) -> str | None:
    if payload.get("invocationNum", 0) != 0:
        return None
    if prev.get("rulesInjected"):
        return None
    transcript_path = payload.get("transcriptPath")
    if isinstance(transcript_path, str) and transcript_path.strip():
        p = Path(transcript_path.strip())
        if p.is_file():
            try:
                if INJECTED_MARKER in p.read_text(encoding="utf-8", errors="replace"):
                    return None
            except OSError:
                pass
    if not RULES_PATH.is_file():
        return None
    try:
        text = RULES_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return text or None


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
        rules_text = _maybe_build_rules_injection(payload, prev)

        snap = {
            "sessionId": conv_id,
            "cwd": cwd or str(prev.get("cwd") or ""),
            "modelName": model_name,
            "turnInFlight": True,
            "rulesInjected": bool(prev.get("rulesInjected") or rules_text),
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
