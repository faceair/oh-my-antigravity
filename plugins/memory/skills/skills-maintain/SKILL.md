---
name: skills-maintain
description: "Audit and maintain ~/.agents/skills and workspace .agents/skills: measure description cost, merge fragmented clusters, clean dead shells, and keep global skills lean."
---

# Skill Library Governance (`skills-maintain`)

Skill directories are plain folders. Context cost and routing collisions come from **skill count**: only `name + description` are injected into the system prompt, while bodies load on demand. **Reduce cost by merging or removing redundant entries—not by stripping useful detail from bodies.**

## When to Use

- Skill count grows, auto-generated skills fragment, or description index token cost climbs.
- Periodic audit of global `~/.agents/skills` and per-workspace `.agents/skills`.
- Cleaning dead shell directories (missing `SKILL.md`) or retired-project skills.
- Auditing a third-party skill pack for trigger collisions before installing it.

## Core Rules & Boundaries

1. **Managed Marker Is the Only Boundary (No Exception Lists)**:
   - Global skills live in `~/.agents/skills`; project skills live in `<workspace>/.agents/skills` (auto-discovered from `~/.gemini/memory/projects/*/meta.json`—never hardcode local paths).
   - **Only modify or delete skills whose `SKILL.md` frontmatter contains `metadata.managed-by: oh-my-antigravity`.** Leave all unmanaged skills (handwritten, third-party, or upstream tracked) untouched.
   - Merged `SKILL.md` outputs must preserve `metadata:\n  managed-by: oh-my-antigravity`.
2. **Prompt Cost Metric**: Cost ≈ `count × (name + description)`. Bodies do not stay resident in context, so do not judge cleanup value by disk size (`du`).
3. **Merge Directly, No Backup Tarballs**: Delete absorbed member directories after merging; do not leave `archive/` or `references/` shadow copies that drift or dangle.
4. **Verify Dead Projects by Actual Paths**: Never judge a project dead by its top-level folder name alone (a project `foo` may live under `~/Developer/org/foo`). Extract real absolute paths from the skill body and verify every one with `test -e` before deleting.

## Procedure

### 1. Inventory & Cost Measurement (UTF-8 Safe)

Run a single Python pass (`errors="replace"`) across `~/.agents/skills` and all active workspace `.agents/skills` discovered from `~/.gemini/memory/projects/*/meta.json`, separating managed vs unmanaged skills and reporting approximate description tokens (`chars / 3.6`), prefix clusters, and dead shells:

```bash
python3 - <<'EOF'
import json, re
from pathlib import Path
from collections import Counter

MANAGED_RE = re.compile(r"^\s*managed-by:\s*['\"]?oh-my-antigravity['\"]?\s*$", re.MULTILINE)
roots = [("global", Path.home() / ".agents/skills")]
seen = {roots[0][1].resolve()}

proj_mem = Path.home() / ".gemini/memory/projects"
if proj_mem.is_dir():
    for d in sorted(proj_mem.iterdir()):
        mf = d / "meta.json"
        if not mf.is_file():
            continue
        try:
            ws = json.loads(mf.read_text(encoding="utf-8")).get("workspace")
        except Exception:
            continue
        if isinstance(ws, str) and ws:
            sd = Path(ws).expanduser() / ".agents/skills"
            if sd.is_dir() and sd.resolve() not in seen:
                seen.add(sd.resolve())
                roots.append((d.name, sd))

for label, root in roots:
    if not root.is_dir():
        continue
    managed = unmanaged = chars = 0
    shells = []
    prefixes = Counter()
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        sm = d / "SKILL.md"
        if not sm.is_file():
            shells.append(d.name)
            continue
        txt = sm.read_text(encoding="utf-8", errors="replace")
        stripped = txt.lstrip()
        end = stripped.find("\n---\n", 4) if stripped.startswith("---\n") else -1
        fm = stripped[4:end] if end != -1 else ""
        is_managed = bool(MANAGED_RE.search(fm))
        m = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
        desc = m.group(1).strip() if m else ""
        chars += len(d.name) + len(desc) + 20
        if is_managed:
            managed += 1
            prefixes[d.name.split("-")[0]] += 1
        else:
            unmanaged += 1
    print(f"[{label}] managed={managed}, unmanaged={unmanaged}, total_chars={chars} (~{round(chars/3.6)} tokens), shells={shells}")
    if managed >= 6:
        print("  managed top prefixes:", prefixes.most_common(8))
EOF
```

### 2. Merge Same-Topic Clusters Directly

1. Read every candidate member's `SKILL.md` in full so no rules, steps, or pitfalls are dropped.
2. **Avoid self-reference**: If the target cluster name matches one of the merged members, write the new skill to a temp directory or overwrite in place cleanly before removing the other members.
3. Rewrite into a single cohesive `<cluster>/SKILL.md`:
   - Frontmatter keeps `name` (must equal directory name), `description` (≤ 120 chars, concrete triggers distinct from sibling skills), and `metadata:\n  managed-by: oh-my-antigravity`.
   - Organize the body into When to Use / Core Rules / Steps / Pitfalls / Verification without repeating commands.
4. **Coverage check**: Verify `len(new_body) / sum(old_bodies) >= 0.5`; if lower, restore missing steps/edge cases before deleting old folders.
5. Move any helper `scripts/` from merged members into `<cluster>/scripts/` and update relative paths in the body.
6. Delete the absorbed member directories.

### 3. Clean Dead Shells & Retired Project Skills

- Delete empty shell directories missing `SKILL.md`.
- For suspected retired-project skills: extract absolute paths from the body, verify with `test -e`, and `grep -rl` across skills to confirm no cross-references remain.
- **Unattended scheduled runs (managed skills only)**:
  - **Global `~/.agents/skills`**: Clean dead shells; merge clearly duplicate/fragmented managed clusters; relocate project-specific managed skills into `<repo>/.agents/skills/` if the repo exists, or delete if all referenced local paths are gone and unreferenced.
  - **Project `<workspace>/.agents/skills`**: Clean dead shells; when a workspace has many managed skills (`>= 8`) with clear duplicate/fragmented clusters, merge them (keeping coverage `>= 0.5` and preserving `scripts/`); prune obsolete one-off debugging notes.
  - **Prose hygiene (`no-prose`)**: Flag or trim skill statements that merely restate code/types or duplicate an existing lint/test; prefer sinking mechanically enforceable rules into code/lint and deleting the superseded prose.

### 4. Third-Party Skill Pack Audit (Manual)

1. Shallow-clone quietly: `git clone --depth 1 -q <url> /tmp/repo && find /tmp/repo -name SKILL.md`.
2. Compare each incoming `description` against existing local triggers to spot routing collisions.
3. Classify each entry as **Direct Conflict** (pick one) / **Overlapping Deliverable, Different Method** / **Net New** / **Complementary**, and recommend the minimal install set plus any `description` tweaks.

### 5. Verification

Validate every touched top-level directory under `~/.agents/skills` and each workspace `.agents/skills`: `name == directory name`, non-empty `description`, and no nested `SKILL.md`.
