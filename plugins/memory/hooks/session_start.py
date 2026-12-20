#!/usr/bin/env python3
"""PreInvocation hook: record user session and inject project memory once per compaction epoch."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import atomic_write_json, get_memory_root, record_session, resolve_project_dir

TOTAL_CHAR_BUDGET = 18000  # ~5,000 tokens
MEMORY_MD_FALLBACK_CAP = 8000
INJECTED_MARKER = "# Memory Guidance"


def _is_parent_agent_message(obj: dict) -> bool:
    if obj.get("type") != "SYSTEM_MESSAGE":
        return False
    content = str(obj.get("content") or "")
    body = content.split("<SYSTEM_MESSAGE>\n", 1)[-1]
    return body.startswith("[Message]") and "sender=" in body[:160]


def _inspect_transcript(
    transcript_path: str | None,
    marker: str,
    last_user_input: str | None = None,
) -> tuple[bool, int, bool]:
    """Single pass over transcript.jsonl -> (is_user, checkpoint_count, has_marker_after_last_checkpoint)."""
    fallback_is_user = bool(isinstance(last_user_input, str) and last_user_input.strip())
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return fallback_is_user, 0, False
    p = Path(transcript_path.strip())
    try:
        if not p.is_file() or p.stat().st_size == 0:
            return fallback_is_user, 0, False
        is_user: bool | None = None
        checkpoints = 0
        has_marker = False
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if (
                    '"CHECKPOINT"' not in line
                    and '"SYSTEM_MESSAGE"' not in line
                    and '"USER_INPUT"' not in line
                ):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_type = obj.get("type")
                if is_user is None:
                    if _is_parent_agent_message(obj):
                        return False, 0, False
                    if step_type == "USER_INPUT":
                        is_user = True
                if step_type == "CHECKPOINT":
                    checkpoints += 1
                    has_marker = False
                elif step_type == "SYSTEM_MESSAGE" and marker in str(obj.get("content") or ""):
                    has_marker = True
        return (is_user is True), checkpoints, has_marker
    except OSError:
        return fallback_is_user, 0, False


def _epoch_key(conversation_id: str, epoch: int) -> str:
    return f"{conversation_id}:{epoch}"


def _already_injected(memory_root: Path, conversation_id: str | None, epoch: int, has_marker: bool) -> bool:
    if has_marker:
        return True
    if conversation_id:
        state_file = memory_root / "state" / "injected_sessions.json"
        if state_file.is_file():
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    key = _epoch_key(conversation_id, epoch)
                    if key in data or (epoch == 0 and conversation_id in data):
                        return True
            except Exception:
                pass
    return False


def _mark_injected(memory_root: Path, conversation_id: str | None, epoch: int) -> None:
    if not conversation_id:
        return
    state_file = memory_root / "state" / "injected_sessions.json"
    try:
        data: list[str] = []
        if state_file.is_file():
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                data = [x for x in loaded if isinstance(x, str)]
        key = _epoch_key(conversation_id, epoch)
        if key not in data:
            data.append(key)
        if len(data) > 500:
            data = data[-500:]
        atomic_write_json(state_file, data)
    except Exception:
        pass


SNAPSHOT_SKIP = {".git", "node_modules", "target", "__pycache__", ".DS_Store", ".venv", "venv", "dist", "build"}
SNAPSHOT_MAX_ENTRIES = 30
SNAPSHOT_MAX_GIT_LINES = 15


def _build_workspace_snapshot(workspace: str | None) -> str:
    if not workspace:
        return ""
    ws = Path(workspace)
    if not ws.is_dir() or ws == ws.parent:
        return ""
    lines: list[str] = []
    try:
        entries: list[str] = []
        for p in sorted(ws.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if p.name in SNAPSHOT_SKIP:
                continue
            entries.append(p.name + ("/" if p.is_dir() else ""))
            if len(entries) >= SNAPSHOT_MAX_ENTRIES:
                entries.append("...")
                break
        if entries:
            lines.append("Top-level: " + ", ".join(entries))
    except OSError:
        pass

    if (ws / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "status", "--short", "-b"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                timeout=0.3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                git_lines = proc.stdout.strip().splitlines()
                if len(git_lines) > SNAPSHOT_MAX_GIT_LINES:
                    extra = len(git_lines) - SNAPSHOT_MAX_GIT_LINES
                    git_lines = git_lines[:SNAPSHOT_MAX_GIT_LINES] + [f"... (+{extra} more)"]
                lines.append("Git:\n" + "\n".join(git_lines))
        except Exception:
            pass
    return "\n".join(lines)[:1000]


def _read_nonempty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _truncate_lines(text: str, budget: int, pointer_note: str) -> str:
    if len(text) <= budget:
        return text
    avail = max(0, budget - len(pointer_note) - 2)
    lines = text.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        add_len = len(line) + (1 if kept else 0)
        if used + add_len > avail:
            break
        kept.append(line)
        used += add_len
    if not kept:
        return text[:avail].rstrip() + "\n" + pointer_note
    return "\n".join(kept) + "\n" + pointer_note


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
    is_user, epoch, has_marker = _inspect_transcript(transcript_path, INJECTED_MARKER, payload.get("lastUserInput"))

    if not is_user:
        print("{}")
        return

    if epoch == 0 and payload.get("invocationNum", 0) != 0:
        print("{}")
        return

    if _already_injected(memory_root, conversation_id, epoch, has_marker):
        print("{}")
        return

    workspace, project_dir = resolve_project_dir(workspace_paths, cwd, memory_root)
    if epoch == 0:
        record_session(
            conversation_id,
            workspace,
            transcript_path,
            "PreInvocation",
            memory_root,
            project_name=project_dir.name if project_dir else None,
        )
    _mark_injected(memory_root, conversation_id, epoch)

    global_mem = _read_nonempty(memory_root / "global" / "MEMORY.md")

    summary_text = ""
    learned_text = ""
    memory_md_path: Path | None = None
    learned_path: Path | None = None

    if project_dir is not None and project_dir.is_dir():
        summary_text = _read_nonempty(project_dir / "memory_summary.md")
        mem_path = project_dir / "MEMORY.md"
        raw_mem = _read_nonempty(mem_path)
        if raw_mem:
            memory_md_path = mem_path
            if not summary_text:
                summary_text = _truncate_lines(
                    raw_mem,
                    MEMORY_MD_FALLBACK_CAP,
                    f"... (truncated; read full MEMORY.md at {memory_md_path})",
                )
        l_path = project_dir / "learned.md"
        learned_text = _read_nonempty(l_path)
        if learned_text:
            learned_path = l_path

    header_lines = [
        "# Memory Guidance",
        f"Project memory root: `{project_dir}`" if project_dir else f"Memory root: `{memory_root}`",
    ]
    if memory_md_path:
        header_lines.append(f"- Full `MEMORY.md`: `{memory_md_path}`")
    if learned_path:
        header_lines.append(f"- Full `learned.md`: `{learned_path}`")
    header_lines.extend([
        "Rules:",
        "- Memory is heuristic context; verify against current repo state, runtime output, and user instructions when they conflict.",
        "- Persist only durable facts/prefs (`learn`) or repeatable playbooks (`manage_skill`, `scope='project'` by default) sparingly via `memory_store`; skip anything restating code/`AGENTS.md`/skills or mechanically enforceable via types/lint/tests.",
    ])

    sections = ["\n".join(header_lines)]
    remaining = TOTAL_CHAR_BUDGET - len(sections[0])

    snapshot_text = _build_workspace_snapshot(workspace)
    if snapshot_text and remaining > 200:
        block = f"## Workspace Snapshot\n{snapshot_text}"
        sections.append(block)
        remaining -= len(block) + 2

    if summary_text and remaining > 200:
        block = f"## Memory Summary\n{summary_text}"
        if len(block) > remaining:
            block = _truncate_lines(
                block,
                remaining,
                f"... (truncated; read full memory at {memory_md_path or project_dir})",
            )
        sections.append(block)
        remaining -= len(block) + 2

    if global_mem and remaining > 200:
        block = f"## Global Memory\n{global_mem}"
        if len(block) > remaining:
            block = _truncate_lines(
                block,
                remaining,
                f"... (truncated; read full global memory at {memory_root / 'global' / 'MEMORY.md'})",
            )
        sections.append(block)
        remaining -= len(block) + 2

    if learned_text and remaining > 200:
        pointer = f"... (truncated; search full learned notes on demand with rg at {learned_path})"
        prefix = "## Learned Lessons (newest-first; verify against repo before relying)\n"
        if len(prefix) + len(learned_text) <= remaining:
            sections.append(prefix + learned_text)
        else:
            body_budget = max(0, remaining - len(prefix))
            clipped = _truncate_lines(learned_text, body_budget, pointer)
            sections.append(prefix + clipped)

    output = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "\n\n".join(sections),
                }
            }
        ]
    }
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
