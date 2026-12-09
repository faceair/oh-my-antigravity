#!/usr/bin/env python3
"""PreInvocation hook: inject Engineering Workflow rules once per compaction epoch on top-level user sessions."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

INJECTED_MARKER = "# Engineering Workflow"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = PLUGIN_ROOT / "prompts" / "workflow_rules.md"
CONFIG_PATH = PLUGIN_ROOT / "workflow.json"


def _has_codex_bin() -> bool:
    env_bin = os.environ.get("CODEX_BIN", "").strip()
    if env_bin:
        expanded = os.path.expanduser(env_bin)
        return Path(expanded).is_file() or bool(shutil.which(expanded))
    if shutil.which("codex"):
        return True
    candidates = [
        Path.home() / ".local" / "bin" / ("codex.cmd" if os.name == "nt" else "codex"),
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.insert(0, Path(appdata) / "npm" / "codex.cmd")
    if os.name == "nt":
        candidates.append(Path.home() / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe")
    return any(cand.is_file() for cand in candidates)


def _resolve_reviewer_backend() -> str:
    mode = os.environ.get("WORKFLOW_REVIEWER", "").strip().lower()
    if mode not in ("auto", "codex", "builtin"):
        mode = "auto"
        if CONFIG_PATH.is_file():
            try:
                loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg_mode = str(loaded.get("reviewer") or "").strip().lower()
                    if cfg_mode in ("auto", "codex", "builtin"):
                        mode = cfg_mode
            except Exception:
                pass
    if mode == "builtin":
        return "builtin"
    if mode == "codex":
        return "codex"
    return "codex" if _has_codex_bin() else "builtin"


def _state_path() -> Path:
    default_dir = str(Path.home() / ".gemini" / "antigravity" / "plugin_data" / "workflow")
    data_dir = Path(os.environ.get("PLUGIN_DATA", default_dir)).expanduser()
    return data_dir / "injected_sessions.json"


def _is_parent_agent_message(obj: dict) -> bool:
    if obj.get("type") != "SYSTEM_MESSAGE":
        return False
    content = str(obj.get("content") or "")
    body = content.split("<SYSTEM_MESSAGE>\n", 1)[-1]
    return body.startswith("[Message]") and "sender=" in body[:160]


def _is_user_session(transcript_path: str | None, last_user_input: str | None = None) -> bool:
    """Return True for top-level user sessions; False for subagents started by a parent message."""
    if isinstance(transcript_path, str) and transcript_path.strip():
        p = Path(transcript_path.strip())
        if p.is_file() and p.stat().st_size > 0:
            try:
                with p.open("r", encoding="utf-8", errors="replace") as f:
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
                        if _is_parent_agent_message(obj):
                            return False
                        if obj.get("type") == "USER_INPUT":
                            return True
                return False
            except OSError:
                pass
    return bool(isinstance(last_user_input, str) and last_user_input.strip())


def _transcript_epoch_state(transcript_path: str | None, marker: str) -> tuple[int, bool]:
    """Return (checkpoint_count, has_marker_after_last_checkpoint) from transcript.jsonl."""
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return 0, False
    p = Path(transcript_path.strip())
    if not p.is_file():
        return 0, False
    checkpoints = 0
    has_marker = False
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"CHECKPOINT"' not in line and '"SYSTEM_MESSAGE"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_type = obj.get("type")
                if step_type == "CHECKPOINT":
                    checkpoints += 1
                    has_marker = False
                elif step_type == "SYSTEM_MESSAGE" and marker in str(obj.get("content") or ""):
                    has_marker = True
    except OSError:
        pass
    return checkpoints, has_marker


def _epoch_key(conversation_id: str, epoch: int) -> str:
    return f"{conversation_id}:{epoch}"


def _already_injected(conversation_id: str | None, epoch: int, has_marker: bool) -> bool:
    if has_marker:
        return True
    if conversation_id:
        sf = _state_path()
        if sf.is_file():
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    key = _epoch_key(conversation_id, epoch)
                    if key in data or (epoch == 0 and conversation_id in data):
                        return True
            except Exception:
                pass
    return False


def _mark_injected(conversation_id: str | None, epoch: int) -> None:
    if not conversation_id:
        return
    sf = _state_path()
    try:
        data: list[str] = []
        if sf.is_file():
            loaded = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                data = [x for x in loaded if isinstance(x, str)]
        key = _epoch_key(conversation_id, epoch)
        if key not in data:
            data.append(key)
        if len(data) > 500:
            data = data[-500:]
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _adapt_rules_text(text: str, *, is_windows: bool, reviewer_backend: str) -> str:
    if reviewer_backend == "builtin":
        text = text.replace(
            "### 3. `reviewer` Gate (`agy-reviewer` CLI in `$PATH`)",
            "### 3. `reviewer` Gate (built-in `reviewer` subagent)",
        )
        text = text.replace(
            "- **How to Call (Event-Driven Background Tasks)**:\n"
            "  - Launch `agy-reviewer [-m design|review|triage] <<'EOF' ... EOF` via `run_command(..., WaitMsBeforeAsync=500)`. Zero flags are required (`cwd` and conversation history are auto-detected from env), and exit **automatically wakes Main**—never poll in a loop.\n"
            "  - Include in stdin: user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output.\n"
            "  - For multi-subsystem or multi-risk changes, launch multiple parallel `run_command(WaitMsBeforeAsync=500)` calls (one per slice, overlapping files where needed to catch cross-boundary seams) so each slice wakes Main independently. Use `manage_task(status|kill)` to inspect or cancel running reviews.",
            "- **How to Call (Built-In Read-Only Subagent)**:\n"
            "  - Launch `invoke_subagent(TypeName: \"reviewer\", Role: \"Independent Reviewer\", Prompt: \"...\")` (keep default `Model: \"inherit\"`); it runs asynchronously in the background and messages Main on completion—never poll in a loop.\n"
            "  - Include in the prompt: mode (`design` / `review` / `triage`), raw user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output.\n"
            "  - For multi-subsystem or multi-risk changes, launch multiple parallel `reviewer` subagents (one per slice, overlapping files where needed to catch cross-boundary seams).",
        )
        text = text.replace(
            "Re-verify accepted `P0–P1` fixes via `agy-reviewer -r <session_id> <<'EOF' ... EOF` (`WaitMsBeforeAsync=500`)",
            "Re-verify accepted `P0–P1` fixes via `send_message` to the same `reviewer` subagent",
        )
        return text

    if is_windows:
        text = text.replace(
            "`agy-reviewer [-m design|review|triage] <<'EOF' ... EOF`",
            "`@' ... '@ | agy-reviewer [-m design|review|triage]`",
        )
        text = text.replace(
            "`agy-reviewer -r <session_id> <<'EOF' ... EOF`",
            "`@' ... '@ | agy-reviewer -r <session_id>`",
        )
    text = text.replace(
        "Use `manage_task(status|kill)` to inspect or cancel running reviews.",
        "Use `manage_task(status|kill)` to inspect or cancel running reviews. If `agy-reviewer` fails because Codex CLI is unavailable or unauthenticated, fall back to `invoke_subagent(TypeName: \"reviewer\", Role: \"Independent Reviewer\", Prompt: \"...\")`.",
    )
    return text


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return

    conversation_id = payload.get("conversationId")
    transcript_path = payload.get("transcriptPath")
    epoch, has_marker = _transcript_epoch_state(transcript_path, INJECTED_MARKER)

    # On initial epoch (no compaction yet), only inject on invocationNum == 0.
    # After compaction (epoch > 0), allow immediate re-injection even mid-turn.
    if epoch == 0 and payload.get("invocationNum", 0) != 0:
        print("{}")
        return

    if _already_injected(conversation_id, epoch, has_marker):
        print("{}")
        return

    if not _is_user_session(transcript_path, payload.get("lastUserInput")):
        print("{}")
        return

    if not RULES_PATH.is_file():
        print("{}")
        return

    try:
        rules_text = RULES_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        print("{}")
        return

    if not rules_text:
        print("{}")
        return

    rules_text = _adapt_rules_text(
        rules_text,
        is_windows=(os.name == "nt"),
        reviewer_backend=_resolve_reviewer_backend(),
    )

    _mark_injected(conversation_id, epoch)
    output = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": rules_text,
                }
            }
        ]
    }
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
