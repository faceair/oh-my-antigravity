"""Shared helpers for memory hooks and MCP store server."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


MAX_RECORDED_SESSIONS = 500


def get_memory_root() -> Path:
    return Path(os.environ.get("MEMORY_ROOT", str(Path.home() / ".gemini" / "memory"))).expanduser()


def _find_git_root(path: Path) -> Path | None:
    cur = path if path.is_dir() else path.parent
    while True:
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def _derive_short_name(canonical: str, projects_dir: Path) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(canonical).name).strip("-") or "root"
    cand = projects_dir / base
    if not cand.exists():
        return base
    meta_file = cand / "meta.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if meta.get("workspace") == canonical:
                return base
        except Exception:
            pass
    digest = hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:4]
    return f"{base}-{digest}"


def resolve_project_dir(
    workspace_paths: list[str] | None,
    cwd: str | None,
    memory_root: Path | None = None,
) -> tuple[str | None, Path | None]:
    """Resolve canonical workspace path and its clean short-name project memory directory."""
    root = memory_root or get_memory_root()
    projects_dir = root / "projects"

    candidates = [p.strip() for p in (workspace_paths or []) if isinstance(p, str) and p.strip()]
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(cwd.strip())
    if not candidates:
        return None, None

    meta_map: dict[str, Path] = {}
    if projects_dir.is_dir():
        for d in projects_dir.iterdir():
            if not d.is_dir():
                continue
            mf = d / "meta.json"
            if mf.is_file():
                try:
                    ws = json.loads(mf.read_text(encoding="utf-8")).get("workspace")
                    if isinstance(ws, str) and ws:
                        meta_map[ws] = d
                except Exception:
                    pass

    parsed: list[tuple[Path, Path | None]] = []
    for raw in candidates:
        raw_path = Path(raw).expanduser()
        try:
            resolved = raw_path.resolve()
        except OSError:
            resolved = raw_path
        parsed.append((resolved, _find_git_root(resolved)))

    # Prefer the first existing non-root candidate, then any existing candidate, then candidates[0].
    chosen_resolved, chosen_git = next(
        ((r, g) for r, g in parsed if r.exists() and r != r.parent),
        next(((r, g) for r, g in parsed if r.exists()), parsed[0]),
    )
    if meta_map:
        cur = chosen_resolved
        stop_at = chosen_git if chosen_git is not None else chosen_resolved
        while True:
            if str(cur) in meta_map:
                return str(cur), meta_map[str(cur)]
            if cur == stop_at or cur.parent == cur:
                break
            cur = cur.parent

    canonical = str(chosen_git if chosen_git is not None else chosen_resolved)
    name = _derive_short_name(canonical, projects_dir)
    return canonical, projects_dir / name


def atomic_write(target: Path, content: str) -> None:
    """Atomically write UTF-8 text to target, raising on I/O errors."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON to path; fail silently on I/O errors."""
    try:
        atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        pass


def _file_lock(lock_path: Path):
    """Best-effort cross-process exclusive file lock for short read-modify-write sections."""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = lock_path.open("a+b")
        locked = False
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                locked = True
        except Exception:
            pass
        try:
            yield
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            fh.close()

    return _cm()


def record_session(
    conversation_id: str | None,
    workspace: str | None,
    transcript_path: str | None,
    event_name: str,
    memory_root: Path | None = None,
    project_name: str | None = None,
) -> None:
    """Upsert a session entry into capped state/sessions.json; fail silently on I/O errors."""
    if not conversation_id or not transcript_path:
        return
    root = memory_root or get_memory_root()
    sessions_file = root / "state" / "sessions.json"
    try:
        with _file_lock(sessions_file.with_suffix(".lock")):
            data: dict[str, dict[str, Any]] = {}
            if sessions_file.is_file():
                try:
                    loaded = json.loads(sessions_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = {k: v for k, v in loaded.items() if isinstance(k, str) and isinstance(v, dict)}
                except Exception:
                    data = {}
            data.pop(conversation_id, None)
            data[conversation_id] = {
                "conversationId": conversation_id,
                "workspace": workspace,
                "project": project_name,
                "transcriptPath": transcript_path,
                "event": event_name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            if len(data) > MAX_RECORDED_SESSIONS:
                data = dict(list(data.items())[-MAX_RECORDED_SESSIONS:])
            atomic_write_json(sessions_file, data)
    except Exception:
        pass
