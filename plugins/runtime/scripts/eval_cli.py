#!/usr/bin/env python3
"""`agy-eval` CLI: on-demand retained Bun JS eval, LSP, Chrome Relay browser, and native desktop computer use.

Auto-starts the local background runtime daemon (`src/daemon.ts`) on first use
and isolates state per `ANTIGRAVITY_CONVERSATION_ID`.
Supports Unix sockets on macOS/Linux and authenticated localhost TCP on Windows.
"""

from __future__ import annotations

import argparse
import base64
import errno
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]
try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]
import json
import locale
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


def _use_tcp() -> bool:
    env_t = os.environ.get("OMP_RUNTIME_TRANSPORT", "").strip().lower()
    return env_t == "tcp" or os.name == "nt" or not hasattr(socket, "AF_UNIX")


def _find_bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    candidates = [
        Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun"),
        Path("/opt/homebrew/bin/bun"),
        Path("/usr/local/bin/bun"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    raise RuntimeError("`bun` not found in PATH or ~/.bun/bin.")


def _try_connect_unix(sock_path: Path) -> tuple[socket.socket, str | None] | None:
    if not sock_path.exists():
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(str(sock_path))
        return s, None
    except OSError as exc:
        s.close()
        if exc.errno in (errno.ECONNREFUSED, errno.ENOENT):
            try:
                sock_path.unlink()
            except OSError:
                pass
        return None


def _try_connect_tcp(endpoint_path: Path) -> tuple[socket.socket, str | None] | None:
    if not endpoint_path.is_file():
        return None
    try:
        info = json.loads(endpoint_path.read_text(encoding="utf-8"))
        host = str(info["host"])
        port = int(info["port"])
        token = str(info["token"])
    except Exception:
        return None
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(1.0)
        s.connect((host, port))
        s.settimeout(None)
        return s, token
    except OSError:
        s.close()
        try:
            endpoint_path.unlink()
        except OSError:
            pass
        return None


def _try_connect(state_dir: Path) -> tuple[socket.socket, str | None] | None:
    if _use_tcp():
        return _try_connect_tcp(state_dir / "runtime.endpoint.json")
    return _try_connect_unix(state_dir / "runtime.sock")


def _acquire_file_lock(lockf: Any) -> None:
    if fcntl is not None:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX)
    elif msvcrt is not None:
        lockf.seek(0)
        msvcrt.locking(lockf.fileno(), msvcrt.LK_LOCK, 1)


def _release_file_lock(lockf: Any) -> None:
    if fcntl is not None:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        try:
            lockf.seek(0)
            msvcrt.locking(lockf.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


def _spawn_daemon(state_dir: Path) -> None:
    log_path = state_dir / "daemon.log"
    bun_bin = _find_bun()
    env = {**os.environ, "OMP_RUNTIME_STATE_DIR": str(state_dir)}
    if os.name == "nt":
        target_key = next((k for k in env if k.upper() == "NO_PROXY"), "NO_PROXY")
        existing = [v.strip() for v in env.get(target_key, "").split(",") if v.strip()]
        if "*" not in existing:
            for item in ("127.0.0.1", "localhost"):
                if item not in existing:
                    existing.append(item)
            env[target_key] = ",".join(existing)
    else:
        for key in ("NO_PROXY", "no_proxy"):
            existing = [v.strip() for v in env.get(key, "").split(",") if v.strip()]
            if "*" in existing:
                continue
            for item in ("127.0.0.1", "localhost"):
                if item not in existing:
                    existing.append(item)
            env[key] = ",".join(existing)
    if _use_tcp():
        env["OMP_RUNTIME_TRANSPORT"] = "tcp"
    popen_kwargs: dict[str, Any] = {
        "cwd": str(PLUGIN_ROOT),
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    with log_path.open("ab") as logf:
        popen_kwargs["stdout"] = logf
        popen_kwargs["stderr"] = logf
        subprocess.Popen([bun_bin, str(DAEMON_SCRIPT)], **popen_kwargs)


def _connect_or_start_daemon() -> tuple[socket.socket, str | None]:
    state_dir = _state_dir()
    conn = _try_connect(state_dir)
    if conn is not None:
        return conn

    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "daemon.lock"
    with lock_path.open("a+b") as lockf:
        if lockf.tell() == 0:
            lockf.write(b"\0")
            lockf.flush()
        _acquire_file_lock(lockf)
        try:
            conn = _try_connect(state_dir)
            if conn is not None:
                return conn
            _spawn_daemon(state_dir)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                conn = _try_connect(state_dir)
                if conn is not None:
                    return conn
                time.sleep(0.05)
        finally:
            _release_file_lock(lockf)
    raise RuntimeError(f"Timed out waiting for runtime daemon in {state_dir} (check {state_dir / 'daemon.log'}).")


def _send_request(req: dict[str, Any]) -> dict[str, Any]:
    sock, token = _connect_or_start_daemon()
    if token is not None:
        req = {**req, "token": token}
    with sock:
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


def _read_stdin_text() -> str:
    buf = getattr(sys.stdin, "buffer", None)
    return _decode_stdin_bytes(buf.read()) if buf is not None else sys.stdin.read()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="agy-eval",
        description="Retained Bun JS eval, LSP, Chrome Relay browser, and native desktop computer CLI.",
    )
    p.add_argument(
        "target",
        nargs="?",
        default="js",
        choices=["js", "status", "close", "install-relay"],
        help="Action: run JS (default; optional `js` keyword) or control (`status`, `close`, `install-relay`).",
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
                code = _read_stdin_text()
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
