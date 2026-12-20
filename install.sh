#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GEMINI_CONFIG_DIR="${GEMINI_CONFIG_DIR:-$HOME/.gemini/config}"
PLUGINS_DIR="$GEMINI_CONFIG_DIR/plugins"
SIDECARS_DIR="$GEMINI_CONFIG_DIR/sidecars"
PYTHON3_BIN="${PYTHON3_BIN:-$(command -v python3 || true)}"
export PATH="$HOME/.bun/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
BUN_BIN="${BUN_BIN:-$(command -v bun || true)}"
CARGO_BIN="${CARGO_BIN:-$(command -v cargo || true)}"
CRON_TZ_VALUE="${CRON_TZ:-Asia/Shanghai}"

WITH_AUTOMATIONS=0
FORCE_AUTOMATIONS=0
SKIP_RUNTIME=0
WITH_BROWSER_RELAY=0
DISABLE_BROWSER=0
DISABLE_COMPUTER=0
REVIEWER_MODE="auto"
WORKER_MODEL=""
DEFAULT_WORKER_MODEL="Gemini Helium (XHigh)"

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS]

Install the oh-my-antigravity plugins (workflow, memory, and runtime) into:
  $PLUGINS_DIR

Options:
  --with-browser-relay  Also stage the unpacked Chrome Relay extension and register its
                        Native Messaging host (~/.gemini/omp-runtime/browser-relay/)
  --no-browser          Disable Chrome Relay browser automation in the runtime plugin
  --no-computer         Disable native desktop computer use in the runtime plugin (skips Rust/Cargo build)
  --reviewer <mode>     Reviewer backend: auto (default; Codex CLI if installed, else built-in
                        reviewer subagent), codex, or builtin
  --worker-model <name> Worker subagent model (default: $DEFAULT_WORKER_MODEL; preserves
                        existing workflow.json value when omitted)
  --skip-runtime        Skip building and installing the runtime plugin
  --with-automations    Also install scheduled automation templates (memory-consolidate,
                        skills-maintain) into $SIDECARS_DIR
  --force-automations   Overwrite existing sidecar.json files when used with --with-automations
  --tz <IANA_TZ>        Timezone for scheduled automations (default: $CRON_TZ_VALUE)
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-browser-relay)
      WITH_BROWSER_RELAY=1
      shift
      ;;
    --no-browser)
      DISABLE_BROWSER=1
      shift
      ;;
    --no-computer)
      DISABLE_COMPUTER=1
      shift
      ;;
    --reviewer)
      [[ $# -ge 2 ]] || { echo "Error: $1 requires a value." >&2; exit 1; }
      REVIEWER_MODE="$2"
      shift 2
      ;;
    --worker-model)
      [[ $# -ge 2 ]] || { echo "Error: $1 requires a value." >&2; exit 1; }
      WORKER_MODEL="$2"
      shift 2
      ;;
    --skip-runtime|--skip-omp-runtime)
      SKIP_RUNTIME=1
      shift
      ;;
    --with-automations)
      WITH_AUTOMATIONS=1
      shift
      ;;
    --force-automations)
      FORCE_AUTOMATIONS=1
      shift
      ;;
    --tz)
      [[ $# -ge 2 ]] || { echo "Error: $1 requires a value." >&2; exit 1; }
      CRON_TZ_VALUE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ "$REVIEWER_MODE" != "auto" && "$REVIEWER_MODE" != "codex" && "$REVIEWER_MODE" != "builtin" ]]; then
  echo "Error: --reviewer must be one of: auto, codex, builtin (got: $REVIEWER_MODE)." >&2
  exit 1
fi

if [[ "$WITH_BROWSER_RELAY" -eq 1 && "$DISABLE_BROWSER" -eq 1 ]]; then
  echo "Error: --with-browser-relay and --no-browser cannot be used together." >&2
  exit 1
fi

if [[ -z "$PYTHON3_BIN" ]]; then
  echo "Error: python3 not found in PATH." >&2
  exit 1
fi

mkdir -p "$PLUGINS_DIR"

echo "Installing workflow and memory plugins to $PLUGINS_DIR ..."
PREV_WORKFLOW_JSON=""
if [[ -f "$PLUGINS_DIR/workflow/workflow.json" ]]; then
  PREV_WORKFLOW_JSON="$(cat "$PLUGINS_DIR/workflow/workflow.json")"
fi
for plugin in workflow memory; do
  mkdir -p "$PLUGINS_DIR/$plugin"
  rsync -a --delete --delete-excluded --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
    "$REPO_DIR/plugins/$plugin/" "$PLUGINS_DIR/$plugin/"
  find "$PLUGINS_DIR/$plugin" -name '*.py' -exec chmod +x {} +
