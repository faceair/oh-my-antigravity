#!/usr/bin/env python3
"""`agy-eval` CLI: on-demand retained Python/JS eval, Chrome Relay browser, and native desktop computer use.

Auto-starts the local background runtime daemon (`src/daemon.ts`) on first use
and isolates state per `ANTIGRAVITY_CONVERSATION_ID`.
"""

from __future__ import annotations

import argparse
import base64
import errno
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DAEMON_SCRIPT = PLUGIN_ROOT / "src" / "daemon.ts"


def _state_dir() -> Path:
    raw = os.environ.get("OMP_RUNTIME_STATE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gemini" / "omp-runtime"


def _find_bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    for cand in (
        Path.home() / ".bun" / "bin" / "bun",
        Path("/opt/homebrew/bin/bun"),
        Path("/usr/local/bin/bun"),
    ):
        if cand.is_file():
            return str(cand)
    raise RuntimeError("`bun` not found in PATH or ~/.bun/bin/bun.")


def _try_connect(sock_path: Path) -> socket.socket | None:
    if not sock_path.exists():
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(str(sock_path))
        return s
    except OSError as exc:
        s.close()
        if exc.errno in (errno.ECONNREFUSED, errno.ENOENT):
            try:
                sock_path.unlink()
            except OSError:
                pass
        return None


def _connect_or_start_daemon() -> socket.socket:
    state_dir = _state_dir()
    sock_path = state_dir / "runtime.sock"
    s = _try_connect(sock_path)
    if s is not None:
        return s

    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "daemon.lock"
    with lock_path.open("a+") as lockf:
        if fcntl is not None:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX)
        try:
            s = _try_connect(sock_path)
            if s is not None:
                return s

            log_path = state_dir / "daemon.log"
            bun_bin = _find_bun()
            with log_path.open("ab") as logf:
                subprocess.Popen(
                    [bun_bin, str(DAEMON_SCRIPT)],
                    cwd=str(PLUGIN_ROOT),
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=logf,
                    start_new_session=True,
                    env={**os.environ, "OMP_RUNTIME_STATE_DIR": str(state_dir)},
                )

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                s = _try_connect(sock_path)
                if s is not None:
                    return s
                time.sleep(0.05)
        finally:
            if fcntl is not None:
                fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
    raise RuntimeError(f"Timed out waiting for runtime daemon at {sock_path} (check {state_dir / 'daemon.log'}).")


def _send_request(req: dict[str, Any]) -> dict[str, Any]:
    with _connect_or_start_daemon() as sock:
        sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        raise RuntimeError("Empty response from runtime daemon.")
    return json.loads(raw.splitlines()[0])


def _save_image_block(block: dict[str, Any]) -> str:
    mime = str(block.get("mimeType") or "image/png")
    ext = ".jpg" if "jpeg" in mime or "jpg" in mime else (".webp" if "webp" in mime else ".png")
    raw = base64.b64decode(str(block.get("data") or ""))
    fd, out_path = tempfile.mkstemp(prefix="agy-eval-", suffix=ext)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    return out_path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="agy-eval",
        description="Retained Python/JS eval, Chrome Relay browser, and native desktop computer CLI.",
    )
    p.add_argument(
        "target",
        nargs="?",
        default="py",
        choices=["py", "js", "status", "close", "install-relay"],
        help="Language (`py` default, `js`) or control action (`status`, `close`, `install-relay`).",
    )
    p.add_argument("-c", "--code", help="Inline code string (otherwise read from stdin).")
    p.add_argument("-t", "--timeout", type=float, help="Execution timeout in seconds (0 for no limit).")
    p.add_argument("--reset", action="store_true", help="Reset the kernel before executing.")
    p.add_argument("--all", action="store_true", dest="close_all", help="With `close`, close all sessions.")
    p.add_argument("--cwd", default=".", help="Working directory (defaults to '.').")
    ns = p.parse_args(argv)

    session_id = (
        os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        or f"cli-{os.getppid()}"
    )
    cwd = os.path.abspath(os.path.expanduser(ns.cwd or "."))

    try:
        if ns.target == "status":
            resp = _send_request({"op": "status", "sessionId": session_id, "cwd": cwd})
        elif ns.target == "install-relay":
            resp = _send_request({"op": "install_browser_relay", "sessionId": session_id})
        elif ns.target == "close":
            op = "close_all" if ns.close_all else "close_session"
            resp = _send_request({"op": op, "sessionId": session_id})
        else:
            code = ns.code
            if code is None:
                if sys.stdin.isatty():
                    sys.stderr.write("Error: code is required via stdin or -c.\n")
                    return 1
                code = sys.stdin.read()
            if not code.strip():
                sys.stderr.write("Error: empty code.\n")
                return 1
            req: dict[str, Any] = {
                "op": "eval",
                "sessionId": session_id,
                "language": ns.target,
                "code": code,
                "cwd": cwd,
            }
            if ns.timeout is not None:
                req["timeout"] = ns.timeout
            if ns.reset:
                req["reset"] = True
            resp = _send_request(req)
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1

    if not resp.get("ok"):
        sys.stderr.write(f"Error: {resp.get('error') or 'eval failed'}\n")
        return 1

    if "data" in resp:
        sys.stdout.write(json.dumps(resp["data"], ensure_ascii=False, indent=2) + "\n")
        return 0

    for block in resp.get("content") or []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = str(block.get("text") or "")
            if text:
                sys.stdout.write(text)
                if not text.endswith("\n"):
                    sys.stdout.write("\n")
        elif btype == "image" and block.get("data"):
            img_path = _save_image_block(block)
            sys.stdout.write(f"[image saved: {img_path}]\n")

    return 1 if resp.get("isError") else 0


if __name__ == "__main__":
    raise SystemExit(main())
