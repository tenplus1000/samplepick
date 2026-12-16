"""Which agent accounts this computer has, and which models each one can use.

Shared by highflowlab and samplepick (each keeps a copy of this file; keep them identical).
An account is a Claude config folder or a Codex home folder the user listed in their own settings.
Only accounts that are actually signed in are returned, so a page can hide the rest.

  accounts(claude_homes, codex_homes) -> [{key, label, vendor, ok, models: [{id, label}], default}]

claude_homes / codex_homes: {key: folder}; an empty folder means the program's own default
(~/.claude, ~/.codex).
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

# Claude Code takes these aliases for --model; the plan decides which of them work.
CLAUDE_MODELS = [
    {"id": "opus", "label": "Opus"},
    {"id": "sonnet", "label": "Sonnet"},
    {"id": "haiku", "label": "Haiku"},
    {"id": "fable", "label": "Fable"},
]


def label(key: str) -> str:
    """'team2' -> 'team 2'."""
    return re.sub(r"(\D)(\d+)$", r"\1 \2", key)


def claude_home(folder: str) -> Path:
    return Path(folder).expanduser() if folder else Path.home() / ".claude"


def codex_home(folder: str) -> Path:
    return Path(folder).expanduser() if folder else Path.home() / ".codex"


def codex_models(home: Path) -> list:
    """The models this Codex account lists, from the cache Codex itself keeps (models_cache.json)."""
    try:
        data = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [m for m in data.get("models", []) if isinstance(m, dict) and m.get("visibility") == "list" and m.get("slug")]
    rows.sort(key=lambda m: m.get("priority", 999))
    return [{"id": m["slug"], "label": m.get("display_name") or m["slug"]} for m in rows]


def codex_default(home: Path) -> str:
    """The model set in this Codex home's config.toml, if any."""
    try:
        text = (home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        m = re.match(r'\s*model\s*=\s*"([^"]+)"', line)
        if m:
            return m.group(1)
        if line.strip().startswith("["):      # only the top-level setting counts
            break
    return ""


def claude_default(home: Path) -> str:
    try:
        return json.loads((home / "settings.json").read_text(encoding="utf-8")).get("model", "") or ""
    except (OSError, ValueError):
        return ""


def accounts(claude_homes: dict, codex_homes: dict, claude_ok=None, codex_ok=None) -> list:
    """Signed-in accounts in the order given, Claude first.

    claude_ok / codex_ok: optional extra checks (home Path -> bool), e.g. that the program can run here.
    """
    out = []
    have_claude = bool(shutil.which("claude") or (Path.home() / ".local/bin/claude").is_file())
    for key, folder in claude_homes.items():
        home = claude_home(folder)
        ok = have_claude and (home / ".credentials.json").is_file() and (claude_ok(home) if claude_ok else True)
        out.append({"key": key, "label": label(key), "vendor": "claude", "ok": ok,
                    "models": CLAUDE_MODELS, "default": claude_default(home) or "sonnet"})
    for key, folder in codex_homes.items():
        home = codex_home(folder)
        ok = (home / "auth.json").is_file() and (codex_ok(home) if codex_ok else True)
        models = codex_models(home)
        out.append({"key": key, "label": label(key), "vendor": "codex", "ok": ok,
                    "models": models, "default": codex_default(home) or (models[0]["id"] if models else "")})
    return out
