#!/usr/bin/env python3
"""Fast transcript dehydrator for Antigravity's transcript.jsonl.

Strips system-injected hook boilerplate, thinking traces, and token metadata,
and renders a compact markdown-style view indexed by [S<step_index>].
When --full is passed and a row has `truncated_fields`, automatically resolves
the full payload from sibling `transcript_full.jsonl` if present.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PREVIEW_TEXT_LIMIT = 800
PREVIEW_RESULT_LIMIT = 400
SKIP_TOOLS = {"update_focus"}
CONV_ID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)


@dataclass(frozen=True)
class SubagentEvent:
    kind: str  # "invoke" | "send_message"
    step: int
    conversation_id: str | None
    args: dict[str, Any]


def unquote_arg(val: Any) -> Any:
    if not isinstance(val, str):
        return val
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] in "[{" and s[-1] in "]}")):
        try:
            return json.loads(s)
        except Exception:
            return val
    return val


def parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            return {}
    if not isinstance(raw_args, dict):
        return {}
    return {k: unquote_arg(v) for k, v in raw_args.items()}


def extract_user_request(content: str) -> str:
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
    return m.group(1).strip() if m else content.strip()


def clip_block(
    text: str,
    max_chars: int,
    *,
    empty: str = "(none)",
    suffix: str = "\n... [truncated; use transcript.py]",
) -> str:
    text = text.strip()
    if not text:
        return empty
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - len(suffix))].rstrip() + suffix


def _clip(text: str, limit: int, full: bool) -> str:
    if full:
        return text.strip()
    return clip_block(text, limit, empty="", suffix="...")


def _summarize_tool_call(tc: dict[str, Any], full: bool = False) -> str:
    name = str(tc.get("name") or tc.get("tool_name") or "tool")
    raw_args = tc.get("args") or tc.get("arguments") or {}
    if isinstance(raw_args, str):
        parsed = parse_tool_args(raw_args)
        args = parsed if parsed or not raw_args.strip() else {"raw": raw_args}
    elif isinstance(raw_args, dict):
        args = parse_tool_args(raw_args)
    else:
        return f"{name}()"

    if full and name in ("run_command", "invoke_subagent", "send_message"):
        parts = [f"  {k}: {v}" for k, v in args.items()]
        return f"{name}:\n" + "\n".join(parts)

    if name == "run_command":
        cmd = str(args.get("CommandLine") or "").strip()
        first = cmd.splitlines()[0].strip() if cmd else ""
        lines = len(cmd.splitlines())
        suffix = f" ... ({lines} lines)" if lines > 1 else ""
        return f"run_command: {first[:100]}{suffix}"

    if name in ("read_file", "view_file"):
        path = args.get("Path") or args.get("AbsolutePath") or ""
        start = args.get("StartLine")
        end = args.get("EndLine")
        rng = f":{start}-{end}" if start or end else ""
        return f"{name} {path}{rng}"

    if name in ("edit_file", "write_file"):
        path = args.get("Path") or args.get("TargetFile") or ""
        return f"{name} {path}"

    if name == "update_steps":
        steps = args.get("steps")
        if isinstance(steps, list):
            parts = [f"[{s.get('status', '?')}] {s.get('title', '')}" for s in steps if isinstance(s, dict)]
            return f"update_steps: {', '.join(parts)}"
        return "update_steps"

    if name == "invoke_subagent":
        tname = args.get("TypeName") or ""
        role = args.get("Role") or ""
        return f"invoke_subagent({tname}, role={role})"

    if name == "send_message":
        recip = args.get("Recipient") or ""
        msg = _clip(str(args.get("Message") or ""), 80, False)
        return f"send_message({recip}): {msg}"

    if name == "ask_question":
        return "ask_question"

    brief = ", ".join(f"{k}={_clip(str(v), 60, full)}" for k, v in list(args.items())[:3])
    return f"{name}({brief})"


def load_rows(transcript_path: Path) -> list[dict[str, Any]]:
    """Load deduplicated rows ordered by step_index."""
    by_step: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    if not transcript_path.is_file():
        return []
    with transcript_path.open("r", encoding="utf-8", errors="replace") as f:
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
            step = obj.get("step_index")
            if isinstance(step, int):
                if step not in by_step:
                    order.append(step)
                by_step[step] = obj
    return [by_step[s] for s in sorted(order)]


def extract_conversation_history(transcript_path: str | Path, max_chars: int = 7000) -> str:
    """Distill User + final Assistant replies from transcript.jsonl within max_chars.

    Shared by `reviewer.py` (`agy-reviewer`) and `goal_audit.py` so both paths use
    one transcript parser. Preserves the opening exchange plus as many recent turns as fit.
    """
    rows = load_rows(Path(transcript_path))
    if not rows:
        return ""

    entries: list[str] = []
    for row in rows:
        tp = row.get("type")
        content = row.get("content")
        if tp == "USER_INPUT":
            if not isinstance(content, str) or not content.strip():
                continue
            clean = extract_user_request(content)
            if clean:
                entries.append(f"[User] {_clip(clean, 1200, False)}")
        elif tp == "PLANNER_RESPONSE":
            if row.get("tool_calls"):
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            entries.append(f"[Assistant] {_clip(content, 500, False)}")

    if not entries:
        return ""

    joined = "\n\n".join(entries)
    if len(joined) <= max_chars:
        return joined

    head_count = 2 if len(entries) >= 2 and entries[0].startswith("[User]") and entries[1].startswith("[Assistant]") else 1
    head = entries[:head_count]
    rest = entries[head_count:]

    head_text = "\n\n".join(head)
    marker_budget = 64
    avail = max_chars - len(head_text) - marker_budget
    tail: list[str] = []
    used = 0
    for item in reversed(rest):
        add = len(item) + (2 if tail else 0)
        if used + add > avail:
            break
        tail.append(item)
        used += add
    tail.reverse()

    omitted = len(rest) - len(tail)
    parts = [head_text]
    if omitted > 0:
        parts.append(f"... [{omitted} earlier messages omitted] ...")
    if tail:
        parts.append("\n\n".join(tail))
    return "\n\n".join(parts)


def load_full_row(transcript_path: Path, target_step: int) -> dict[str, Any] | None:
    full_path = transcript_path.with_name("transcript_full.jsonl")
    if not full_path.is_file():
        return None
    matched: dict[str, Any] | None = None
    with full_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if f'"step_index":{target_step}' not in line and f'"step_index": {target_step}' not in line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("step_index") == target_step:
                matched = obj
    return matched


_AGENT_MSG_RE = re.compile(
    r"\[Message\][^\n]*?\bsender=(\S+)[^\n]*?\bcontent=([\s\S]+)$"
)


def extract_agent_message(content: str) -> tuple[str, str] | None:
    body = content.split("<SYSTEM_MESSAGE>\n", 1)[-1]
    body = re.sub(r"\n?</SYSTEM_MESSAGE>\s*$", "", body).strip()
    m = _AGENT_MSG_RE.match(body)
    if not m:
        return None
    return m.group(1).strip(), m.group(2).strip()


def _is_ignored_system_message(content: str) -> bool:
    if not content:
        return True
    markers = (
        "PreInvocation hook",
        "Memory Guidance",
        "Runtime (`agy-eval`)",
        "# Engineering Workflow",
    )
    return any(m in content for m in markers)


def resolve_full_row(row: dict[str, Any], *, full: bool, transcript_path: Path | None) -> dict[str, Any]:
    step = row.get("step_index")
    if full and row.get("truncated_fields") and transcript_path is not None and isinstance(step, int):
        resolved = load_full_row(transcript_path, step)
        if resolved is not None:
            return resolved
    return row


def iter_subagent_calls(
    rows: list[dict[str, Any]],
    *,
    transcript_path: Path | None = None,
    full: bool = False,
    min_step: int | None = None,
    max_step: int | None = None,
) -> Iterator[SubagentEvent]:
    """Yield invoke_subagent (matched to following result UUIDs) and send_message events in order."""
    for idx, row in enumerate(rows):
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        raw_step = row.get("step_index")
        if not isinstance(raw_step, int):
            if min_step is not None or max_step is not None:
                continue
            step = -1
        else:
            step = raw_step
        if min_step is not None and step < min_step:
            continue
        if max_step is not None and step > max_step:
            continue
        tcs = [tc for tc in (row.get("tool_calls") or []) if isinstance(tc, dict)]
        has_invoke = any(str(tc.get("name") or tc.get("tool_name") or "").lower() == "invoke_subagent" for tc in tcs)
        has_send = any(str(tc.get("name") or tc.get("tool_name") or "").lower() == "send_message" for tc in tcs)
        if not has_invoke and not has_send:
            continue
        if full:
            row = resolve_full_row(row, full=True, transcript_path=transcript_path)
            tcs = [tc for tc in (row.get("tool_calls") or []) if isinstance(tc, dict)]
        result_rows: list[dict[str, Any]] = []
        if has_invoke:
            for nxt in rows[idx + 1 :]:
                if nxt.get("type") in ("PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE", "CHECKPOINT"):
                    break
                result_rows.append(nxt)
        for i, tc in enumerate(tcs):
            name = str(tc.get("name") or tc.get("tool_name") or "").lower()
            if name == "invoke_subagent":
                args = parse_tool_args(tc.get("args") or tc.get("arguments"))
                cid: str | None = None
                if i < len(result_rows):
                    matches = CONV_ID_RE.findall(str(result_rows[i].get("content") or ""))
                    if matches:
                        cid = matches[0].lower()
                yield SubagentEvent(kind="invoke", step=step, conversation_id=cid, args=args)
            elif name == "send_message":
                args = parse_tool_args(tc.get("args") or tc.get("arguments"))
                rcpt = str(args.get("Recipient") or "").strip().lower() or None
                yield SubagentEvent(kind="send_message", step=step, conversation_id=rcpt, args=args)


def format_row(row: dict[str, Any], *, full: bool = False, transcript_path: Path | None = None) -> str:
    step = row.get("step_index")
    tp = row.get("type")
    row = resolve_full_row(row, full=full, transcript_path=transcript_path)

    content = row.get("content")
    text = content if isinstance(content, str) else ""

    if tp == "USER_INPUT":
        clean = extract_user_request(text)
        if not clean:
            return ""
        return f"[S{step}] USER:\n{_clip(clean, 1500, full)}\n\n"

    if tp == "SYSTEM_MESSAGE":
        msg = extract_agent_message(text)
        if msg is not None:
            sender, body = msg
            return f"[S{step}] MESSAGE (from {sender}):\n{_clip(body, PREVIEW_TEXT_LIMIT, full)}\n\n"
        if _is_ignored_system_message(text):
            return ""
        if "Stop hook blocked termination:" in text:
            body = text.split("Stop hook blocked termination:", 1)[-1].strip()
            body = re.sub(r"</SYSTEM_MESSAGE>\s*$", "", body).strip()
            return f"[S{step}] STOP_HOOK:\n{_clip(body, 600, full)}\n\n"
        return ""

    if tp == "PLANNER_RESPONSE":
        parts: list[str] = []
        if text.strip():
            parts.append(_clip(text, PREVIEW_TEXT_LIMIT, full))
        tcs = row.get("tool_calls") or []
        if isinstance(tcs, list):
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or tc.get("tool_name") or "")
                if name in SKIP_TOOLS:
                    continue
                parts.append(f"  -> {_summarize_tool_call(tc, full=full)}")
        if not parts:
            return ""
        return f"[S{step}] ASSISTANT:\n" + "\n".join(parts) + "\n\n"

    if tp == "CHECKPOINT":
        return f"[S{step}] --- CHECKPOINT ---\n\n"

    # Tool outputs (GENERIC or specific tool step types)
    if text.strip():
        lines = text.strip().splitlines()
        # Strip noisy Created At / Completed At headers in preview mode
        if not full:
            lines = [ln for ln in lines if not ln.startswith(("Created At:", "Completed At:"))]
        body = "\n".join(lines).strip()
        if not body:
            return ""
        return f"[S{step}] RESULT ({tp}):\n{_clip(body, PREVIEW_RESULT_LIMIT, full)}\n\n"

    return ""


def format_calls_only(rows: list[dict[str, Any]], *, full: bool = False, transcript_path: Path | None = None) -> str:
    out: list[str] = []
    for row in rows:
        row = resolve_full_row(row, full=full, transcript_path=transcript_path)
        step = row.get("step_index")
        tp = row.get("type")
        if tp == "PLANNER_RESPONSE":
            for tc in row.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or tc.get("tool_name") or "")
                if name in SKIP_TOOLS:
                    continue
                out.append(f"[S{step}] CALL: {_summarize_tool_call(tc, full=full)}")
        elif tp == "SYSTEM_MESSAGE":
            text = row.get("content")
            if isinstance(text, str) and text.strip():
                msg = extract_agent_message(text)
                if msg is not None:
                    sender, body = msg
                    if full:
                        out.append(f"[S{step}] MSG ({sender}):\n{body}")
                    else:
                        first_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
                        if first_lines:
                            summary = _clip(" | ".join(first_lines[:2]), 180, False)
                            out.append(f"[S{step}] MSG ({sender}): {summary}")
        elif tp not in ("USER_INPUT", "CHECKPOINT"):
            text = row.get("content")
            if isinstance(text, str) and text.strip():
                first_lines = [
                    ln.strip()
                    for ln in text.splitlines()
                    if ln.strip() and not ln.startswith(("Created At:", "Completed At:"))
                ]
                if first_lines:
                    if full:
                        out.append(f"[S{step}] OUT:\n" + "\n".join(first_lines))
                    else:
                        summary = _clip(" | ".join(first_lines[:2]), 180, False)
                        out.append(f"[S{step}] OUT:  {summary}")
    return "\n".join(out) + ("\n" if out else "")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Dehydrate Antigravity transcript.jsonl for goal/delivery audit.")
    p.add_argument("transcript", help="Path to transcript.jsonl")
    p.add_argument("--turn", action="store_true", help="Show current turn from last USER_INPUT onward (default)")
    p.add_argument("--users", nargs="?", const=-1, type=int, help="List USER_INPUT messages (optional limit N)")
    p.add_argument("--since", type=int, help="Show entries with step_index > N")
    p.add_argument("--step", type=int, help="Show a single entry by step_index")
    p.add_argument("--range", dest="step_range", help="Show inclusive step_index range A-B")
    p.add_argument("--grep", help="Case-insensitive substring search across entries")
    p.add_argument("--calls", action="store_true", help="Show compact tool calls and result summaries only")
    p.add_argument("--full", action="store_true", help="Disable truncation and resolve transcript_full.jsonl")
    return p


def main(argv: list[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    path = Path(ns.transcript)
    rows = load_rows(path)
    if not rows:
        print("(empty transcript)")
        return 0

    if ns.users is not None:
        users = [r for r in rows if r.get("type") == "USER_INPUT"]
        if ns.users > 0:
            users = users[-ns.users :]
        for r in users:
            r = resolve_full_row(r, full=ns.full, transcript_path=path)
            txt = extract_user_request(str(r.get("content") or "")).replace("\n", " ").strip()
            print(f"[S{r['step_index']}] USER: {_clip(txt, 300, ns.full)}")
        return 0

    if ns.step is not None:
        matched = [r for r in rows if r.get("step_index") == ns.step]
        if not matched:
            print(f"Error: step {ns.step} not found", file=sys.stderr)
            return 2
        if ns.calls:
            sys.stdout.write(format_calls_only(matched, full=ns.full, transcript_path=path))
        else:
            sys.stdout.write(format_row(matched[0], full=ns.full, transcript_path=path))
        return 0

    if ns.step_range:
        try:
            a_str, b_str = ns.step_range.split("-", 1)
            a, b = int(a_str), int(b_str)
        except ValueError:
            print(f"Error: invalid --range {ns.step_range!r}, expected A-B", file=sys.stderr)
            return 2
        matched = [r for r in rows if a <= int(r.get("step_index", -1)) <= b]
        if ns.calls:
            sys.stdout.write(format_calls_only(matched, full=ns.full, transcript_path=path))
        else:
            for r in matched:
                sys.stdout.write(format_row(r, full=ns.full, transcript_path=path))
        return 0

    if ns.grep is not None:
        needle = ns.grep.lower()
        for r in rows:
            if needle in json.dumps(r, ensure_ascii=False).lower():
                sys.stdout.write(format_row(r, full=ns.full, transcript_path=path))
        return 0

    if ns.since is not None:
        selected = [r for r in rows if int(r.get("step_index", -1)) > ns.since]
    else:
        last_user_idx = 0
        for i, r in enumerate(rows):
            if r.get("type") == "USER_INPUT":
                last_user_idx = i
        selected = rows[last_user_idx:]

    if ns.calls:
        sys.stdout.write(format_calls_only(selected, full=ns.full, transcript_path=path))
    else:
        for r in selected:
            sys.stdout.write(format_row(r, full=ns.full, transcript_path=path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
