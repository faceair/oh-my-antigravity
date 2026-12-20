#!/usr/bin/env python3
"""PreInvocation hook: inject Engineering Workflow rules once per compaction epoch on top-level user sessions."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

INJECTED_MARKER = "# Engineering Workflow"
DEFAULT_WORKER_MODEL = "Gemini Helium (XHigh)"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
RULES_PATH = PLUGIN_ROOT / "prompts" / "rules.md"
CONFIG_PATH = PLUGIN_ROOT / "workflow.json"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from reviewer import _env_str, _resolve_codex_bin  # noqa: E402

_INLINE_COND_RE = re.compile(
    r"<!--\s*if:([A-Za-z0-9_]+)\s*-->((?:(?!<!--\s*if:|<!--\s*endif\s*-->)[\s\S])*?)<!--\s*endif\s*-->"
)
_BLOCK_COND_RE = re.compile(
    r"(?m)^<!--\s*if:([A-Za-z0-9_]+)\s*-->\n((?:(?!<!--\s*if:|<!--\s*endif\s*-->)[\s\S])*?)^<!--\s*endif\s*-->\n?"
)


def _has_runtime() -> bool:
    return (PLUGIN_ROOT.parent / "runtime" / "plugin.json").is_file() and bool(shutil.which("agy-eval"))


def _has_codex_bin() -> bool:
    resolved = _resolve_codex_bin()
    return Path(resolved).is_file() or bool(shutil.which(resolved))


def _load_workflow_config() -> dict:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _resolve_reviewer_backend(cfg: dict) -> str:
    mode = _env_str("WORKFLOW_REVIEWER").lower()
    if mode not in ("auto", "codex", "builtin"):
        mode = "auto"
        cfg_mode = str(cfg.get("reviewer") or "").strip().lower()
        if cfg_mode in ("auto", "codex", "builtin"):
            mode = cfg_mode
    if mode == "builtin":
        return "builtin"
    if mode == "codex":
        return "codex"
    return "codex" if _has_codex_bin() else "builtin"


def _resolve_worker_model(cfg: dict) -> str:
    env_val = _env_str("WORKFLOW_WORKER_MODEL")
    if env_val:
        return env_val
    cfg_val = cfg.get("worker_model")
    if isinstance(cfg_val, str) and cfg_val.strip():
        return cfg_val.strip()
    return DEFAULT_WORKER_MODEL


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
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(sf.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp_name, sf)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        pass


def _render_conditionals(text: str, flags: dict[str, bool]) -> str:
    while True:
        new_text, count = _BLOCK_COND_RE.subn(
            lambda m: m.group(2) if flags.get(m.group(1), False) else "",
            text,
        )
        if count == 0:
            new_text, count = _INLINE_COND_RE.subn(
                lambda m: m.group(2) if flags.get(m.group(1), False) else "",
                text,
            )
        if count == 0:
            break
        text = new_text
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _adapt_rules_text(
    text: str,
    *,
    is_windows: bool,
    reviewer_backend: str,
    worker_model: str = DEFAULT_WORKER_MODEL,
    has_runtime: bool = True,
) -> str:
    flags = {
        "reviewer_codex": reviewer_backend != "builtin",
        "reviewer_builtin": reviewer_backend == "builtin",
        "runtime": has_runtime,
        "no_runtime": not has_runtime,
        "windows": is_windows,
        "posix": not is_windows,
    }
    return _render_conditionals(text, flags).replace("{{worker_model}}", worker_model)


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

    cfg = _load_workflow_config()
    rules_text = _adapt_rules_text(
        rules_text,
        is_windows=(os.name == "nt"),
        reviewer_backend=_resolve_reviewer_backend(cfg),
        worker_model=_resolve_worker_model(cfg),
        has_runtime=_has_runtime(),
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