done

mkdir -p "$HOME/.local/bin"
ln -sf "$PLUGINS_DIR/workflow/scripts/reviewer.py" "$HOME/.local/bin/agy-reviewer"
PREV_WORKFLOW_JSON="$PREV_WORKFLOW_JSON" "$PYTHON3_BIN" - "$PLUGINS_DIR/workflow/workflow.json" "$REVIEWER_MODE" "$WORKER_MODEL" "$DEFAULT_WORKER_MODEL" <<'PY'
import json
import os
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
reviewer_mode, worker_model, default_worker_model = sys.argv[2:5]
data = {}
raw_prev = os.environ.get("PREV_WORKFLOW_JSON", "")
if raw_prev.strip():
    try:
        loaded = json.loads(raw_prev)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}
data["reviewer"] = reviewer_mode
if worker_model.strip():
    data["worker_model"] = worker_model.strip()
elif not (isinstance(data.get("worker_model"), str) and data["worker_model"].strip()):
    data["worker_model"] = default_worker_model
cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

RUNTIME_INSTALLED=0
BROWSER_ENABLED=1
COMPUTER_ENABLED=1
if [[ "$DISABLE_BROWSER" -eq 1 ]]; then
  BROWSER_ENABLED=0
fi
if [[ "$DISABLE_COMPUTER" -eq 1 ]]; then
  COMPUTER_ENABLED=0
fi

if [[ "$SKIP_RUNTIME" -eq 1 ]]; then
  echo "Skipping runtime (--skip-runtime)."
elif [[ -z "$BUN_BIN" ]]; then
  echo "Warning: skipping runtime install because bun was not found." >&2
else
  if [[ "$COMPUTER_ENABLED" -eq 1 && -z "$CARGO_BIN" ]]; then
    echo "Warning: cargo not found; installing runtime with computer use disabled (install Rust/Cargo and re-run to enable)." >&2
    COMPUTER_ENABLED=0
  fi

  echo "Preparing runtime plugin (browser=$([[ "$BROWSER_ENABLED" -eq 1 ]] && echo on || echo off), computer=$([[ "$COMPUTER_ENABLED" -eq 1 ]] && echo on || echo off)) ..."
  OMP_SRC="$REPO_DIR/plugins/runtime"
  (
    cd "$OMP_SRC"
    "$BUN_BIN" install --offline >/dev/null 2>&1 || "$BUN_BIN" install
    if [[ "$COMPUTER_ENABLED" -eq 1 ]]; then
      "$CARGO_BIN" build --release --offline --manifest-path native/Cargo.toml >/dev/null 2>&1 || \
        "$CARGO_BIN" build --release --manifest-path native/Cargo.toml

      case "$(uname -s)" in
        Darwin) NATIVE_LIB="native/target/release/libomp_desktop_natives.dylib" ;;
        Linux)  NATIVE_LIB="native/target/release/libomp_desktop_natives.so" ;;
        *)      NATIVE_LIB="native/target/release/omp_desktop_natives.dll" ;;
      esac
      cp -f "$NATIVE_LIB" "native/omp_desktop_natives.node"
    fi
    if [[ "$BROWSER_ENABLED" -eq 1 ]]; then
      "$BUN_BIN" scripts/build-relay-extension.ts
    fi
  )

  # Remove legacy omp-runtime plugin directory if present so Antigravity does not load duplicate MCP servers.
  if [[ -d "$PLUGINS_DIR/omp-runtime" ]]; then
    rm -rf "$PLUGINS_DIR/omp-runtime"
  fi

  echo "Installing runtime plugin to $PLUGINS_DIR/runtime ..."
  mkdir -p "$PLUGINS_DIR/runtime"
  rsync -a --delete \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='.DS_Store' \
    --exclude='node_modules' \
    --exclude='test' \
    --exclude='native/target' \
    --exclude='native/src' \
    --exclude='native/Cargo.toml' \
    --exclude='native/Cargo.lock' \
    --exclude='native/build.rs' \
    --exclude='browser-relay-extension/src' \
    "$OMP_SRC/" "$PLUGINS_DIR/runtime/"

  if [[ "$COMPUTER_ENABLED" -eq 0 ]]; then
    rm -f "$PLUGINS_DIR/runtime/native/omp_desktop_natives.node"
  fi

  cat > "$PLUGINS_DIR/runtime/runtime.json" <<EOF
{
  "browser": $([[ "$BROWSER_ENABLED" -eq 1 ]] && echo true || echo false),
  "computer": $([[ "$COMPUTER_ENABLED" -eq 1 ]] && echo true || echo false)
}
EOF

  cp -f "$REPO_DIR/THIRD-PARTY-NOTICES.md" "$PLUGINS_DIR/runtime/THIRD-PARTY-NOTICES.md"
  find "$PLUGINS_DIR/runtime" -name '*.py' -exec chmod +x {} +
  chmod +x "$PLUGINS_DIR/runtime/src/daemon.ts"
  mkdir -p "$HOME/.local/bin"
  ln -sf "$PLUGINS_DIR/runtime/scripts/eval_cli.py" "$HOME/.local/bin/agy-eval"
  rm -f "$HOME/.local/bin/agy-lsp"
  (
    cd "$PLUGINS_DIR/runtime"
    "$BUN_BIN" install --offline --production >/dev/null 2>&1 || "$BUN_BIN" install --production
  )
  # Stop any running runtime daemon so the next agy-eval call starts on the newly installed code.
  pkill -f "$PLUGINS_DIR/runtime/src/daemon.ts" >/dev/null 2>&1 || true
  rm -f "${OMP_RUNTIME_STATE_DIR:-$HOME/.gemini/omp-runtime}/runtime.sock" \
        "${OMP_RUNTIME_STATE_DIR:-$HOME/.gemini/omp-runtime}/runtime.endpoint.json"
  RUNTIME_INSTALLED=1

  if [[ "$WITH_BROWSER_RELAY" -eq 1 ]]; then
    echo "Registering Chrome Relay Native Messaging host ..."
    (
      cd "$PLUGINS_DIR/runtime"
      "$BUN_BIN" -e '
        import { installBrowserRelay } from "./src/browser/relay/install.ts";
        const stateDir = process.env.OMP_RUNTIME_STATE_DIR || `${process.env.HOME}/.gemini/omp-runtime`;
        const res = await installBrowserRelay({ stateDir, pluginRoot: process.cwd() });
        console.log(res.instructions);
      '
    )
  fi
