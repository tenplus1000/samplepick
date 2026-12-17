"""Make an existing CLI conversation a member of a room, and change its account, model or presence.

`room adopt` (run as the user) registers the conversation as a background member: which login, folder and
model the rooms server resumes it with; it joins the room and is marked online. Running it again changes
the account or model. The one piece of the rooms server's internal state still read here is the pid file
of a running Claude turn (running()).

Settings: rooms_dir (SAMPLEPICK_ROOMS_DIR), default ~/agent-rooms.
"""
import os
import shutil
import signal
import subprocess
from pathlib import Path

import accounts
import config
import platforms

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
    folder_of = accounts.claude_home if vendor == "claude" else accounts.codex_home
    listed = accounts.parse_homes(rooms_env().get("ROOMS_CLAUDE_HOMES" if vendor == "claude" else "ROOMS_CODEX_HOMES", ""))
    return next((name for name, folder in listed.items() if os.path.realpath(folder_of(folder)) == want), fallback)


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
    return sid in " ".join(platforms.args(pid) or [])


RUNNERS = ("node", "nodejs", "bun", "deno")   # what an npm install of claude / codex runs under


def _program(args: list) -> str:
    """"claude" or "codex" when the command line is one of them: run directly, or as the script of a
    JavaScript runner (an npm install); else ""."""
    def named(a):
        base = os.path.basename(a)
        stem = base.rsplit(".", 1)[0] if base.endswith((".js", ".mjs", ".cjs", ".exe", ".cmd")) else base
        if stem in ("claude", "codex"):
            return stem
        return "claude" if base == "cli.js" and "claude-code" in a else ""
    if not args:
        return ""
    if named(args[0]):
        return named(args[0])
    runner = os.path.basename(args[0]).removesuffix(".exe")
    return named(args[1]) if runner in RUNNERS and len(args) > 1 else ""


def holds_window(args: list, sid: str) -> bool:
    """A claude or codex window resuming exactly this conversation: `claude --resume <sid>` (or -r, or
    --resume=<sid>), `codex resume <sid>`. Background turns (`claude -p`, `codex exec`, the codex app-server)
    and every other program (a shell, an editor, a script that only mentions the id) are not."""
    program = _program(args)
    if not program or "-p" in args or "--print" in args or "exec" in args or "app-server" in args:
        return False
    flags = ("--resume", "-r") if program == "claude" else ("resume",)
    if program == "claude" and f"--resume={sid}" in args:
        return True
    return any(a in flags and i + 1 < len(args) and args[i + 1] == sid for i, a in enumerate(args))


def close_windows(sid: str) -> int:
    """Stop interactive programs that hold this conversation (a window someone opened with resume);
    background turns of the rooms server (`claude -p`, the codex app-server) are left alone."""
    n = 0
    for pid, args in platforms.all_args():
        if pid == os.getpid() or not holds_window(args, sid):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            n += 1
        except OSError:
            pass
    return n


def adopt(vendor: str, sid: str, room: str, account: str, name: str = "", cwd: str = "", model: str = ""):
    """Make the conversation a background member of the room and mark it online (`room adopt`, as the user).
    Run again on a member to change its account or model; the rooms server copies a Claude conversation to
    the new login and refuses while it is answering."""
    _room("adopt", sid, "--room", room, "--account", account,
          *(["--name", name] if name else []), *(["--model", model] if model else []),
          *(["--cwd", cwd, "--permission-mode", "auto"] if vendor == "claude" and cwd else []))


def set_account(vendor: str, sid: str, old_home: Path, new_home: Path):
    """Move the conversation to another login of the same vendor (close windows holding it, copy a Claude
    conversation file); a member in a room is then adopted again with the new account."""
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


def set_online(name: str, sid: str, on: bool, room: str = ""):
    """Off as the member itself; on as the user, which for Codex is what makes it a background member."""
    if on and room:
        _room("on", name, "--room", room)
    else:
        _room("on" if on else "off", name, sid=sid)


def set_model(name: str, room: str, model: str):
    """Change the model a background member of the room answers with from its next turn ('' = the account's
    default). The rooms server refuses for a conversation someone opened in a window."""
    _room("model", name, model or "default", "--room", room)


def move_out(name: str, sid: str):
    _room("move", name, "none", sid=sid)
