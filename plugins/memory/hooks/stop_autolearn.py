#!/usr/bin/env python3
"""Stop hook: record session and trigger Auto-Learn capture turn when substantive work occurred."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import atomic_write_json, get_memory_root, is_user_session, record_session, resolve_project_dir

IGNORED_TOOLS = {"update_focus", "update_steps"}
FILE_EDIT_TOOLS = {
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
}
EVAL_EDIT_RE = re.compile(r"\b(?:editMany|write|lsp\.rename)\s*\(")
READONLY_BRIEF_RE = re.compile(r"\bread[- ]?only\b|只读", re.IGNORECASE)
NUDGE_MARKER = "Automated capture turn"

NUDGE_REASON = (
    f"{NUDGE_MARKER} (not a user reply). Save to `memory_store` ONLY if the previous turn produced "
    "signal that passes all three checks: (1) durable beyond one-off SHAs/numbers/session state, "
    "(2) changes future agent behavior without restating code, `AGENTS.md`, or existing skills, and "
    "(3) cannot yet be enforced mechanically via types/lint/tests. Prefer updating an existing skill "
    "(`manage_skill`, `scope='project'` by default, `scope='global'` only for cross-project skills) "
    "over duplicating into `learned.md` (`learn`). Otherwise reply 'No new memory.' and stop."
)


def _parse_steps(raw_args: object) -> list[dict] | None:
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            return None
    if not isinstance(raw_args, dict):
        return None
    steps = raw_args.get("steps")
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except Exception:
            return None
    if not isinstance(steps, list):
        return None
    return [s for s in steps if isinstance(s, dict)]


def _is_file_edit_call(tc: dict) -> bool:
    name = str(tc.get("name") or tc.get("tool_name") or "").lower()
    if name in FILE_EDIT_TOOLS:
        return True
    raw_args = tc.get("arguments") or tc.get("args")
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            raw_args = {}
    if not isinstance(raw_args, dict):
        return False
    if name == "run_command":
        cmd = str(raw_args.get("CommandLine") or "")
        return "agy-eval" in cmd and bool(EVAL_EDIT_RE.search(cmd))
    if name == "invoke_subagent":
        tname = str(raw_args.get("TypeName") or "").lower()
        if tname in ("worker", "self"):
            return not bool(READONLY_BRIEF_RE.search(str(raw_args.get("Prompt") or "")))
    return False


def _count_turn_tool_calls(transcript_path: str) -> tuple[int, bool, int, bool, bool, bool]:
    """Return (substantive_tool_call_count, already_captured, last_user_step, already_nudged, has_unfinished_steps, edited_files)."""
    path = Path(transcript_path)
    if not path.is_file():
        return 0, False, -1, False, False, False

    rows_by_step: dict[int, dict] = {}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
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
        return 0, False, -1, False, False, False

    last_user_step = -1
    for step, obj in rows_by_step.items():
        if obj.get("type") == "USER_INPUT" and step > last_user_step:
            last_user_step = step

    count = 0
    already_captured = False
    already_nudged = False
    edited_files = False
    latest_steps: list[dict] | None = None
    for step in sorted(rows_by_step):
        if step <= last_user_step:
            continue
        obj = rows_by_step[step]
        row_type = obj.get("type")
        if row_type == "SYSTEM_MESSAGE" and NUDGE_MARKER in str(obj.get("content") or ""):
            already_nudged = True
            continue
        if row_type != "PLANNER_RESPONSE":
            continue
        tool_calls = obj.get("tool_calls") or []
        if not isinstance(tool_calls, list):
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            raw_name = str(tc.get("name") or tc.get("tool_name") or "")
            name = raw_name.lower()
            if not name:
                continue
            if name == "update_steps":
                parsed = _parse_steps(tc.get("arguments") or tc.get("args"))
                if parsed is not None:
                    latest_steps = parsed
            if "learn" in name or "manage_skill" in name:
                already_captured = True
            if _is_file_edit_call(tc):
                edited_files = True
            if name in IGNORED_TOOLS:
                continue
            count += 1

    has_unfinished_steps = bool(
        latest_steps and any(s.get("status") in ("in_progress", "pending") for s in latest_steps)
    )
    return count, already_captured, last_user_step, already_nudged, has_unfinished_steps, edited_files


def _nudged_state_path(memory_root: Path) -> Path:
    return memory_root / "state" / "autolearn_nudged.json"


def _was_nudged(memory_root: Path, conversation_id: str | None, last_user_step: int) -> bool:
    if not conversation_id:
        return False
    p = _nudged_state_path(memory_root)
    if not p.is_file():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return isinstance(data, dict) and data.get(conversation_id) == last_user_step
    except Exception:
        return False


def _mark_nudged(memory_root: Path, conversation_id: str | None, last_user_step: int) -> None:
    if not conversation_id:
        return
    p = _nudged_state_path(memory_root)
    try:
        data: dict[str, int] = {}
        if p.is_file():
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        data.pop(conversation_id, None)
        data[conversation_id] = last_user_step
        if len(data) > 200:
            for k in list(data.keys())[:-200]:
                data.pop(k, None)
        atomic_write_json(p, data)
    except Exception:
        pass


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return

    memory_root = get_memory_root()
    workspace_paths = payload.get("workspacePaths") or []
    cwd = payload.get("cwd")
    conversation_id = payload.get("conversationId")
    transcript_path = payload.get("transcriptPath")

    if not isinstance(transcript_path, str) or not transcript_path.strip():
        print("{}")
        return

    if not is_user_session(transcript_path.strip(), payload.get("lastUserInput")):
        print("{}")
        return

    count, already_captured, last_user_step, already_nudged, has_unfinished_steps, edited_files = (
        _count_turn_tool_calls(transcript_path.strip())
    )
    if last_user_step < 0:
        print("{}")
        return

    workspace, project_dir = resolve_project_dir(workspace_paths, cwd, memory_root)
    record_session(
        conversation_id,
        workspace,
        transcript_path,
        "Stop",
        memory_root,
        project_name=project_dir.name if project_dir else None,
    )

    raw_enabled = os.environ.get("AUTOLEARN_AUTO_CONTINUE")
    if raw_enabled is not None:
        enabled = raw_enabled.strip().lower()
        if enabled in ("0", "false", "no", "off"):
            print("{}")
            return
    else:
        # On file-editing turns, sibling workflow/stop_goal_audit handles capture silently;
        # still run Auto-Learn on non-editing substantive turns (research, debugging, ops).
        workflow_auditor = Path(__file__).resolve().parent.parent.parent / "workflow" / "hooks" / "stop_goal_audit.py"
        audit_enabled = os.environ.get("WORKFLOW_GOAL_AUDIT", "true").strip().lower() not in ("0", "false", "no", "off")
        if edited_files and workflow_auditor.is_file() and audit_enabled:
            print("{}")
            return

    if payload.get("continuationActive") is True:
        print("{}")
        return

    if payload.get("terminationReason") != "NO_TOOL_CALL":
        print("{}")
        return

    if payload.get("fullyIdle") is not True:
        print("{}")
        return

    try:
        min_calls = int(os.environ.get("AUTOLEARN_MIN_TOOL_CALLS", "5"))
    except ValueError:
        min_calls = 5

    if already_captured or already_nudged or has_unfinished_steps or count < min_calls:
        print("{}")
        return

    if _was_nudged(memory_root, conversation_id, last_user_step):
        print("{}")
        return

    _mark_nudged(memory_root, conversation_id, last_user_step)
    print(json.dumps({"decision": "continue", "reason": NUDGE_REASON}, ensure_ascii=False))


if __name__ == "__main__":
    main()
