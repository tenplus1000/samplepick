"""Which agent accounts this computer has, and which models each one can use.

Shared by highflowlab and samplepick (each keeps a copy of this file; keep them identical).
An account is a Claude config folder or a Codex home folder the user listed in their own settings.
Only accounts that are actually signed in are returned, so a page can hide the rest.

  accounts(claude_homes, codex_homes) -> [{key, label, vendor, ok, models: [{id, label}], default}]

claude_homes / codex_homes: {key: folder}; an empty folder means the program's own default
(~/.claude, ~/.codex).

Works on Linux, WSL, macOS and Windows: a login is the file in the account folder, or on macOS the
Keychain item Claude Code keeps instead. A Codex login kept in the system keyring is not counted:
a page runs Codex in a private home (codex_run.py), which only a login file can follow there.
Programs are found on PATH or in the usual install places.

  parse_homes("name=folder:name=folder") -> {name: folder}   (";" between entries on Windows)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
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


def system() -> str:
    """"darwin", "wsl", "linux" or "windows". Every system-specific branch asks here (tests pretend)."""
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    try:
        if "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower():
            return "wsl"
    except OSError:
        pass
    return "linux"


# Where installers put claude / codex when a launcher's PATH does not have them.
BIN_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin", "~/.bun/bin",
            "~/.volta/bin", "~/AppData/Roaming/npm", "~/.claude/local")


def venv_program(root: Path, name: str, windows: bool | None = None) -> Path:
    """A program in a project's .venv: bin/<name> on Linux and macOS, Scripts\\<name>.exe on Windows."""
    if os.name == "nt" if windows is None else windows:
        return root / ".venv" / "Scripts" / (name + ".exe")
    return root / ".venv" / "bin" / name


def find_program(name: str) -> str:
    """Full path of a program: PATH first (on Windows that finds name.exe / name.cmd), then BIN_DIRS."""
    found = shutil.which(name)
    if found:
        return found
    for d in BIN_DIRS:
        for candidate in (name, name + ".exe", name + ".cmd"):
            path = Path(d).expanduser() / candidate
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return ""


def keychain_names(home: Path) -> list:
    """The macOS Keychain item(s) Claude Code keeps this folder's login under: "Claude Code-credentials",
    plus "-" and the first 8 hex of the folder path's sha256 when the folder is not ~/.claude."""
    if os.path.realpath(home) == os.path.realpath(Path.home() / ".claude"):
        return ["Claude Code-credentials"]
    names = []
    for form in (str(home), os.path.expanduser(str(home)), os.path.realpath(home)):
        name = "Claude Code-credentials-" + hashlib.sha256(form.encode("utf-8")).hexdigest()[:8]
        if name not in names:
            names.append(name)
    return names


def in_keychain(name: str) -> bool:
    """Whether a Keychain item exists (attributes only, the secret is not read: no permission prompt)."""
    try:
        out = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", name],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def claude_signed_in(home: Path) -> bool:
    if (home / ".credentials.json").is_file():
        return True
    return system() == "darwin" and any(in_keychain(n) for n in keychain_names(home))


def codex_signed_in(home: Path) -> bool:
    return (home / "auth.json").is_file()


def codex_keyring(home: Path) -> bool:
    """Set to keep its login in the system keyring instead of auth.json (pages cannot use it)."""
    try:
        text = (home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return False
    return bool(re.search(r'^\s*cli_auth_credentials_store\s*=\s*"(keyring|auto)"', text, re.M))


def parse_homes(value: str, sep: str = os.pathsep) -> dict:
    """{name: folder} from "name=folder" entries separated like PATH (":", or ";" on Windows, where
    folders have a drive letter)."""
    out = {}
    for part in value.split(sep):
        if "=" in part:
            name, folder = part.split("=", 1)
            if name.strip():
                out[name.strip()] = folder.strip()
    return out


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
    have_claude = bool(find_program("claude"))
    for key, folder in claude_homes.items():
        home = claude_home(folder)
        ok = have_claude and claude_signed_in(home) and (claude_ok(home) if claude_ok else True)
        out.append({"key": key, "label": label(key), "vendor": "claude", "ok": ok,
                    "models": CLAUDE_MODELS, "default": claude_default(home) or "sonnet"})
    for key, folder in codex_homes.items():
        home = codex_home(folder)
        ok = codex_signed_in(home) and (codex_ok(home) if codex_ok else True)
        models = codex_models(home)
        out.append({"key": key, "label": label(key), "vendor": "codex", "ok": ok,
                    "models": models, "default": codex_default(home) or (models[0]["id"] if models else "")})
    return out