fi

if [[ "$WITH_AUTOMATIONS" -eq 1 ]]; then
  echo "Installing scheduled automation templates to $SIDECARS_DIR (TZ=$CRON_TZ_VALUE) ..."
  for id in memory-consolidate skills-maintain; do
    target_dir="$SIDECARS_DIR/$id"
    target_file="$target_dir/sidecar.json"
    if [[ -f "$target_file" && "$FORCE_AUTOMATIONS" -ne 1 ]]; then
      echo "  [skip] $target_file already exists (pass --force-automations to overwrite)"
      continue
    fi
    mkdir -p "$target_dir"
    "$PYTHON3_BIN" - "$REPO_DIR/automations/$id.sidecar.json" "$target_file" "$HOME" "$PYTHON3_BIN" "$CRON_TZ_VALUE" <<'PY'
import sys
from pathlib import Path

src, dst, home, pybin, tz = sys.argv[1:6]
text = Path(src).read_text(encoding="utf-8")
text = text.replace("__HOME__", home).replace("__PYTHON3__", pybin).replace("__TZ__", tz)
Path(dst).write_text(text, encoding="utf-8")
PY
    echo "  [ok]   $target_file"
  done
  echo ""
  echo "Reminder: Open Antigravity's Automations dashboard to review permissions and enable"
  echo "          'Memory Consolidate' and 'Skills Maintain'."
fi

echo ""
echo "Done! Installed plugins:"
echo "  - $PLUGINS_DIR/workflow (CLI: $HOME/.local/bin/agy-reviewer)"
echo "  - $PLUGINS_DIR/memory"
if [[ "$RUNTIME_INSTALLED" -eq 1 ]]; then
  echo "  - $PLUGINS_DIR/runtime (CLI: $HOME/.local/bin/agy-eval)"
fi
echo ""
echo "Notes:"
echo "  - Plugins load automatically in Antigravity on the next turn."
echo "  - To override the worker subagent model, set WORKFLOW_WORKER_MODEL or worker_model in $PLUGINS_DIR/workflow/workflow.json."
echo "  - To customize the Codex reviewer model/effort/binary, export REVIEWER_MODEL / REVIEWER_EFFORT / CODEX_BIN."
if [[ "$RUNTIME_INSTALLED" -eq 1 && "$BROWSER_ENABLED" -eq 1 && "$WITH_BROWSER_RELAY" -eq 0 ]]; then
  echo "  - To set up the Chrome Relay extension for real-Chrome browser automation, run:"
  echo "      ./install.sh --with-browser-relay"
fi
