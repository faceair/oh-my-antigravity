#!/usr/bin/env python3
"""Prepare compacted session transcripts for two-phase memory consolidation."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "mcp"))
from memory_server import redact_secrets  # noqa: E402

MEMORY_ROOT = Path(os.environ.get("MEMORY_ROOT", str(Path.home() / ".gemini" / "memory"))).expanduser()
STATE_DIR = MEMORY_ROOT / "state"
SESSIONS_PATH = STATE_DIR / "sessions.json"
LEGACY_SESSIONS_PATH = STATE_DIR / "sessions.jsonl"
WATERMARK_PATH = STATE_DIR / "watermark.json"

MAX_SESSION_CHARS = 16000
MAX_USER_MSG_CHARS = 1200
MAX_ASSISTANT_MSG_CHARS = 1500
MIN_ASSISTANT_MSG_CHARS = 160
MAX_AGE_DAYS = 30.0
DEFAULT_PENDING_DIR = STATE_DIR / "pending"
COMMITS_SNAPSHOT_NAME = "_commits.json"
REF_TOKEN_RE = re.compile(r"`([^`\s]{2,160})`|\(([^)\s]{2,160})\)")
PATH_EXT_RE = re.compile(r"\.(?:md|go|ts|tsx|js|mjs|jsx|py|rs|swift|json|ya?ml|toml|sh|ps1|sql|txt|cfg|conf|ini|dockerfile)$", re.IGNORECASE)
ALWAYS_WATCH_REFS = ("AGENTS.md", "CLAUDE.md")
MAX_CHANGED_REFS = 30


def _git_head(ws: Path) -> str | None:
    if not (ws / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        sha = proc.stdout.strip()
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    except Exception:
        pass
    return None


def _extract_memory_refs(memory_md: Path) -> set[str]:
    """Extract repo-relative file/directory references mentioned in MEMORY.md."""
    if not memory_md.is_file():
        return set()
    try:
        text = memory_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    refs: set[str] = set()
    for m in REF_TOKEN_RE.finditer(text):
        tok = (m.group(1) or m.group(2) or "").strip().strip("`\"'").rstrip(".,;:")
        if not tok or "://" in tok or tok.startswith(("/", "~", "../", "./", "-", "$")):
            continue
        if any(ch in tok for ch in ("*", "?", "{", "}", "<", ">", " ")):
            continue
        # Strip optional :line or #anchor suffix
        tok = re.sub(r"(?::\d+(?:-\d+)?|#[^\s]+)$", "", tok)
        if not tok:
            continue
        if "/" in tok or PATH_EXT_RE.search(tok):
            refs.add(tok.rstrip("/"))
    return refs


def _detect_changed_refs(project_dir: Path, ws: Path, head: str | None) -> list[dict[str, str]]:
    """Return git diff entries since meta.json's lastCommit that match MEMORY.md refs or AGENTS/CLAUDE.md."""
    if not head:
        return []
    mf = project_dir / "meta.json"
    if not mf.is_file():
        return []
    try:
        last_commit = json.loads(mf.read_text(encoding="utf-8")).get("lastCommit")
    except Exception:
        return []
    if not isinstance(last_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", last_commit) or last_commit == head:
        return []

    watched = _extract_memory_refs(project_dir / "MEMORY.md") | set(ALWAYS_WATCH_REFS)
    try:
        proc = subprocess.run(
            ["git", "diff", "--name-status", f"{last_commit}..{head}"],
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except Exception:
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []

    hits: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0][0]  # M, D, A, R, C
        paths = parts[1:3] if status in ("R", "C") and len(parts) >= 3 else [parts[1]]
        matched = False
        for p in paths:
            p_norm = p.replace("\\", "/").strip("/")
            if p_norm in watched or any(p_norm.startswith(w + "/") for w in watched):
                matched = True
                break
        if matched:
            display_path = f"{paths[0]} -> {paths[1]}" if len(paths) == 2 else paths[0]
            key = (status, display_path)
            if key not in seen:
                seen.add(key)
                hits.append({"status": status, "path": display_path})
                if len(hits) >= MAX_CHANGED_REFS:
                    break
    return hits


def _stamp_project_commits(out_dir: Path | None) -> list[str]:
    """Update meta.json lastCommit for consolidated projects (and seed any project missing lastCommit)."""
    projects_dir = MEMORY_ROOT / "projects"
    if not projects_dir.is_dir():
        return []
    pending_commits: dict[str, str] = {}
    snap_path = (out_dir or DEFAULT_PENDING_DIR) / COMMITS_SNAPSHOT_NAME
    if snap_path.is_file():
        try:
            loaded = json.loads(snap_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                pending_commits = {k: v for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}
        except Exception:
            pass
        snap_path.unlink(missing_ok=True)

    stamped: list[str] = []
    for d in sorted(projects_dir.iterdir()):
        if not d.is_dir() or not (d / "MEMORY.md").is_file():
            continue
        mf = d / "meta.json"
        if not mf.is_file():
            continue
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(meta, dict):
            continue
        ws_str = meta.get("workspace")
        if not isinstance(ws_str, str) or not ws_str:
            continue
        new_sha = pending_commits.get(d.name)
        if not new_sha and not meta.get("lastCommit"):
            new_sha = _git_head(Path(ws_str))
        if new_sha and meta.get("lastCommit") != new_sha:
            meta["lastCommit"] = new_sha
            mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            stamped.append(d.name)
    return stamped


def load_watermark() -> float:
    if not WATERMARK_PATH.is_file():
        return 0.0
    try:
        data = json.loads(WATERMARK_PATH.read_text(encoding="utf-8"))
        return float(data.get("lastProcessedMtime", 0.0))
    except Exception:
        return 0.0


def save_watermark(mtime: float) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "lastProcessedMtime": mtime,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    WATERMARK_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _normalize_ws_path(ws: str) -> str:
    return os.path.normcase(ws).replace("\\", "/").rstrip("/") if ws else ""


def _tmp_prefixes() -> tuple[str, ...]:
    tmp_root = _normalize_ws_path(os.path.realpath(tempfile.gettempdir()))
    return tuple(dict.fromkeys(p for p in ("/tmp", "/private/tmp", tmp_root) if p))


def _is_ephemeral_workspace(project_name: str, ws: str, tmp_prefixes: tuple[str, ...]) -> bool:
    ws_slash = _normalize_ws_path(ws)
    if project_name == "tmp":
        return True
    if not ws_slash:
        return False
    if (
        any(ws_slash == p or ws_slash.startswith(p + "/") for p in tmp_prefixes)
        or ws_slash.endswith("/appdata/local/temp")
        or "/appdata/local/temp/" in ws_slash
    ):
        return True
    # Sessions launched inside Antigravity's scratch/brain directories are ephemeral.
    if "/.gemini/antigravity/brain/" in ws_slash or ws_slash.endswith("/.gemini/antigravity/brain"):
        return True
    return False


def _extract_user_text(raw: str) -> str:
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.DOTALL)
    return (m.group(1) if m else raw).strip()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 4:
        return text[:limit].rstrip()
    return text[: limit - 3].rstrip() + "..."


def _fit_user_lines(user_lines: list[str], budget: int) -> list[str]:
    total = sum(len(x) for x in user_lines) + max(0, len(user_lines) - 1)
    if total <= budget:
        return user_lines
    marker = "... [earlier user turns omitted] ..."
    kept_head: list[str] = []
    kept_tail: list[str] = []
    avail = max(0, budget - len(marker) - 2)
    head_budget = avail // 3
    tail_budget = avail - head_budget
    used = 0
    for line in user_lines:
        add = len(line) + (1 if kept_head else 0)
        if used + add > head_budget:
            break
        kept_head.append(line)
        used += add
    used = 0
    for line in reversed(user_lines[len(kept_head) :]):
        add = len(line) + (1 if kept_tail else 0)
        if used + add > tail_budget:
            break
        kept_tail.append(line)
        used += add
    kept_tail.reverse()
    if kept_head and kept_tail:
        return kept_head + [marker] + kept_tail
    return kept_head or kept_tail or [_clip(user_lines[-1], budget)]


def compact_transcript(transcript_path: Path) -> str:
    """Compact a transcript into turn-level [USER] + settled [ASSISTANT] pairs, prioritizing all user turns."""
    rows_by_step: dict[int, dict[str, Any]] = {}
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                step = obj.get("step_index")
                if isinstance(step, int):
                    rows_by_step[step] = obj
    except OSError:
        return ""

    # Group into turns: each USER_INPUT opens a turn; keep only the final non-empty
    # PLANNER_RESPONSE text of that turn so intermediate progress chatter is dropped.
    turns: list[tuple[str | None, str | None]] = []
    cur_user: str | None = None
    cur_asst: str | None = None
    saw_user = False
    for step in sorted(rows_by_step):
        obj = rows_by_step[step]
        t = obj.get("type")
        if t == "USER_INPUT":
            txt = _extract_user_text(str(obj.get("content") or ""))
            if not txt:
                continue
            saw_user = True
            if cur_user is not None or cur_asst is not None:
                turns.append((cur_user, cur_asst))
            cur_user = _clip(txt, MAX_USER_MSG_CHARS)
            cur_asst = None
        elif t == "PLANNER_RESPONSE":
            resp = obj.get("content") or obj.get("response") or ""
            if isinstance(resp, str) and resp.strip():
                cur_asst = resp.strip()

    if not saw_user:
        return ""
    if cur_user is not None or cur_asst is not None:
        turns.append((cur_user, cur_asst))

    # Redact secrets upfront so budget accounting reflects final output length.
    redacted_turns: list[tuple[str | None, str | None]] = [
        (redact_secrets(u) if u else None, redact_secrets(a) if a else None) for u, a in turns
    ]

    user_entries = [(i, f"[USER] {u}") for i, (u, _) in enumerate(redacted_turns) if u]
    asst_indices = [i for i, (_, a) in enumerate(redacted_turns) if a]

    # Always reserve space for user messages first (up to MAX_SESSION_CHARS);
    # distribute remaining budget across settled assistant replies, favoring newer turns when tight.
    user_cost = sum(len(line) + 1 for _, line in user_entries)
    remaining = MAX_SESSION_CHARS - user_cost
    asst_text_by_idx: dict[int, str] = {}

    if asst_indices and remaining >= MIN_ASSISTANT_MSG_CHARS:
        prefix_len = len("[ASSISTANT] ") + 1
        uniform = (remaining // len(asst_indices)) - prefix_len
        if uniform >= MIN_ASSISTANT_MSG_CHARS:
            per_cap = min(MAX_ASSISTANT_MSG_CHARS, uniform)
            # First pass: take up to per_cap; redistribute unused slack from shorter replies.
            chosen = {i: _clip(redacted_turns[i][1] or "", per_cap) for i in asst_indices}
            used = sum(len(v) + prefix_len for v in chosen.values())
            slack = remaining - used
            if slack > 100:
                for i in reversed(asst_indices):
                    full = redacted_turns[i][1] or ""
                    cur = chosen[i]
                    if len(full) <= len(cur):
                        continue
                    grow_to = min(MAX_ASSISTANT_MSG_CHARS, len(full), len(cur) + slack)
                    if grow_to > len(cur):
                        chosen[i] = _clip(full, grow_to)
                        slack -= len(chosen[i]) - len(cur)
                        if slack <= 0:
                            break
            asst_text_by_idx = chosen
        else:
            # Tight budget: keep the most recent settled assistant replies that fit.
            budget_left = remaining
            target_cap = min(MAX_ASSISTANT_MSG_CHARS, 600)
            for i in reversed(asst_indices):
                allow = min(target_cap, budget_left - prefix_len)
                if allow < MIN_ASSISTANT_MSG_CHARS:
                    break
                clipped = _clip(redacted_turns[i][1] or "", allow)
                asst_text_by_idx[i] = clipped
                budget_left -= len(clipped) + prefix_len

    if user_cost > MAX_SESSION_CHARS:
        return "\n".join(_fit_user_lines([line for _, line in user_entries], MAX_SESSION_CHARS))

    out_lines: list[str] = []
    for i, (u, _) in enumerate(redacted_turns):
        if u:
            out_lines.append(f"[USER] {u}")
        if i in asst_text_by_idx:
            out_lines.append(f"[ASSISTANT] {asst_text_by_idx[i]}")
    return "\n".join(out_lines)


def load_sessions() -> dict[str, dict[str, Any]]:
    latest_by_conv: dict[str, dict[str, Any]] = {}
    if LEGACY_SESSIONS_PATH.is_file():
        try:
            with LEGACY_SESSIONS_PATH.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict):
                        cid = ev.get("conversationId")
                        if isinstance(cid, str) and cid:
                            latest_by_conv[cid] = ev
        except OSError:
            pass
    if SESSIONS_PATH.is_file():
        try:
            data = json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for cid, ev in data.items():
                    if isinstance(cid, str) and cid and isinstance(ev, dict):
                        latest_by_conv[cid] = ev
        except Exception:
            pass
    return latest_by_conv


def prune_missing_projects() -> list[dict[str, str]]:
    projects_dir = MEMORY_ROOT / "projects"
    if not projects_dir.is_dir():
        return []
    tmp_prefixes = _tmp_prefixes()
    pruned: list[dict[str, str]] = []
    for d in sorted(projects_dir.iterdir()):
        if not d.is_dir():
            continue
        ws = ""
        mf = d / "meta.json"
        if mf.is_file():
            try:
                val = json.loads(mf.read_text(encoding="utf-8")).get("workspace")
                if isinstance(val, str):
                    ws = val
            except Exception:
                pass
        is_tmp = _is_ephemeral_workspace(d.name, ws, tmp_prefixes)
        is_missing = bool(ws) and not Path(ws).is_dir()
        if is_tmp or is_missing:
            shutil.rmtree(d)
            pruned.append({"project": d.name, "workspace": ws})
    return pruned


def _write_pending_dir(
    out_dir: Path,
    grouped: dict[str, list[dict[str, Any]]],
    git_meta: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.json"):
        stale.unlink(missing_ok=True)
    manifest: dict[str, dict[str, Any]] = {}
    commits_snapshot: dict[str, str] = {}
    for project in sorted(grouped):
        sessions = sorted(grouped[project], key=lambda s: s["mtime"])
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", project).strip("-") or "project"
        target = out_dir / f"{safe_name}.json"
        target.write_text(json.dumps(sessions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        entry: dict[str, Any] = {
            "sessions": len(sessions),
            "chars": sum(len(s["transcript"]) for s in sessions),
            "path": str(target),
        }
        gmeta = git_meta.get(project) or {}
        if gmeta.get("headCommit"):
            commits_snapshot[project] = gmeta["headCommit"]
        if gmeta.get("changedRefs"):
            entry["changedRefs"] = gmeta["changedRefs"]
        manifest[project] = entry
    if commits_snapshot:
        (out_dir / COMMITS_SNAPSHOT_NAME).write_text(
            json.dumps(commits_snapshot, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare pending sessions for memory consolidation.")
    parser.add_argument("--min-idle-hours", type=float, default=0.0, help="Skip sessions modified more recently than N hours")
    parser.add_argument("--prune-missing", action="store_true", help="Delete project memories for /tmp, brain-scratch, or missing workspace directories")
    parser.add_argument("--out-dir", type=Path, help="Write per-project JSON files to this directory and print only a compact manifest")
    parser.add_argument("--all", action="store_true", help="Ignore watermark and min-idle-hours to collect all retained sessions for a full rebuild")
    parser.add_argument("--mark-done", type=float, help="Advance watermark.json to this epoch timestamp, stamp project lastCommit, and exit")
    args = parser.parse_args()

    if args.mark_done is not None:
        save_watermark(args.mark_done)
        stamped = _stamp_project_commits(args.out_dir.expanduser() if args.out_dir else None)
        print(json.dumps({"markedDone": args.mark_done, "stampedCommits": stamped}))
        return

    pruned: list[dict[str, str]] = prune_missing_projects() if args.prune_missing else []

    latest_by_conv = load_sessions()
    if not latest_by_conv:
        out: dict[str, Any] = {"projects": {}, "maxMtime": 0.0}
        if args.prune_missing:
            out["prunedProjects"] = pruned
        if args.out_dir:
            _write_pending_dir(args.out_dir.expanduser(), {}, {})
            out["outDir"] = str(args.out_dir.expanduser())
        print(json.dumps(out))
        return

    watermark = 0.0 if args.all else load_watermark()
    now = time.time()
    min_idle_sec = 0.0 if args.all else args.min_idle_hours * 3600.0
    max_age_sec = MAX_AGE_DAYS * 86400.0
    tmp_prefixes = _tmp_prefixes()

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    project_ws: dict[str, str] = {}
    max_mtime = watermark

    for cid, ev in latest_by_conv.items():
        project = ev.get("project")
        ws = str(ev.get("workspace") or "")
        tpath_str = ev.get("transcriptPath")
        if not project or not tpath_str:
            continue
        if _is_ephemeral_workspace(project, ws, tmp_prefixes):
            continue
        if ws and not Path(ws).is_dir():
            continue
        tpath = Path(tpath_str)
        if not tpath.is_file():
            continue
        mtime = tpath.stat().st_mtime
        if mtime <= watermark:
            continue
        if (now - mtime) < min_idle_sec or (now - mtime) > max_age_sec:
            continue
        compacted = compact_transcript(tpath)
        if not compacted:
            continue
        if mtime > max_mtime:
            max_mtime = mtime
        if ws:
            project_ws[project] = ws
        grouped[project].append(
            {
                "conversationId": cid,
                "workspace": ws or None,
                "mtime": mtime,
                "transcript": compacted,
            }
        )

    git_meta: dict[str, dict[str, Any]] = {}
    projects_dir = MEMORY_ROOT / "projects"
    for project in grouped:
        ws_str = project_ws.get(project)
        if not ws_str:
            continue
        ws_path = Path(ws_str)
        head = _git_head(ws_path)
        if not head:
            continue
        changed = _detect_changed_refs(projects_dir / project, ws_path, head)
        git_meta[project] = {"headCommit": head, "changedRefs": changed}

    out_final: dict[str, Any] = {"maxMtime": max_mtime}
    if args.prune_missing:
        out_final["prunedProjects"] = pruned
    if args.out_dir:
        out_dir = args.out_dir.expanduser()
        out_final["outDir"] = str(out_dir)
        out_final["projects"] = _write_pending_dir(out_dir, grouped, git_meta)
    else:
        out_final["projects"] = grouped
        changed_map = {p: m["changedRefs"] for p, m in git_meta.items() if m.get("changedRefs")}
        if changed_map:
            out_final["changedRefs"] = changed_map
    print(json.dumps(out_final, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
