"""The system-specific parts on macOS, WSL and Linux, each faked with oscheck.simulate."""
import os
import subprocess
from pathlib import Path

import pytest

import analyze
import platforms
import room_link
import samplepick as sp
import server
from oscheck import covers, simulate

needs_proc = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads this machine's /proc")


# ---- which system ----

@covers("platforms.system", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("plat,version,distro,want", [
    ("darwin", None, "", "darwin"),
    ("linux", "Linux version 6.6 (microsoft-standard-WSL2)", "", "wsl"),
    ("linux", "Linux version 6.8 (generic)", "Ubuntu", "wsl"),     # the variable WSL sets is enough
    ("linux", "Linux version 6.8 (generic)", "", "linux"),
    ("win32", None, "", "windows")])
def test_system(monkeypatch, plat, version, distro, want):
    monkeypatch.setattr(platforms.sys, "platform", plat)
    monkeypatch.setenv("WSL_DISTRO_NAME", distro) if distro else monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: version if str(self) == "/proc/version" and version
                        else real(self, *a, **k))
    assert platforms.system() == want


@covers("samplepick.is_wsl", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_is_wsl(os_name):
    with simulate(os_name):
        assert sp.is_wsl() is (os_name == "wsl")


# ---- programs: /proc on Linux and WSL, ps on macOS ----

def fake_ps(monkeypatch, table: dict):
    """ps as macOS answers it: `ps -p PID -o args=` and `ps -axww -o pid=,args=`."""
    calls = []

    def run(argv, **k):
        calls.append(argv)
        assert argv[0] == "ps"
        if argv[1] == "-p":
            line = table.get(int(argv[2]), "")
            return subprocess.CompletedProcess(argv, 0 if line else 1, line + "\n" if line else "", "")
        out = "".join(f"{pid:>6} {line}\n" for pid, line in table.items())
        return subprocess.CompletedProcess(argv, 0, out, "")
    monkeypatch.setattr(platforms.subprocess, "run", run)
    return calls


@covers("platforms.args", "platforms._ps", os="darwin")
def test_args_on_macos_ask_ps(monkeypatch):
    calls = fake_ps(monkeypatch, {42: "claude --resume abc-1"})
    with simulate("darwin"):
        assert platforms.args(42) == ["claude", "--resume", "abc-1"]
        assert platforms.args(43) is None
    assert calls[0] == ["ps", "-p", "42", "-o", "args="]


@covers("platforms.args", os=("wsl", "linux"))
@needs_proc
@pytest.mark.parametrize("os_name", ["wsl", "linux"])
def test_args_on_linux_read_proc(os_name, monkeypatch):
    monkeypatch.setattr(platforms, "_ps", lambda *a: pytest.fail("ps is not used where there is /proc"))
    with simulate(os_name):
        assert any("pytest" in a or "python" in a for a in platforms.args(os.getpid()))
        assert platforms.args(2 ** 30) is None
        assert platforms.args("x") is None


@covers("platforms.all_args", os="darwin")
def test_all_args_on_macos(monkeypatch):
    fake_ps(monkeypatch, {7: "claude --resume abc-1", 8: "/bin/zsh"})
    with simulate("darwin"):
        assert dict(platforms.all_args()) == {7: ["claude", "--resume", "abc-1"], 8: ["/bin/zsh"]}


@covers("platforms.all_args", os=("wsl", "linux"))
@needs_proc
@pytest.mark.parametrize("os_name", ["wsl", "linux"])
def test_all_args_on_linux(os_name, monkeypatch):
    monkeypatch.setattr(platforms, "_ps", lambda *a: pytest.fail("ps is not used where there is /proc"))
    with simulate(os_name):
        assert os.getpid() in dict(platforms.all_args())


@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_room_member_running_and_windows_closed_on_each_system(os_name, tmp_path, monkeypatch):
    monkeypatch.setattr(room_link, "STATE", tmp_path)
    (tmp_path / "claude-members" / "running").mkdir(parents=True)
    (tmp_path / "claude-members" / "running" / "abc-1.pid").write_text("42")
    table = {42: ["claude", "-p", "--resume", "abc-1"], 43: ["claude", "--resume", "abc-1"], 44: ["vim"]}
    monkeypatch.setattr(platforms, "args", lambda pid: table.get(int(pid)))
    monkeypatch.setattr(platforms, "all_args", lambda: iter(table.items()))
    monkeypatch.setattr(room_link.os, "getpid", lambda: 99999)   # not one of the made-up pids
    killed = []
    monkeypatch.setattr(room_link.os, "kill", lambda pid, sig: killed.append(pid))
    with simulate(os_name):
        assert room_link.running("claude", "abc-1") is True
        assert room_link.close_windows("abc-1") == 1
    assert killed == [43]   # the room's own `claude -p` turn is left alone


@covers("room_link._program", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_close_windows_stops_only_claude_and_codex_resuming_that_id(os_name, monkeypatch):
    sid = "qa123"
    table = {
        1: ["claude", "--resume", sid],                                       # closed
        2: ["/usr/local/bin/codex", "resume", sid],                           # closed
        3: ["node", "/x/lib/node_modules/@openai/codex/bin/codex.js", "resume", sid],   # closed (npm codex)
        4: ["node", "/x/@anthropic-ai/claude-code/cli.js", "-r", sid],        # closed (npm claude)
        5: ["claude", f"--resume={sid}"],                                     # closed
        6: ["python3", "resume_queue.py", sid],                               # a script that mentions it
        7: ["vim", "resume-notes", sid],                                      # an editor
        8: ["/bin/zsh", "-c", "codex", "resume", sid],                        # a shell (macOS ps splits it)
        9: ["/bin/zsh", "-c", f"codex resume {sid}"],                         # a shell (/proc keeps it whole)
        10: ["claude", "--resume", "other", sid],                             # resumes another conversation
        11: ["codex", "exec", "resume", sid],                                 # the room's background turn
        12: ["codex", "app-server"],
        13: ["vim", "codex", "resume", sid],                                  # another program given the name
        14: ["python3", "codex", "resume", sid],
        15: ["echo", "claude", "--resume", sid],
        16: ["/usr/bin/node", "/x/bin/codex", "resume", sid],                 # closed (node runs codex)
    }
    monkeypatch.setattr(platforms, "all_args", lambda: iter(table.items()))
    monkeypatch.setattr(room_link.os, "getpid", lambda: 99999)
    killed = []
    monkeypatch.setattr(room_link.os, "kill", lambda pid, sig: killed.append(pid))
    with simulate(os_name):
        assert room_link.close_windows(sid) == 6
    assert killed == [1, 2, 3, 4, 5, 16]


# ---- install places, virtual environments ----

def test_find_bin_tries_the_install_places(tmp_path, monkeypatch):
    brew = tmp_path / "brew"
    brew.mkdir()
    (brew / "claude").write_text("#!/bin/sh\n")
    (brew / "claude").chmod(0o755)
    (brew / "ffmpeg").write_text("not executable")
    monkeypatch.setattr(platforms.shutil, "which", lambda n: None)
    monkeypatch.setattr(platforms, "BIN_DIRS", (str(tmp_path / "none"), str(brew)))
    assert platforms.find_bin("claude") == str(brew / "claude")
    assert platforms.find_bin("ffmpeg") is None
    monkeypatch.setattr(platforms.shutil, "which", lambda n: "/on/path/" + n)
    assert platforms.find_bin("claude") == "/on/path/claude"


@covers("platforms.with_bin_dir", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_with_bin_dir(os_name):
    with simulate(os_name):
        env = platforms.with_bin_dir({"PATH": "/usr/bin"}, "/opt/homebrew/bin/codex")
        assert env["PATH"].split(os.pathsep) == ["/opt/homebrew/bin", "/usr/bin"]
        assert platforms.with_bin_dir(env, "/opt/homebrew/bin/claude") == env
        assert platforms.with_bin_dir({}, "/x/codex") == {"PATH": "/x"}


@covers("platforms.has_proc", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_has_proc(os_name, monkeypatch):
    real = os.path.isdir
    monkeypatch.setattr(platforms.os.path, "isdir",
                        lambda p: os_name != "darwin" if p == "/proc/self" else real(p))
    assert platforms.has_proc() is (os_name != "darwin")


@covers("config.libraries", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_libraries_split_like_path(os_name, tmp_path, monkeypatch):
    import config
    a, b = tmp_path / "a", tmp_path / "b"
    with simulate(os_name):
        monkeypatch.setenv("SAMPLEPICK_LIBRARY", f"{a}{os.pathsep}{b}{os.pathsep}")
        assert config.libraries() == [a, b]
        assert config.libraries([f"{b}{os.pathsep}{a}"]) == [b, a]
    monkeypatch.setattr(config.os, "pathsep", ";")              # Windows: a drive letter has a colon
    assert len(config.libraries(["C:\\x;D:\\y"])) == 2


def test_claude_found_outside_path(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AGENT_CWD", tmp_path / "agent")
    monkeypatch.setattr(platforms, "find_bin", lambda n: "/opt/homebrew/bin/claude" if n == "claude" else None)
    seen = {}
    monkeypatch.setattr(server.subprocess, "run", lambda argv, **k: seen.update(argv=argv, **k) or
                        subprocess.CompletedProcess(argv, 0, '{"result": "ok"}', ""))
    assert server.run_claude("prompt") == "ok"
    assert seen["argv"][0] == "/opt/homebrew/bin/claude"
    assert seen["env"]["PATH"].split(os.pathsep)[0] == "/opt/homebrew/bin"


def test_ffmpeg_found_outside_path(tmp_path, monkeypatch):
    monkeypatch.setattr(platforms, "find_bin", lambda n: "/opt/homebrew/bin/ffmpeg" if n == "ffmpeg" else None)
    seen = []
    monkeypatch.setattr(analyze.subprocess, "run", lambda argv, **k: seen.append(argv) or
                        subprocess.CompletedProcess(argv, 1, "", ""))
    analyze._clip(tmp_path / "a.wav", tmp_path / "b.wav", 3)
    assert seen[0][0] == "/opt/homebrew/bin/ffmpeg"


@covers("samplepick.reveal_command", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name,want", [
    ("darwin", ["open", "-R", "{f}"]),
    ("wsl", ["explorer.exe", "/select,C:\\x\\a.wav"]),
    ("linux", ["xdg-open", "{d}"])])
def test_reveal_on_each_system(os_name, want, tmp_path, monkeypatch):
    f = tmp_path / "a.wav"
    monkeypatch.setattr(sp, "to_win", lambda p: "C:\\x\\" + Path(p).name)
    monkeypatch.setattr(sp.shutil, "which", lambda n: "/mnt/c/Windows/explorer.exe" if os_name == "wsl" else None)
    with simulate(os_name):
        got = sp.reveal_command(f, True)
    assert got == [w.format(f=f, d=tmp_path) for w in want]


@covers("samplepick.explorer_exe", os="wsl")
def test_explorer_found_on_the_windows_drive_with_a_short_path(tmp_path, monkeypatch):
    """A systemd service's PATH has no Windows folders: Explorer is still found on the Windows drive."""
    exe = tmp_path / "mnt" / "c" / "Windows" / "explorer.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr(sp, "WSL_DRIVES", str(tmp_path / "mnt"))
    monkeypatch.setattr(sp.shutil, "which", lambda n: None)
    monkeypatch.setattr(sp, "to_win", lambda p: "C:\\x\\" + Path(p).name)
    with simulate("wsl"):
        assert sp.explorer_exe() == str(exe)
        assert sp.reveal_command(tmp_path / "a.wav", True) == [str(exe), "/select,C:\\x\\a.wav"]
    exe.unlink()
    with simulate("wsl"):
        assert sp.explorer_exe() is None                          # interop off and no drive: Linux's way
        assert sp.reveal_command(tmp_path / "a.wav", True)[0] == "xdg-open"


@covers("samplepick.to_win", os="wsl")
def test_to_win_asks_wslpath(monkeypatch):
    monkeypatch.setattr(sp.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, "C:\\Users\\me\\a.wav\n" if argv[:2] == ["wslpath", "-w"] else "", ""))
    with simulate("wsl"):
        assert sp.to_win("/mnt/c/Users/me/a.wav") == "C:\\Users\\me\\a.wav"
    monkeypatch.setattr(sp.subprocess, "run", lambda argv, **k: (_ for _ in ()).throw(OSError()))
    assert sp.to_win("/x/a.wav") == "/x/a.wav"   # no wslpath: the path as it is
