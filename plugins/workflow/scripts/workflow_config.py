#!/usr/bin/env python3
"""Lazy configuration helpers for the workflow plugin (stdlib only, no import-time I/O)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

DEFAULT_WORKER_MODEL = "Gemini Helium (XHigh)"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "workflow.json"


def load_workflow_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def read_user_env_windows(name: str) -> str:
    """Read HKCU\\Environment on Windows so updates take effect without restarting GUI hosts."""
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            val, _ = winreg.QueryValueEx(key, name)
            return str(val).strip() if isinstance(val, str) else ""
    except Exception:
        return ""


def env_str(name: str) -> str:
    if os.name == "nt":
        reg_val = read_user_env_windows(name)
        if reg_val:
            return reg_val
    return os.environ.get(name, "").strip()


def cfg_str(cfg: dict[str, Any], env_name: str, cfg_key: str, default: str = "") -> str:
    env_val = env_str(env_name)
    if env_val:
        return env_val
    cfg_val = cfg.get(cfg_key)
    if isinstance(cfg_val, str) and cfg_val.strip():
        return cfg_val.strip()
    return default


def resolve_codex_bin() -> str:
    env_bin = env_str("CODEX_BIN")
    if env_bin:
        return os.path.expanduser(env_bin)
    found = shutil.which("codex")
    if found:
        return found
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
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return "codex"


def _has_codex_bin() -> bool:
    resolved = resolve_codex_bin()
    return Path(resolved).is_file() or bool(shutil.which(resolved))


def resolve_reviewer_backend(cfg: dict[str, Any] | None = None, *, config_path: Path = CONFIG_PATH) -> str:
    if cfg is None:
        cfg = load_workflow_config(config_path)
    mode = env_str("WORKFLOW_REVIEWER").lower()
    if mode not in ("auto", "codex", "builtin"):
        cfg_mode = str(cfg.get("reviewer") or "").strip().lower()
        mode = cfg_mode if cfg_mode in ("auto", "codex", "builtin") else "auto"
    if mode == "builtin":
        return "builtin"
    if mode == "codex":
        return "codex"
    return "codex" if _has_codex_bin() else "builtin"


def resolve_worker_model(cfg: dict[str, Any] | None = None, *, config_path: Path = CONFIG_PATH) -> str:
    if cfg is None:
        cfg = load_workflow_config(config_path)
    return cfg_str(cfg, "WORKFLOW_WORKER_MODEL", "worker_model", DEFAULT_WORKER_MODEL)
