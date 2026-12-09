#!/usr/bin/env python3
"""Stop hook: run an independent Goal & Delivery Audit after turns that edit files.

Distinct from Main's patch/code review (`agy-reviewer`): this hook verifies whether the
original session goals and explicit requirements were actually delivered without silent
scope reduction, skipped sub-items, or unverified completion claims.

Triggers when the turn modified files (via edit/write tools, `agy-eval` edits, or
non-read-only `worker`/`self` subagent calls).

- When Codex CLI is available (and backend != builtin): runs synchronous read-only
  Codex audit. `VERDICT: pass` passes silently (and persists any optional `CAPTURE:`
  memories/skills via `memory_server.py`); `VERDICT: gaps` continues the turn with
  concrete gaps and uses `codex exec resume` on subsequent rounds (up to MAX_ROUNDS=12);
  `VERDICT: halt` or reaching MAX_ROUNDS stops auto-continuation.
- When Codex is unavailable (or `workflow.json` selects `builtin`): degrades once per
  turn to asking Main to run the built-in `reviewer` subagent for a Goal & Delivery Audit.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
HOOKS_DIR = PLUGIN_ROOT / "hooks"
PROMPTS_DIR = PLUGIN_ROOT / "prompts"

for _p in (str(SCRIPTS_DIR), str(HOOKS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dehydrate_transcript import _extract_user_request, _unquote_arg, format_calls_only, load_rows  # noqa: E402
from inject_workflow import _is_user_session, _resolve_reviewer_backend  # noqa: E402
from reviewer import CODEX_BIN, DEFAULT_EFFORT, DEFAULT_MODEL, ISOLATION_FLAGS, run_codex  # noqa: E402

DEHYDRATOR_PATH = SCRIPTS_DIR / "dehydrate_transcript.py"
INITIAL_PROMPT_PATH = PROMPTS_DIR / "goal_audit_prompt.md"
FOLLOWUP_PROMPT_PATH = PROMPTS_DIR / "goal_audit_followup.md"

DEFAULT_MAX_ROUNDS = 12
DEFAULT_AUDIT_TIMEOUT = 210.0

FILE_EDIT_TOOLS = {
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
}
EVAL_EDIT_RE = re.compile(r"\b(?:editMany|write|lsp\.rename)\s*\(")
READONLY_BRIEF_RE = re.compile(r"\bread[- ]?only\b|只读", re.IGNORECASE)


def _parse_steps(raw_args: Any) -> list[dict[str, Any]] | None:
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


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            return {}
    if not isinstance(raw_args, dict):
        return {}
    return {k: _unquote_arg(v) for k, v in raw_args.items()}


def _is_file_edit_call(tc: dict[str, Any]) -> bool:
    name = str(tc.get("name") or tc.get("tool_name") or "").lower()
    if name in FILE_EDIT_TOOLS:
        return True
    if name == "run_command":
        args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
        cmd = str(args.get("CommandLine") or "")
        if "agy-eval" in cmd and EVAL_EDIT_RE.search(cmd):
            return True
    if name == "invoke_subagent":
        args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
        tname = str(args.get("TypeName") or "").lower()
        if tname in ("worker", "self"):
            prompt_text = str(args.get("Prompt") or "")
            if not READONLY_BRIEF_RE.search(prompt_text):
                return True
    if name == "send_message":
        args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
        msg_text = str(args.get("Message") or "")
        if not READONLY_BRIEF_RE.search(msg_text):
            return True
    return False


def _inspect_transcript(
    transcript_path: Path,
) -> tuple[int, int, list[dict[str, Any]] | None, list[str], bool, list[dict[str, Any]]]:
    """Return (last_user_step, max_step, latest_steps_in_turn, user_requests, edited_files, rows)."""
    rows = load_rows(transcript_path)
    if not rows:
        return -1, -1, None, [], False, []

    last_user_step = -1
    max_step = -1
    user_requests: list[str] = []
    for row in rows:
        step = row.get("step_index")
        if isinstance(step, int) and step > max_step:
            max_step = step
        if row.get("type") == "USER_INPUT":
            if isinstance(step, int) and step > last_user_step:
                last_user_step = step
            clean = _extract_user_request(str(row.get("content") or ""))
            if clean:
                user_requests.append(clean)

    latest_steps: list[dict[str, Any]] | None = None
    edited_files = False
    for row in rows:
        step = row.get("step_index")
        if not isinstance(step, int) or step <= last_user_step:
            continue
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            if tc.get("name") == "update_steps":
                parsed = _parse_steps(tc.get("arguments") or tc.get("args"))
                if parsed is not None:
                    latest_steps = parsed
            if _is_file_edit_call(tc):
                edited_files = True

    return last_user_step, max_step, latest_steps, user_requests, edited_files, rows


def _clip_block(text: str, limit: int) -> str:
    text = text.strip()
    if not text:
        return "(none)"
    if len(text) <= limit:
        return text
    return text[: limit - 24].rstrip() + "\n... [truncated; use dehydrator]"


def _extract_final_reply(rows: list[dict[str, Any]], after_step: int) -> str:
    last_text = ""
    for row in rows:
        step = row.get("step_index")
        if not isinstance(step, int) or step <= after_step:
            continue
        if row.get("type") == "PLANNER_RESPONSE":
            content = row.get("content")
            if isinstance(content, str) and content.strip() and content.strip() != "No new memory.":
                last_text = content.strip()
    return _clip_block(last_text, 1500)


def _git_status_section(cwd: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return ""
        lines = proc.stdout.strip().splitlines()
        if len(lines) > 25:
            lines = lines[:25] + [f"... (+{len(lines) - 25} more)"]
        return "- Working tree (`git status --short`):\n```\n" + "\n".join(lines) + "\n```\n"
    except Exception:
        return ""


def _checklist_section(steps: list[dict[str, Any]] | None) -> str:
    if not steps:
        return ""
    body = "\n".join(f"  - [{s.get('status', '?')}] {s.get('title', 'untitled')}" for s in steps)
    return f"- Current checklist (`update_steps`):\n{body}\n"


def _format_user_requests(user_requests: list[str]) -> str:
    if not user_requests:
        return "(none)"
    # Always preserve the opening request plus the most recent requests.
    if len(user_requests) <= 6:
        selected = user_requests
    else:
        selected = [user_requests[0], "... (earlier requests omitted) ...", *user_requests[-4:]]
    lines: list[str] = []
    for item in selected:
        clipped = item if len(item) <= 600 else item[:597].rstrip() + "..."
        lines.append(f"- {clipped}")
    return "\n".join(lines)


def _render_template(template_path: Path, values: dict[str, str]) -> str:
    text = template_path.read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def parse_verdict(reply: str) -> tuple[str | None, str, dict[str, Any] | None]:
    """Parse `VERDICT: pass|gaps|halt`, optional `GAPS:`, and optional `CAPTURE:` JSON."""
    text = reply.strip()
    capture: dict[str, Any] | None = None

    cap_match = re.search(r"(?:^|\n)CAPTURE:\s*\n(?:```(?:json)?\s*\n)?([\s\S]+?)(?:\n```)?\s*$", text)
    if cap_match:
        raw_json = cap_match.group(1).strip()
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                capture = parsed
        except Exception:
            pass
        text = text[: cap_match.start()].rstrip()

    m = re.search(r"(?:^|\n)VERDICT:\s*(pass|gaps|halt)\s*(?:\nGAPS:\s*\n([\s\S]+))?$", text)
    if not m:
        return None, "", None
    verdict = m.group(1)
    gaps_raw = (m.group(2) or "").strip()
    if verdict == "pass":
        return "pass", "", capture
    if not gaps_raw:
        return None, "", None
    # Normalize to bullet items (max 3)
    items: list[str] = []
    current: list[str] = []
    for line in gaps_raw.splitlines():
        if re.match(r"^-\s+", line):
            if current:
                items.append("\n".join(current))
            current = [line]
        elif current and line.strip():
            current.append(line)
    if current:
        items.append("\n".join(current))
    if not items:
        return None, "", None
    return verdict, "\n\n".join(items[:3]), capture


def _load_memory_store() -> tuple[Any, Any] | None:
    """Import handle_learn and handle_manage_skill from sibling memory plugin if installed."""
    mcp_dir = PLUGIN_ROOT.parent / "memory" / "mcp"
    if not (mcp_dir / "memory_server.py").is_file():
        return None
    mcp_str = str(mcp_dir)
    if mcp_str not in sys.path:
        sys.path.insert(0, mcp_str)
    try:
        import memory_server  # type: ignore[import-not-found]
        return memory_server.handle_learn, memory_server.handle_manage_skill
    except Exception as exc:
        print(f"stop_goal_audit: failed to load memory_server ({exc})", file=sys.stderr)
        return None


def _apply_capture(capture: dict[str, Any] | None, cwd: str) -> None:
    """Persist optional reviewer-emitted memories and skills via memory_server guardrails."""
    if not capture:
        return
    memories = capture.get("memories")
    skills = capture.get("skills")
    if not isinstance(memories, list):
        memories = []
    if not isinstance(skills, list):
        skills = []
    if not memories and not skills:
        return

    loaded = _load_memory_store()
    if loaded is None:
        return
    handle_learn, handle_manage_skill = loaded

    for item in memories[:5]:
        if not isinstance(item, dict) or not item.get("memory"):
            continue
        args = dict(item)
        args.setdefault("scope", "project")
        if args["scope"] == "project":
            args.setdefault("cwd", cwd)
        try:
            handle_learn(args)
        except Exception as exc:
            print(f"stop_goal_audit: learn skipped ({exc})", file=sys.stderr)

    for item in skills[:3]:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        args = dict(item)
        args.setdefault("action", "create")
        args.setdefault("scope", "project")
        if args["scope"] == "project":
            args.setdefault("cwd", cwd)
        try:
            handle_manage_skill(args)
        except Exception as exc:
            if args.get("action") == "create" and "already exists" in str(exc):
                try:
                    args["action"] = "update"
                    handle_manage_skill(args)
                    continue
                except Exception as exc2:
                    exc = exc2
            print(f"stop_goal_audit: manage_skill skipped ({exc})", file=sys.stderr)


def _format_feedback(gaps: str, *, round_num: int, max_rounds: int) -> str:
    return (
        f"Goal & Delivery Audit (Round {round_num}/{max_rounds}) found material goal or evidence gaps:\n\n"
        f"{gaps}\n\n"
        "Next steps:\n"
        "- Valid gap: close it with the smallest sufficient change/verification, or narrow an overstated claim.\n"
        "- Already met / false positive: briefly cite existing code or command output and finish.\n"
        "- Repeated gap: check why the previous attempt fell short before retrying."
    )


def _format_builtin_fallback(
    user_requests: list[str],
    completed_steps: list[dict[str, Any]] | None,
    transcript_path: Path,
    *,
    max_rounds: int,
) -> str:
    opening = user_requests[0] if user_requests else "(see conversation start)"
    opening_clipped = opening if len(opening) <= 400 else opening[:397].rstrip() + "..."
    steps_line = (
        ", ".join(f"[{s.get('status', '?')}] {s.get('title', 'untitled')}" for s in completed_steps)
        if completed_steps
        else ""
    )
    dehydrate_cmd = f"python3 {DEHYDRATOR_PATH} {transcript_path}"
    checklist_note = f"\n- Checklist: {steps_line}" if steps_line else ""
    return (
        "This turn edited files. Before finishing, run an independent Goal & Delivery Audit (not a style review):\n"
        '- Invoke: `invoke_subagent(TypeName: "reviewer", Role: "Goal Delivery Auditor", Prompt: "...")`\n'
        f'- Opening goal: "{opening_clipped}"{checklist_note}\n'
        f"- Transcript commands: `{dehydrate_cmd} --users --full` and `{dehydrate_cmd} --turn`\n"
        "- Require English-only output checking for dropped requirements, silent downgrades, or unverified claims.\n"
        f"- If material gaps are found, fix them and re-audit with the same `reviewer` subagent via `send_message` (up to {max_rounds} rounds) until pass or genuine blocker.\n"
        "- On pass, if the auditor surfaces any durable project/global lesson or repeatable multi-step playbook, persist it via `memory_store` (`learn` / `manage_skill`)."
    )


def _state_file(conv_id: str) -> Path:
    default_dir = str(Path.home() / ".gemini" / "antigravity" / "plugin_data" / "workflow")
    data_dir = Path(os.environ.get("PLUGIN_DATA", default_dir)).expanduser()
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", conv_id)[:120] or "unknown"
    return data_dir / "goal_audit" / f"{safe_id}.json"


def _load_state(conv_id: str) -> dict[str, dict[str, Any]]:
    p = _state_file(conv_id)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(conv_id: str, data: dict[str, dict[str, Any]]) -> None:
    p = _state_file(conv_id)
    try:
        if len(data) > 50:
            for k in list(data.keys())[:-50]:
                data.pop(k, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _resolve_cwd(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip() and Path(cwd).is_dir():
        return cwd.strip()
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws and isinstance(ws[0], str) and Path(ws[0]).is_dir():
        return ws[0]
    return os.getcwd()


def _run_codex_audit(
    *,
    cwd: str,
    transcript_path: Path,
    rows: list[dict[str, Any]],
    last_user_step: int,
    completed_steps: list[dict[str, Any]] | None,
    user_requests: list[str],
    prev_session_id: str | None,
    prev_step: int,
    prev_gaps: str,
    round_num: int,
    max_rounds: int,
    timeout: float,
) -> tuple[str | None, str | None, str, dict[str, Any] | None]:
    """Return (session_id, verdict, gaps, capture)."""
    effort = os.environ.get("WORKFLOW_GOAL_AUDIT_EFFORT", "").strip() or DEFAULT_EFFORT
    turn_rows = [r for r in rows if int(r.get("step_index", -1)) > last_user_step]
    delta_rows = [r for r in rows if int(r.get("step_index", -1)) > prev_step] if prev_step >= 0 else turn_rows

    values = {
        "transcriptPath": str(transcript_path),
        "dehydratorScript": str(DEHYDRATOR_PATH),
        "cwd": cwd,
        "checklistSection": _checklist_section(completed_steps),
        "gitStatusSection": _git_status_section(cwd) if not prev_session_id else "",
        "userRequests": _format_user_requests(user_requests),
        "turnCalls": _clip_block(format_calls_only(turn_rows, full=False), 2500),
        "deltaCalls": _clip_block(format_calls_only(delta_rows, full=False), 2500),
        "finalReply": _extract_final_reply(rows, prev_step if prev_step >= 0 else last_user_step),
        "sinceStep": str(prev_step),
        "previousGaps": prev_gaps or "(none)",
        "roundNum": str(round_num),
        "maxRounds": str(max_rounds),
    }

    if prev_session_id:
        prompt_text = _render_template(FOLLOWUP_PROMPT_PATH, values)
        cmd = [
            CODEX_BIN,
            "exec",
            "resume",
            "-m",
            DEFAULT_MODEL,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "--skip-git-repo-check",
            *ISOLATION_FLAGS,
            "--json",
            prev_session_id,
            "-",
        ]
    else:
        prompt_text = _render_template(INITIAL_PROMPT_PATH, values)
        cmd = [
            CODEX_BIN,
            "exec",
            "-m",
            DEFAULT_MODEL,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-s",
            "read-only",
            "-C",
            cwd,
            "--skip-git-repo-check",
            *ISOLATION_FLAGS,
            "--json",
            "-",
        ]

    res = run_codex(cmd, prompt_text, cwd=cwd, timeout=timeout)
    session_id = res.get("session_id") or prev_session_id
    verdict, gaps, capture = parse_verdict(str(res.get("reply") or ""))
    return session_id, verdict, gaps, capture


def main() -> None:
    enabled = os.environ.get("WORKFLOW_GOAL_AUDIT", "true").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        print("{}")
        return

    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return

    if payload.get("terminationReason") != "NO_TOOL_CALL":
        print("{}")
        return

    if payload.get("fullyIdle") is not True:
        print("{}")
        return

    transcript_raw = payload.get("transcriptPath")
    if not isinstance(transcript_raw, str) or not transcript_raw.strip():
        print("{}")
        return

    transcript_path = Path(transcript_raw.strip())
    if not _is_user_session(str(transcript_path), payload.get("lastUserInput")):
        print("{}")
        return

    last_user_step, max_step, latest_steps, user_requests, edited_files, rows = _inspect_transcript(transcript_path)
    if last_user_step < 0 or not edited_files:
        print("{}")
        return

    try:
        max_rounds = int(os.environ.get("WORKFLOW_GOAL_AUDIT_MAX_ROUNDS", str(DEFAULT_MAX_ROUNDS)))
    except ValueError:
        max_rounds = DEFAULT_MAX_ROUNDS
    try:
        audit_timeout = float(os.environ.get("WORKFLOW_GOAL_AUDIT_TIMEOUT", str(DEFAULT_AUDIT_TIMEOUT)))
    except ValueError:
        audit_timeout = DEFAULT_AUDIT_TIMEOUT

    conv_id = str(payload.get("conversationId") or "unknown")
    key = str(last_user_step)
    state = _load_state(conv_id)
    entry = dict(state.get(key) or {})

    if entry.get("done") is True:
        print("{}")
        return

    prev_rounds = int(entry.get("rounds", 0))
    if prev_rounds >= max_rounds:
        entry["done"] = True
        state[key] = entry
        _save_state(conv_id, state)
        print("{}")
        return

    prev_step = int(entry.get("last_reviewed_step", -1))
    if prev_step >= 0 and max_step <= prev_step:
        print("{}")
        return

    backend = _resolve_reviewer_backend()

    def _emit_builtin_fallback() -> None:
        entry["done"] = True
        entry["rounds"] = prev_rounds + 1
        entry["last_reviewed_step"] = max_step
        state.pop(key, None)
        state[key] = entry
        _save_state(conv_id, state)
        reason = _format_builtin_fallback(user_requests, latest_steps, transcript_path, max_rounds=max_rounds)
        print(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False))

    if backend != "codex":
        _emit_builtin_fallback()
        return

    cwd = _resolve_cwd(payload)
    try:
        session_id, verdict, gaps, capture = _run_codex_audit(
            cwd=cwd,
            transcript_path=transcript_path,
            rows=rows,
            last_user_step=last_user_step,
            completed_steps=latest_steps,
            user_requests=user_requests,
            prev_session_id=entry.get("session_id"),
            prev_step=prev_step,
            prev_gaps=str(entry.get("last_gaps") or ""),
            round_num=prev_rounds + 1,
            max_rounds=max_rounds,
            timeout=audit_timeout,
        )
    except Exception as exc:
        print(f"stop_goal_audit: codex failed ({exc}); falling back to builtin", file=sys.stderr)
        if prev_rounds == 0:
            _emit_builtin_fallback()
        else:
            print("{}")
        return

    if verdict == "pass" or verdict == "halt" or verdict is None:
        if verdict is None:
            print("stop_goal_audit: unparseable verdict; failing open", file=sys.stderr)
        else:
            if verdict == "pass":
                _apply_capture(capture, cwd)
            entry["done"] = True
            entry["last_reviewed_step"] = max_step
            if session_id:
                entry["session_id"] = session_id
            state.pop(key, None)
            state[key] = entry
            _save_state(conv_id, state)
        print("{}")
        return

    # verdict == "gaps"
    next_rounds = prev_rounds + 1
    entry["rounds"] = next_rounds
    entry["last_reviewed_step"] = max_step
    entry["last_gaps"] = gaps
    if session_id:
        entry["session_id"] = session_id
    state.pop(key, None)
    state[key] = entry
    _save_state(conv_id, state)

    reason = _format_feedback(gaps, round_num=next_rounds, max_rounds=max_rounds)
    print(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False))


if __name__ == "__main__":
    main()
