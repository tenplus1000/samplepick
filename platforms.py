"""What differs between the systems samplepick runs on: Linux, WSL and macOS (on Windows, run it in WSL).

Everything that depends on the system asks here (system(), LINUX), so tests can fake each one
(tests/oscheck.py) and tests/test_platforms.py can check that every such function is tested on all three.

- system(): "darwin" (macOS), "wsl", "linux" or "windows".
- Programs: Linux and WSL read /proc; macOS has no /proc and asks `ps`. A macOS command line comes back as
  one string split on spaces, good enough to see whether an argument or a conversation id is in it.
- find_bin(): a launcher (systemd, launchd, a desktop shortcut) often starts with a short PATH, so when PATH
  does not have the program, the usual install places are tried (Homebrew, ~/.local/bin, npm/bun/volta).
- venv_python(): a virtual environment's interpreter is bin/python, or Scripts\\python.exe on Windows.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

LINUX = os.path.isdir("/proc/self")


def system() -> str:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    if os.environ.get("WSL_DISTRO_NAME"):
        return "wsl"
    try:
        if "microsoft" in Path("/proc/version").read_text().lower():
            return "wsl"
    except OSError:
        pass
    return "linux"


def _ps(*args) -> str:
    try:
        out = subprocess.run(["ps", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


def args(pid) -> list[str] | None:
    """A program's command line (a list of strings); None when it is gone or cannot be read."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if LINUX:
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return None
        return [a.decode(errors="replace") for a in raw.split(b"\0") if a]
    line = _ps("-p", str(pid), "-o", "args=").strip()
    return line.split() if line else None


def all_args():
    """(pid, command line) of every program that can be read."""
    if LINUX:
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                got = args(p.name)
                if got:
                    yield int(p.name), got
        return
    for line in _ps("-axww", "-o", "pid=,args=").splitlines():
        pid, _, rest = line.strip().partition(" ")
        if pid.isdigit() and rest.strip():
            yield int(pid), rest.split()


# Homebrew is /opt/homebrew/bin (Apple silicon) or /usr/local/bin (Intel); Claude Code's own installer uses
# ~/.local/bin; npm, bun and volta global installs live in the home folder.
BIN_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "~/.npm-global/bin", "~/.bun/bin",
            "~/.volta/bin")


def find_bin(name: str) -> str | None:
    """The full path of a program: PATH first, then the usual install places; None when it is nowhere."""
    found = shutil.which(name)
    if found:
        return found
    for d in BIN_DIRS:
        path = Path(d).expanduser() / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def with_bin_dir(env: dict, program: str) -> dict:
    """env with the program's folder at the front of PATH, so what it starts by name (node for an npm-installed
    codex) is found too when it came from find_bin and not from PATH."""
    folder = str(Path(program).parent)
    path = env.get("PATH", "")
    if folder in path.split(os.pathsep):
        return env
    return dict(env, PATH=folder + (os.pathsep + path if path else ""))


def venv_python(folder) -> Path:
    """The interpreter of a virtual environment folder."""
    folder = Path(folder).expanduser()
    if system() == "windows":
        return folder / "Scripts" / "python.exe"
    return folder / "bin" / "python"
