#!/usr/bin/env python3
"""Stop hook: run an independent Goal & Delivery Audit after turns that edit files.

Distinct from Main's patch/code review (`agy-reviewer`): this hook verifies whether the
original session goals and explicit requirements were actually delivered without silent
scope reduction, skipped sub-items, or unverified completion claims.

Triggers when the turn modified files (via edit/write tools, `agy-eval` edits, or
non-read-only `worker`/`self` subagent calls) and no `update_steps` remain pending/in_progress.

- When Codex CLI is available (and backend != builtin): runs synchronous read-only
  Codex audit. `VERDICT: pass` passes silently (and persists any optional `CAPTURE:`
  memories/skills via `memory_server.py`); `VERDICT: gaps` continues the turn with
  concrete gaps and uses `codex exec resume` on subsequent rounds (up to MAX_ROUNDS=2);
  reaching MAX_ROUNDS stops auto-continuation.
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

from transcript import (  # noqa: E402
    _extract_agent_message,
    _extract_user_request,
    _resolve_full_row,
    _unquote_arg,
    format_calls_only,
    load_rows,
)
from inject_rules import _is_user_session, _resolve_reviewer_backend  # noqa: E402
from reviewer import CODEX_BIN, DEFAULT_EFFORT, DEFAULT_MODEL, ISOLATION_FLAGS, run_codex  # noqa: E402

TRANSCRIPT_SCRIPT = SCRIPTS_DIR / "transcript.py"
INITIAL_PROMPT_PATH = PROMPTS_DIR / "goal_audit.md"
FOLLOWUP_PROMPT_PATH = PROMPTS_DIR / "goal_audit_followup.md"

DEFAULT_MAX_ROUNDS = 2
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
REVIEWER_CMD_RE = re.compile(
    r"\A\s*(?:agy-reviewer(?:\.cmd|\.py)?(?:\s|$)|(?:\$OutputEncoding\s*=\s*[^;\n]+;\s*)?@'[\s\S]*?\n'@\s*\|\s*agy-reviewer(?:\.cmd|\.py)?(?:\s|$))"
)
CONV_ID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)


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


def _collect_readonly_subagents(rows: list[dict[str, Any]]) -> set[str]:
    """Identify conversationIds belonging to inherently non-editing subagent types (research, browser, reviewer, etc.)."""
    readonly_ids: set[str] = set()
    for idx, row in enumerate(rows):
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        invokes = [
            tc
            for tc in (row.get("tool_calls") or [])
            if isinstance(tc, dict) and str(tc.get("name") or tc.get("tool_name") or "").lower() == "invoke_subagent"
        ]
        if not invokes:
            continue
        cids: list[str] = []
        for nxt in rows[idx + 1 :]:
            if nxt.get("type") in ("PLANNER_RESPONSE", "USER_INPUT"):
                break
            for cid in CONV_ID_RE.findall(str(nxt.get("content") or "")):
                low = cid.lower()
                if low not in cids:
                    cids.append(low)
        for i, tc in enumerate(invokes):
            args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
            tname = str(args.get("TypeName") or "").lower()
            if tname not in ("worker", "self") and i < len(cids):
                readonly_ids.add(cids[i])
    return readonly_ids


def _format_full_tool_call(name: str, args: dict[str, Any]) -> str:
    lines = [f"- `{name}`:"]
    for k, v in args.items():
        if isinstance(v, str) and "\n" in v:
            lines.append(f"  - `{k}`:\n```\n{v.rstrip()}\n```")
        else:
            rendered = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            lines.append(f"  - `{k}`: {rendered}")
    return "\n".join(lines)


def _index_async_origins(
    rows: list[dict[str, Any]],
    up_to_step: int,
    transcript_path: Path | None = None,
) -> dict[str, tuple[int, str, dict[str, Any]]]:
    """Map task IDs / subagent conversationIds launched at step <= up_to_step to their originating tool call."""
    origins: dict[str, tuple[int, str, dict[str, Any]]] = {}
    task_id_re = re.compile(r"\btask id:\s*(\S+)", re.IGNORECASE)
    for idx, row in enumerate(rows):
        step = row.get("step_index")
        if not isinstance(step, int) or step > up_to_step:
            continue
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        tcs = row.get("tool_calls") or []
        if not any(
            isinstance(tc, dict)
            and str(tc.get("name") or tc.get("tool_name") or "").lower() in ("invoke_subagent", "run_command")
            for tc in tcs
        ):
            continue
        result_rows: list[dict[str, Any]] = []
        for nxt in rows[idx + 1 :]:
            if nxt.get("type") in ("PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE", "CHECKPOINT"):
                break
            result_rows.append(nxt)
        if not result_rows:
            continue
        full_row = _resolve_full_row(row, full=True, transcript_path=transcript_path)
        full_tcs = [tc for tc in (full_row.get("tool_calls") or []) if isinstance(tc, dict)]
        for tc, res_row in zip(full_tcs, result_rows):
            name = str(tc.get("name") or tc.get("tool_name") or "").lower()
            res_text = str(res_row.get("content") or "")
            if name == "run_command":
                m = task_id_re.search(res_text)
                if not m:
                    continue
                args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                cmd = str(args.get("CommandLine") or "")
                if REVIEWER_CMD_RE.search(cmd):
                    origins[m.group(1).strip().rstrip(".,;\"'").lower()] = (step, name, args)
            elif name == "invoke_subagent":
                cids = CONV_ID_RE.findall(res_text)
                if cids:
                    args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                    origins[cids[0].lower()] = (step, name, args)
    return origins


def _earlier_reviewer_summary(rows: list[dict[str, Any]], up_to_step: int) -> str:
    """Summarize earlier code-review calls in this conversation (step <= up_to_step)."""
    if up_to_step < 0:
        return ""
    non_review_mode_re = re.compile(r"(?:^|\s)(?:-m|--mode)(?:\s+|=)(?:design|triage)\b")
    count = 0
    latest_step = -1
    latest_kind = ""
    for row in rows:
        step = row.get("step_index")
        if not isinstance(step, int) or step > up_to_step:
            continue
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or tc.get("tool_name") or "").lower()
            if name == "run_command":
                args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                cmd = str(args.get("CommandLine") or "")
                inv_line = next((ln for ln in cmd.splitlines() if "agy-reviewer" in ln), "")
                if REVIEWER_CMD_RE.search(cmd) and not non_review_mode_re.search(inv_line):
                    count += 1
                    latest_step = step
                    latest_kind = "agy-reviewer"
            elif name == "invoke_subagent":
                args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                if (
                    str(args.get("TypeName") or "").lower() == "reviewer"
                    and str(args.get("Role") or "").strip().lower() != "goal delivery auditor"
                ):
                    count += 1
                    latest_step = step
                    latest_kind = "reviewer subagent"
    if count == 0:
        return ""
    return (
        f"- Earlier external reviewer calls in this conversation (step <= {up_to_step}): "
        f"{count} call(s), latest via `{latest_kind}` at step {latest_step} "
        f"(verify scope/outcome via `--step {latest_step} --full` if needed)\n"
    )


def _review_activity_section(
    rows: list[dict[str, Any]],
    after_step: int,
    transcript_path: Path | None = None,
    *,
    include_earlier_summary: bool = False,
) -> str:
    """Include full subagent calls, `agy-reviewer` calls, and dehydrated subagent/task replies without truncation."""
    origins = _index_async_origins(rows, after_step, transcript_path=transcript_path)
    emitted_origin_keys: set[tuple[int, str]] = set()
    entries: list[str] = []
    for row in rows:
        step = row.get("step_index")
        if not isinstance(step, int) or step <= after_step:
            continue
        tp = row.get("type")
        if tp == "SYSTEM_MESSAGE":
            full_row = _resolve_full_row(row, full=True, transcript_path=transcript_path)
            msg = _extract_agent_message(str(full_row.get("content") or ""))
            if msg is not None:
                sender, body = msg
                origin = origins.get(sender.lower())
                if origin is not None:
                    o_step, o_name, o_args = origin
                    key = (o_step, sender.lower())
                    if key not in emitted_origin_keys:
                        emitted_origin_keys.add(key)
                        entries.append(_format_full_tool_call(o_name, o_args))
                entries.append(f"- `message` (from `{sender}`):\n```\n{body.rstrip()}\n```")
            continue
        if tp != "PLANNER_RESPONSE":
            continue
        tcs = row.get("tool_calls") or []
        relevant = any(
            isinstance(tc, dict)
            and str(tc.get("name") or tc.get("tool_name") or "").lower()
            in ("invoke_subagent", "send_message", "run_command")
            for tc in tcs
        )
        if not relevant:
            continue
        full_row = _resolve_full_row(row, full=True, transcript_path=transcript_path)
        for tc in full_row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or tc.get("tool_name") or "").lower()
            args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
            if name in ("invoke_subagent", "send_message"):
                entries.append(_format_full_tool_call(name, args))
            elif name == "run_command":
                cmd = str(args.get("CommandLine") or "")
                if REVIEWER_CMD_RE.search(cmd):
                    entries.append(_format_full_tool_call(name, args))
    earlier = _earlier_reviewer_summary(rows, after_step) if include_earlier_summary else ""
    if not entries:
        return earlier + "- Subagent & reviewer activity in this window: none\n"
    return earlier + "### Subagent & Reviewer Activity\n" + "\n".join(entries) + "\n"


def _is_file_edit_call(tc: dict[str, Any], readonly_subagents: set[str]) -> bool:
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
        recipient = str(args.get("Recipient") or "").strip().lower()
        if recipient and recipient in readonly_subagents:
            return False
        msg_text = str(args.get("Message") or "")
        if not READONLY_BRIEF_RE.search(msg_text):
            return True
    return False


def _inspect_transcript(
    transcript_path: Path,
    *,
    last_passed_step: int = -1,
    rows: list[dict[str, Any]] | None = None,
) -> tuple[int, int, int, list[dict[str, Any]] | None, list[str], bool, list[dict[str, Any]]]:
    """Return (last_user_step, audit_since, max_step, latest_steps_in_turn, user_requests, edited_files, rows)."""
    if rows is None:
        rows = load_rows(transcript_path)
    if not rows:
        return -1, -1, -1, None, [], False, []

    readonly_subagents = _collect_readonly_subagents(rows)

    user_steps: list[int] = []
    max_step = -1
    user_requests: list[str] = []
    for row in rows:
        step = row.get("step_index")
        if isinstance(step, int) and step > max_step:
            max_step = step
        if row.get("type") == "USER_INPUT":
            if isinstance(step, int):
                user_steps.append(step)
            clean = _extract_user_request(str(row.get("content") or ""))
            if clean:
                user_requests.append(clean)

    last_user_step = max(user_steps) if user_steps else -1
    step_updates: list[tuple[int, list[dict[str, Any]]]] = []
    edited_files = False
    earliest_edit_step = -1
    for row in rows:
        step = row.get("step_index")
        if not isinstance(step, int):
            continue
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            if tc.get("name") == "update_steps":
                parsed = _parse_steps(tc.get("arguments") or tc.get("args"))
                if parsed is not None:
                    step_updates.append((step, parsed))
            if step > last_passed_step and _is_file_edit_call(tc, readonly_subagents):
                edited_files = True
                if earliest_edit_step < 0 or step < earliest_edit_step:
                    earliest_edit_step = step

    if edited_files and earliest_edit_step >= 0:
        prior_users = [s for s in user_steps if s < earliest_edit_step]
        earliest_edit_user_step = max(prior_users) if prior_users else -1
        audit_since = max(last_passed_step, earliest_edit_user_step)
    else:
        audit_since = last_user_step

    latest_steps: list[dict[str, Any]] | None = None
    for st, parsed in step_updates:
        if st > audit_since:
            latest_steps = parsed

    return last_user_step, audit_since, max_step, latest_steps, user_requests, edited_files, rows


def _clip_block(text: str, limit: int) -> str:
    text = text.strip()
    if not text:
        return "(none)"
    if len(text) <= limit:
        return text
    return text[: limit - 24].rstrip() + "\n... [truncated; use transcript.py]"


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
    return re.sub(r"\{\{([A-Za-z0-9_]+)\}\}", lambda m: values.get(m.group(1), m.group(0)), text)


def parse_verdict(reply: str) -> tuple[str | None, str, dict[str, Any] | None]:
    """Parse `VERDICT: pass|gaps`, optional `GAPS:`, and optional `CAPTURE:` JSON."""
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

    m = re.search(r"(?:^|\n)VERDICT:\s*(pass|gaps)\s*(?:\nGAPS:\s*\n([\s\S]+))?$", text)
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
        print(f"goal_audit: failed to load memory_server ({exc})", file=sys.stderr)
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
            print(f"goal_audit: learn skipped ({exc})", file=sys.stderr)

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
            print(f"goal_audit: manage_skill skipped ({exc})", file=sys.stderr)


def _format_feedback(gaps: str, *, round_num: int, max_rounds: int) -> str:
    return (
        f"Goal & Delivery Audit (Round {round_num}/{max_rounds}) flagged potential omissions or evidence gaps:\n\n"
        f"{gaps}\n\n"
        "Next steps:\n"
        "- Genuine omission or missing local verification: implement/verify it with the smallest sufficient change.\n"
        "- Overstated claim only (requirement itself is met): narrow the claim to match actual evidence.\n"
        "- Intentional decision, over-defense, or physical/architectural constraint: state your decision and concrete rationale briefly—the auditor defers to Main's explicit judgment.\n"
        "- Unknown production/business prerequisite or conflicting constraints: do NOT build speculative defenses; present the decision clearly to the user.\n"
        "- Reply delta only: the user already saw your previous message; state only the fix, narrowed claim, or fresh verification evidence—do NOT repeat unchanged sections, full drafts, or full reports."
    )


def _format_builtin_fallback(
    user_requests: list[str],
    completed_steps: list[dict[str, Any]] | None,
    transcript_path: Path,
    review_activity: str,
    *,
    audit_since: int,
    max_step: int,
    max_rounds: int,
) -> str:
    opening = user_requests[0] if user_requests else "(see conversation start)"
    opening_clipped = opening if len(opening) <= 400 else opening[:397].rstrip() + "..."
    steps_line = (
        ", ".join(f"[{s.get('status', '?')}] {s.get('title', 'untitled')}" for s in completed_steps)
        if completed_steps
        else ""
    )
    transcript_cmd = f"python3 {TRANSCRIPT_SCRIPT} {transcript_path}"
    window_cmd = f"{transcript_cmd} --range {max(0, audit_since + 1)}-{max_step} --full" if max_step > audit_since else f"{transcript_cmd} --turn --full"
    checklist_note = f"\n- Checklist: {steps_line}" if steps_line else ""
    activity_block = f"\n\n{review_activity.strip()}" if review_activity.strip() else ""
    return (
        "This turn edited files. Before finishing, run an independent Goal & Delivery Audit (not a style review):\n"
        '- Invoke: `invoke_subagent(TypeName: "reviewer", Role: "Goal Delivery Auditor", Prompt: "...")`\n'
        f'- Opening goal: "{opening_clipped}"{checklist_note}\n'
        f"- Transcript commands: `{transcript_cmd} --users --full` and `{window_cmd}`\n"
        "- Check for dropped requirements, silent downgrades, stale/missing verification after the last edit, overstated claims, and (only for wide cross-module or high-risk core changes) missing single-pass external reviewer gate; tell the auditor its findings will be returned directly to the main agent as follow-up feedback and to end with `VERDICT: pass` or `VERDICT: gaps`.\n"
        f"- If material gaps are found, fix them and re-audit with the same `reviewer` subagent via `send_message` (up to {max_rounds} rounds) until pass or genuine blocker.\n"
        "- On pass, default to no capture; persist via `memory_store` (`learn` / `manage_skill`) ONLY if the auditor surfaces signal passing all three checks: (1) durable beyond one-off SHAs/numbers/session state, (2) changes future behavior without restating code/`AGENTS.md`/skills, and (3) cannot yet be enforced mechanically via types/lint/tests (prefer updating an existing skill over duplicating into `learned.md`).\n"
        "- Reply delta only: the user already saw your previous message; state only new fixes, narrowed claims, or fresh verification evidence (or a brief confirmation if nothing changed)—do NOT repeat unchanged sections."
        f"{activity_block}"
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


def _get_last_passed_step(state: dict[str, dict[str, Any]]) -> int:
    meta = state.get("_meta")
    if isinstance(meta, dict):
        val = meta.get("last_passed_step")
        if isinstance(val, int):
            return val
    best = -1
    for k, v in state.items():
        if k == "_meta" or not isinstance(v, dict):
            continue
        if v.get("done") is True and not v.get("builtin_handoff"):
            step = v.get("last_reviewed_step")
            if isinstance(step, int) and step > best:
                best = step
    return best


def _advance_completed_builtin_handoff(
    state: dict[str, dict[str, Any]],
    rows: list[dict[str, Any]],
    transcript_path: Path | None = None,
    *,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
) -> int:
    """Advance `last_passed_step` when a Goal Delivery Auditor subagent passes or exhausts `max_rounds`."""
    best = _get_last_passed_step(state)
    pending = [
        int(v["last_reviewed_step"])
        for k, v in state.items()
        if k != "_meta"
        and isinstance(v, dict)
        and v.get("builtin_handoff") is True
        and isinstance(v.get("last_reviewed_step"), int)
        and int(v["last_reviewed_step"]) > best
    ]
    if not pending:
        return best
    cutoff = min(pending)
    auditor_cids: dict[str, int] = {}
    verdict_counts: dict[str, int] = {}
    for idx, row in enumerate(rows):
        step = row.get("step_index")
        if not isinstance(step, int) or step <= cutoff:
            continue
        tp = row.get("type")
        if tp == "PLANNER_RESPONSE":
            tcs = [tc for tc in (row.get("tool_calls") or []) if isinstance(tc, dict)]
            invokes = [
                tc
                for tc in tcs
                if str(tc.get("name") or tc.get("tool_name") or "").lower() == "invoke_subagent"
            ]
            for tc in tcs:
                if str(tc.get("name") or tc.get("tool_name") or "").lower() == "send_message":
                    args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                    rcpt = str(args.get("Recipient") or "").strip().lower()
                    if rcpt in auditor_cids:
                        auditor_cids[rcpt] = step
            if not invokes:
                continue
            cids: list[str] = []
            for nxt in rows[idx + 1 :]:
                if nxt.get("type") in ("PLANNER_RESPONSE", "USER_INPUT"):
                    break
                for cid in CONV_ID_RE.findall(str(nxt.get("content") or "")):
                    low = cid.lower()
                    if low not in cids:
                        cids.append(low)
            for i, tc in enumerate(invokes):
                args = _parse_tool_args(tc.get("args") or tc.get("arguments"))
                if (
                    str(args.get("TypeName") or "").lower() == "reviewer"
                    and str(args.get("Role") or "").strip().lower() == "goal delivery auditor"
                    and i < len(cids)
                ):
                    auditor_cids[cids[i]] = step
        elif tp == "SYSTEM_MESSAGE" and auditor_cids:
            full_row = _resolve_full_row(row, full=True, transcript_path=transcript_path)
            msg = _extract_agent_message(str(full_row.get("content") or ""))
            if msg is None:
                continue
            sender, body = msg
            sender_low = sender.lower()
            covered_step = auditor_cids.get(sender_low)
            if covered_step is None:
                continue
            verdict, _, _ = parse_verdict(body)
            if verdict in ("pass", "gaps"):
                verdict_counts[sender_low] = verdict_counts.get(sender_low, 0) + 1
                if (verdict == "pass" or verdict_counts[sender_low] >= max_rounds) and covered_step > best:
                    best = covered_step
    if best > _get_last_passed_step(state):
        _set_last_passed_step(state, best)
    return best


def _set_last_passed_step(state: dict[str, dict[str, Any]], step: int) -> None:
    meta = dict(state.get("_meta") or {})
    prev = meta.get("last_passed_step")
    meta["last_passed_step"] = max(prev, step) if isinstance(prev, int) else step
    state["_meta"] = meta


def _save_state(conv_id: str, data: dict[str, dict[str, Any]]) -> None:
    p = _state_file(conv_id)
    try:
        if len(data) > 51:
            meta = data.pop("_meta", None)
            for k in list(data.keys())[:-50]:
                data.pop(k, None)
            if meta is not None:
                data["_meta"] = meta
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
    audit_since: int,
    completed_steps: list[dict[str, Any]] | None,
    user_requests: list[str],
    prev_session_id: str | None,
    prev_step: int,
    round_num: int,
    max_rounds: int,
    timeout: float,
) -> tuple[str | None, str | None, str, dict[str, Any] | None]:
    """Return (session_id, verdict, gaps, capture)."""
    effort = os.environ.get("WORKFLOW_GOAL_AUDIT_EFFORT", "").strip() or DEFAULT_EFFORT
    turn_rows = [r for r in rows if int(r.get("step_index", -1)) > audit_since]
    delta_rows = [r for r in rows if int(r.get("step_index", -1)) > prev_step] if prev_step >= 0 else turn_rows

    values = {
        "transcriptPath": str(transcript_path),
        "transcriptScript": str(TRANSCRIPT_SCRIPT),
        "cwd": cwd,
        "checklistSection": _checklist_section(completed_steps),
        "reviewActivitySection": _review_activity_section(
            rows,
            prev_step if prev_step >= 0 else audit_since,
            transcript_path=transcript_path,
            include_earlier_summary=not prev_session_id,
        ),
        "gitStatusSection": _git_status_section(cwd) if not prev_session_id else "",
        "userRequests": _format_user_requests(user_requests),
        "turnCalls": _clip_block(format_calls_only(turn_rows, full=False), 2500),
        "deltaCalls": _clip_block(format_calls_only(delta_rows, full=False), 2500),
        "finalReply": _extract_final_reply(rows, prev_step if prev_step >= 0 else audit_since),
        "sinceStep": str(prev_step),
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

    try:
        max_rounds = int(os.environ.get("WORKFLOW_GOAL_AUDIT_MAX_ROUNDS", str(DEFAULT_MAX_ROUNDS)))
    except ValueError:
        max_rounds = DEFAULT_MAX_ROUNDS
    try:
        audit_timeout = float(os.environ.get("WORKFLOW_GOAL_AUDIT_TIMEOUT", str(DEFAULT_AUDIT_TIMEOUT)))
    except ValueError:
        audit_timeout = DEFAULT_AUDIT_TIMEOUT

    conv_id = str(payload.get("conversationId") or "unknown")
    state = _load_state(conv_id)
    rows_all = load_rows(transcript_path)
    last_passed_step = _advance_completed_builtin_handoff(
        state, rows_all, transcript_path=transcript_path, max_rounds=max_rounds
    )

    last_user_step, audit_since, max_step, latest_steps, user_requests, edited_files, rows = _inspect_transcript(
        transcript_path, last_passed_step=last_passed_step, rows=rows_all
    )
    if last_user_step < 0 or not edited_files:
        print("{}")
        return

    if latest_steps and any(s.get("status") in ("in_progress", "pending") for s in latest_steps):
        print("{}")
        return

    key = str(last_user_step)
    entry = dict(state.get(key) or {})

    if entry.get("done") is True:
        print("{}")
        return

    prev_rounds = int(entry.get("rounds", 0))
    if prev_rounds >= max_rounds:
        entry["done"] = True
        state[key] = entry
        _set_last_passed_step(state, max_step)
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
        entry["builtin_handoff"] = True
        entry["rounds"] = prev_rounds + 1
        entry["last_reviewed_step"] = max_step
        state.pop(key, None)
        state[key] = entry
        _save_state(conv_id, state)
        review_activity = _review_activity_section(
            rows, audit_since, transcript_path=transcript_path, include_earlier_summary=True
        )
        reason = _format_builtin_fallback(
            user_requests,
            latest_steps,
            transcript_path,
            review_activity,
            audit_since=audit_since,
            max_step=max_step,
            max_rounds=max_rounds,
        )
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
            audit_since=audit_since,
            completed_steps=latest_steps,
            user_requests=user_requests,
            prev_session_id=entry.get("session_id"),
            prev_step=prev_step,
            round_num=prev_rounds + 1,
            max_rounds=max_rounds,
            timeout=audit_timeout,
        )
    except Exception as exc:
        print(f"goal_audit: codex failed ({exc}); falling back to builtin", file=sys.stderr)
        if prev_rounds == 0:
            _emit_builtin_fallback()
        else:
            print("{}")
        return

    if verdict == "pass" or verdict is None:
        if verdict is None:
            print("goal_audit: unparseable verdict; failing open", file=sys.stderr)
        else:
            _apply_capture(capture, cwd)
            entry["done"] = True
            entry["last_reviewed_step"] = max_step
            if session_id:
                entry["session_id"] = session_id
            state.pop(key, None)
            state[key] = entry
            _set_last_passed_step(state, max_step)
            _save_state(conv_id, state)
        print("{}")
        return

    # verdict == "gaps"
    next_rounds = prev_rounds + 1
    entry["rounds"] = next_rounds
    entry["last_reviewed_step"] = max_step
    if session_id:
        entry["session_id"] = session_id
    state.pop(key, None)
    state[key] = entry
    _save_state(conv_id, state)

    reason = _format_feedback(gaps, round_num=next_rounds, max_rounds=max_rounds)
    print(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False))


if __name__ == "__main__":
    main()
