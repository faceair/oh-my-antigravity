#!/usr/bin/env python3
"""Prepare compacted session transcripts for two-phase memory consolidation."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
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
HEAD_SESSION_CHARS = 4000
TAIL_SESSION_CHARS = 12000
MAX_AGE_DAYS = 30.0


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


def compact_transcript(transcript_path: Path) -> str:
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

    if not any(obj.get("type") == "USER_INPUT" for obj in rows_by_step.values()):
        return ""

    chunks: list[str] = []
    for step in sorted(rows_by_step):
        obj = rows_by_step[step]
        t = obj.get("type")
        if t == "USER_INPUT":
            raw = str(obj.get("content") or "")
            m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.DOTALL)
            txt = (m.group(1) if m else raw).strip()
            if txt:
                chunks.append(f"[USER] {txt[:2000]}")
        elif t == "PLANNER_RESPONSE":
            tools = []
            for tc in obj.get("tool_calls") or []:
                if isinstance(tc, dict):
                    n = tc.get("name") or tc.get("tool_name")
                    if n:
                        tools.append(str(n))
            if tools:
                chunks.append(f"[TOOLS] {', '.join(tools)}")
            # Some transcripts store assistant text under content or response
            resp = obj.get("content") or obj.get("response") or ""
            if isinstance(resp, str) and resp.strip():
                chunks.append(f"[ASSISTANT] {resp.strip()[:2000]}")

    joined = redact_secrets("\n".join(chunks))
    if len(joined) > MAX_SESSION_CHARS:
        head = joined[:HEAD_SESSION_CHARS].rstrip()
        tail = joined[-TAIL_SESSION_CHARS:].lstrip()
        joined = f"{head}\n\n... [middle truncated] ...\n\n{tail}"
    return joined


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
    tmp_root = os.path.normcase(os.path.realpath(tempfile.gettempdir())).replace("\\", "/").rstrip("/")
    tmp_prefixes = tuple(dict.fromkeys(p for p in ("/tmp", "/private/tmp", tmp_root) if p))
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
        ws_slash = os.path.normcase(ws).replace("\\", "/").rstrip("/") if ws else ""
        is_tmp = d.name == "tmp" or (
            bool(ws_slash)
            and (
                any(ws_slash == p or ws_slash.startswith(p + "/") for p in tmp_prefixes)
                or ws_slash.endswith("/appdata/local/temp")
                or "/appdata/local/temp/" in ws_slash
            )
        )
        is_missing = bool(ws) and not Path(ws).is_dir()
        if is_tmp or is_missing:
            shutil.rmtree(d)
            pruned.append({"project": d.name, "workspace": ws})
    return pruned


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare pending sessions for memory consolidation.")
    parser.add_argument("--min-idle-hours", type=float, default=0.0, help="Skip sessions modified more recently than N hours")
    parser.add_argument("--prune-missing", action="store_true", help="Delete project memories for /tmp or missing workspace directories")
    parser.add_argument("--mark-done", type=float, help="Advance watermark.json to this epoch timestamp and exit")
    args = parser.parse_args()

    if args.mark_done is not None:
        save_watermark(args.mark_done)
        print(json.dumps({"markedDone": args.mark_done}))
        return

    pruned: list[dict[str, str]] = prune_missing_projects() if args.prune_missing else []

    latest_by_conv = load_sessions()
    if not latest_by_conv:
        out: dict[str, Any] = {"projects": {}, "maxMtime": 0.0}
        if args.prune_missing:
            out["prunedProjects"] = pruned
        print(json.dumps(out))
        return

    watermark = load_watermark()
    now = time.time()
    min_idle_sec = args.min_idle_hours * 3600.0
    max_age_sec = MAX_AGE_DAYS * 86400.0

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    max_mtime = watermark

    for cid, ev in latest_by_conv.items():
        project = ev.get("project")
        tpath_str = ev.get("transcriptPath")
        if not project or not tpath_str:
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
        grouped[project].append(
            {
                "conversationId": cid,
                "workspace": ev.get("workspace"),
                "mtime": mtime,
                "transcript": compacted,
            }
        )

    out_final: dict[str, Any] = {"projects": grouped, "maxMtime": max_mtime}
    if args.prune_missing:
        out_final["prunedProjects"] = pruned
    print(json.dumps(out_final, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
