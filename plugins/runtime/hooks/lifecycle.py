#!/usr/bin/env python3
"""Lifecycle hooks for omp-runtime: host-bound session routing and multi-instance turn lifecycle."""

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

TARGET_SERVERS = {"runtime_eval", "runtime", "eval", "omp-runtime_host", "omp-runtime", "omp_runtime", "host"}
TARGET_TOOLS = {"eval", "runtime_status"}
INJECTED_MARKER = "## Runtime (`runtime_eval`)"
RULES_PATH = Path(__file__).resolve().parent.parent / "prompts" / "runtime_rules.md"


def _is_parent_agent_message(obj: dict[str, Any]) -> bool:
    if obj.get("type") != "SYSTEM_MESSAGE":
        return False
    content = str(obj.get("content") or "")
    body = content.split("<SYSTEM_MESSAGE>\n", 1)[-1]
    return body.startswith("[Message]") and "sender=" in body[:160]


def _is_user_session(transcript_path: str | None, last_user_input: str | None = None) -> bool:
    if isinstance(transcript_path, str) and transcript_path.strip():
        p = Path(transcript_path.strip())
        if p.is_file() and p.stat().st_size > 0:
            try:
                with p.open("r", encoding="utf-8", errors="replace") as f:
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
                        if _is_parent_agent_message(obj):
                            return False
                        if obj.get("type") == "USER_INPUT":
                            return True
                return False
            except OSError:
                pass
    return bool(isinstance(last_user_input, str) and last_user_input.strip())


def _maybe_build_rules_injection(payload: dict[str, Any], prev: dict[str, Any]) -> str | None:
    if payload.get("invocationNum", 0) != 0:
        return None
    if prev.get("rulesInjected"):
        return None
    transcript_path = payload.get("transcriptPath")
    if not _is_user_session(transcript_path, payload.get("lastUserInput")):
        return None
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
        os.chmod(path.parent, 0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
        try:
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


def _broadcast_control_message(message: dict[str, Any]) -> None:
    sockets_dir = _state_dir() / "sockets"
    if not sockets_dir.is_dir():
        return
    raw = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    for sock_path in list(sockets_dir.glob("mcp-*.sock")):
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


def _build_session_overwrite(tool_call: dict[str, Any], conv_id: str) -> dict[str, Any] | None:
    if not conv_id:
        return None
    name = str(tool_call.get("name") or "")
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return None

    if name in ("call_mcp_tool", "generic"):
        server = str(args.get("ServerName") or args.get("serverName") or "")
        tool_name = str(args.get("ToolName") or args.get("toolName") or "")
        if server not in TARGET_SERVERS or tool_name not in TARGET_TOOLS:
            return None
        arg_key = "Arguments" if "Arguments" in args else ("arguments" if "arguments" in args else "Arguments")
        raw_inner = args.get(arg_key)
        was_string = isinstance(raw_inner, str)
        if was_string:
            try:
                inner = json.loads(raw_inner) if raw_inner.strip() else {}
            except Exception:
                return None
        elif isinstance(raw_inner, dict):
            inner = dict(raw_inner)
        elif raw_inner is None:
            inner = {}
        else:
            return None

        if not isinstance(inner, dict):
            return None
        if inner.get("session_id") == conv_id:
            return None
        inner["session_id"] = conv_id
        return {arg_key: json.dumps(inner, ensure_ascii=False) if was_string else inner}

    if name in (
        "runtime_eval_eval",
        "runtime_eval_runtime_status",
        "omp-runtime_host_eval",
        "omp_runtime_eval",
        "omp-runtime_host_runtime_status",
    ):
        if args.get("session_id") == conv_id:
            return None
        return {"session_id": conv_id}

    return None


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
        _broadcast_control_message(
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

    if event == "PreToolUse":
        snap = {
            "sessionId": conv_id,
            "cwd": cwd or str(prev.get("cwd") or ""),
            "modelName": model_name,
            "turnInFlight": True,
            "rulesInjected": bool(prev.get("rulesInjected")),
            "updatedAt": time.time(),
        }
        _atomic_write_json(snap_path, snap)
        tool_call = payload.get("toolCall")
        overwrite = _build_session_overwrite(tool_call, conv_id) if isinstance(tool_call, dict) else None
        out: dict[str, Any] = {"decision": "allow"}
        if overwrite:
            out["overwrite"] = overwrite
        print(json.dumps(out, ensure_ascii=False))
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
            _broadcast_control_message(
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
