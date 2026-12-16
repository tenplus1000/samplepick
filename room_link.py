"""Make an existing CLI conversation a member of a room, and change its account, model or presence.

This follows how the agent-rooms server wakes background members today (its rooms/dispatch.py): a
member file under ~/.local/state/agent-rooms/{claude,codex}-members/<id>.json says which login, folder
and model to resume the conversation with, and `room join` puts the conversation in the room. The member
file is the rooms server's own internal format, so everything that touches it lives in this module; when
the rooms server gets a proper command for it, only this file changes.

Settings: rooms_dir (SAMPLEPICK_ROOMS_DIR), default ~/agent-rooms.
"""
import json
import os
import shutil
import signal
import subprocess
from pathlib import Path

import config

STATE = Path.home() / ".local/state/agent-rooms"


class RoomError(Exception):
    pass


def rooms_dir() -> Path:
    return Path(os.environ.get("SAMPLEPICK_ROOMS_DIR") or config.settings().get("rooms_dir") or Path.home() / "agent-rooms").expanduser()


def rooms_env() -> dict:
    """The rooms install's local.env (ROOMS_USER_ID, ROOMS_CLAUDE_HOMES ...); {} when there is none."""
    out = {}
    try:
        for line in (rooms_dir() / "local.env").read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                out[k.strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    return out


def account_name(vendor: str, home: Path, fallback: str) -> str:
    """The name the rooms server uses for this login folder (ROOMS_CLAUDE_HOMES / ROOMS_CODEX_HOMES)."""
    want = os.path.realpath(home)
    for entry in rooms_env().get("ROOMS_CLAUDE_HOMES" if vendor == "claude" else "ROOMS_CODEX_HOMES", "").split(":"):
        name, _, path = entry.strip().rpartition("=")
        if path and os.path.realpath(os.path.expanduser(path)) == want:
            return name or os.path.basename(path)
    return fallback


def _member_file(vendor: str, sid: str) -> Path:
    return STATE / f"{vendor}-members" / f"{sid}.json"


def _read(vendor: str, sid: str) -> dict:
    try:
        return json.loads(_member_file(vendor, sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(vendor: str, sid: str, data: dict):
    f = _member_file(vendor, sid)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _room(*args: str, sid: str = ""):
    """Run the room command, as the member itself (sid) or, without sid, as the user (--user)."""
    cmd = rooms_dir() / "bin" / "room"
    if not cmd.exists():
        raise RoomError(f"the room command was not found: {cmd} (set rooms_dir)")
    r = subprocess.run([str(cmd), *args, *(["--session", sid] if sid else ["--user"])],
                       capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RoomError((r.stderr or r.stdout).strip()[-300:] or f"room {args[0]} failed")
    return r.stdout


def running(vendor: str, sid: str) -> bool:
    """Is the rooms server running a turn of this member right now (Claude: its pid file)?"""
    if vendor != "claude":
        return False
    try:
        pid = int((STATE / "claude-members" / "running" / f"{sid}.pid").read_text().strip() or 0)
    except (OSError, ValueError):
        return False
    try:
        return sid in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        return False


def close_windows(sid: str) -> int:
    """Stop interactive programs that hold this conversation (a window someone opened with resume);
    background turns of the rooms server (`claude -p`, the codex app-server) are left alone."""
    n = 0
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == os.getpid():
            continue
        try:
            args = p.joinpath("cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if sid not in args or "resume" not in " ".join(args):
            continue
        if "-p" in args or "--print" in args or "app-server" in args or "exec" in args:
            continue
        try:
            os.kill(int(p.name), signal.SIGTERM)
            n += 1
        except OSError:
            pass
    return n


def adopt(vendor: str, sid: str, name: str, room: str, account: str, home: Path, cwd: str, model: str = ""):
    """Register the conversation as a background member and put it in the room."""
    if vendor == "claude":
        data = {"account": account, "home": str(home), "cwd": cwd, "model": model or None, "effort": None,
                "mode": "auto", "started": True}
    else:
        data = {"account": account, "home": str(home), "model": model or None, "effort": None}
    _write(vendor, sid, data)
    _room("join", room, "--kind", vendor, "--name", name, sid=sid)
    # online right away, also when it comes back still marked off from last time. A Codex member without a
    # window is woken only once someone else marks it online (then the rooms server records it as a
    # background member; the member marking itself does not count); Claude marks itself
    set_online(name, sid, True, room if vendor == "codex" else "")


def set_account(vendor: str, sid: str, account: str, old_home: Path, new_home: Path):
    """Move the conversation to another login of the same vendor; the next turn resumes there."""
    if running(vendor, sid):
        raise RoomError("it is answering in the room right now; switch the account after that turn ends")
    close_windows(sid)
    if vendor == "claude" and os.path.realpath(old_home) != os.path.realpath(new_home):
        # Claude keeps a conversation under its login folder: <home>/projects/<folder of cwd>/<id>.jsonl
        found = list(Path(old_home).glob(f"projects/*/{sid}.jsonl"))
        if not found and not list(Path(new_home).glob(f"projects/*/{sid}.jsonl")):
            raise RoomError(f"the conversation file was not found under {old_home}")
        for f in found:
            dest = Path(new_home) / "projects" / f.parent.name
            dest.mkdir(parents=True, exist_ok=True)
            if (dest / f.name).exists() and os.path.samefile(f, dest / f.name):
                continue   # the two logins share their projects folder (a link): nothing to copy
            shutil.copy2(f, dest / f.name)
            extra = f.parent / sid  # tool outputs kept beside it
            if extra.is_dir():
                shutil.copytree(extra, dest / sid, dirs_exist_ok=True)
    data = _read(vendor, sid)
    if data:
        data.update(account=account, home=str(new_home))
        _write(vendor, sid, data)


def set_model(vendor: str, sid: str, model: str):
    data = _read(vendor, sid)
    if data:
        data["model"] = model or None
        _write(vendor, sid, data)


def set_online(name: str, sid: str, on: bool, room: str = ""):
    """Off as the member itself; on as the user, which for Codex is what makes it a background member."""
    if on and room:
        _room("on", name, "--room", room)
    else:
        _room("on" if on else "off", name, sid=sid)


def move_out(name: str, sid: str):
    _room("move", name, "none", sid=sid)
