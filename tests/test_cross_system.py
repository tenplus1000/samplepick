"""The shared accounts.py / codex_run.py (same files as highflowlab's), run here by pretending to be each system.

The page chat's codex goes through codex_run: in a bwrap jail where bubblewrap is installed, elsewhere in a
private CODEX_HOME and an empty folder under Codex's own read-only sandbox. A stand-in codex records what it saw.
"""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

import accounts
import codex_run
import server
from oscheck import covers, simulate


def _fake_proc_version(monkeypatch, text):
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: text if str(self) == "/proc/version"
                        else real(self, *a, **k))


# ---- accounts.py ----

@covers("accounts.system", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("plat,version,want", [
    ("darwin", "", "darwin"),
    ("linux", "Linux version 6.6 (microsoft-standard-WSL2)", "wsl"),
    ("linux", "Linux version 6.8 (generic)", "linux")])
def test_accounts_system(monkeypatch, plat, version, want):
    monkeypatch.setattr(accounts.sys, "platform", plat)
    _fake_proc_version(monkeypatch, version)
    assert accounts.system() == want


@covers("accounts.claude_signed_in", os=("darwin", "wsl", "linux"))
@covers("accounts.in_keychain", os="darwin")
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_claude_login_in_the_keychain_only_on_macos(tmp_path, monkeypatch, os_name):
    home = tmp_path / "team"
    home.mkdir()
    monkeypatch.setattr(accounts, "system", lambda: os_name)
    asked = []

    class Found:
        returncode = 0
    monkeypatch.setattr(accounts.subprocess, "run", lambda argv, **k: asked.append(argv) or Found)
    # no .credentials.json: only macOS's Keychain item can sign this folder in
    assert accounts.claude_signed_in(home) is (os_name == "darwin")
    if os_name == "darwin":
        assert asked[0][:3] == ["/usr/bin/security", "find-generic-password", "-s"]
        assert asked[0][3].startswith("Claude Code-credentials-")   # a folder other than ~/.claude has its own item
        assert "-w" not in asked[0]                                  # the secret itself is not read
    else:
        assert asked == []
    (home / ".credentials.json").write_text("{}")
    assert accounts.claude_signed_in(home)                           # the file counts everywhere


def test_codex_login_in_the_keyring_is_not_usable_by_the_page(tmp_path, monkeypatch):
    """codex_run's private home can only take a login file; the page says how to switch."""
    x1 = tmp_path / "x1"
    x1.mkdir()
    (x1 / "config.toml").write_text('cli_auth_credentials_store = "keyring"\n')
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", f"work1={x1}")
    assert accounts.codex_keyring(x1) and not accounts.codex_signed_in(x1)
    assert any("work1" in w and "file" in w for w in server.account_warnings())
    (x1 / "auth.json").write_text("{}")                  # logged in again with file storage
    assert accounts.codex_signed_in(x1) and server.account_warnings() == []


@covers("accounts.find_program", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_program_found_on_path_or_in_install_places(tmp_path, monkeypatch, os_name):
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("claude", "codex.cmd"):                 # codex.cmd: an npm install seen from Windows
        (folder / name).write_text("#!/bin/sh\n")
        (folder / name).chmod(0o755)
    monkeypatch.setattr(accounts, "BIN_DIRS", (str(folder),))
    with simulate(os_name):
        monkeypatch.setenv("PATH", str(folder))
        assert accounts.find_program("claude") == str(folder / "claude")
        monkeypatch.setenv("PATH", "")
        assert accounts.find_program("claude") == str(folder / "claude")
        assert accounts.find_program("codex") == str(folder / "codex.cmd")
        assert accounts.find_program("nothing") == ""


@covers("accounts.venv_program", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_venv_program(os_name, tmp_path, monkeypatch):
    with simulate(os_name):
        assert accounts.venv_program(tmp_path, "yt-dlp") == tmp_path / ".venv" / "bin" / "yt-dlp"
    assert accounts.venv_program(tmp_path, "yt-dlp", windows=True) == tmp_path / ".venv" / "Scripts" / "yt-dlp.exe"
    monkeypatch.setattr(accounts.os, "name", "nt")
    assert accounts.venv_program(tmp_path, "x") == tmp_path / ".venv" / "Scripts" / "x.exe"


@covers("accounts.parse_homes", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_parse_homes_splits_like_path(os_name):
    with simulate(os_name):
        assert accounts.parse_homes("a=:b=/x/.b: c = /y ") == {"a": "", "b": "/x/.b", "c": "/y"}
    assert accounts.parse_homes("a=C:\\x;b=", sep=";") == {"a": "C:\\x", "b": ""}    # Windows: drive letters


@covers("codex_run._link_or_copy", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_link_or_copy(os_name, tmp_path, monkeypatch):
    src = tmp_path / "sessions"
    (src / "d").mkdir(parents=True)
    (src / "d" / "t.jsonl").write_text("x")
    with simulate(os_name):
        codex_run._link_or_copy(src, tmp_path / "linked")
        assert (tmp_path / "linked").is_symlink() and (tmp_path / "linked" / "d" / "t.jsonl").read_text() == "x"

        def refuse(*a, **k):
            raise OSError("no right to make links")         # Windows without developer mode
        monkeypatch.setattr(codex_run.os, "symlink", refuse)
        codex_run._link_or_copy(src, tmp_path / "copied")
        codex_run._link_or_copy(src / "d" / "t.jsonl", tmp_path / "one.jsonl")
    assert not (tmp_path / "copied").is_symlink() and (tmp_path / "copied" / "d" / "t.jsonl").read_text() == "x"
    assert (tmp_path / "one.jsonl").read_text() == "x"


def test_program_found_outside_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    folder = tmp_path / "bin"
    folder.mkdir()
    prog = folder / "claude"
    prog.write_text("#!/bin/sh\n")
    prog.chmod(prog.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(accounts, "BIN_DIRS", (str(folder),))
    assert accounts.find_program("claude") == str(prog)


# ---- codex_run.py ----

def _fake_codex(tmp_path) -> Path:
    """A stand-in codex: records where it ran, rewrites the login, writes a session file when kept."""
    prog = tmp_path / "fakecodex"
    prog.write_text(f"""#!{sys.executable}
import json, os, sys, pathlib
home = pathlib.Path(os.environ["CODEX_HOME"])
json.dump({{"cwd": os.getcwd(), "home": str(home), "files": sorted(p.name for p in home.iterdir()),
           "args": sys.argv[1:], "stdin": sys.stdin.read()}}, open({str(tmp_path / 'seen.json')!r}, "w"))
(home / "auth.json").write_text("refreshed")          # codex refreshing the login
if "--ephemeral" not in sys.argv:
    d = home / "sessions" / "2026" / "12" / "17"
    d.mkdir(parents=True, exist_ok=True)
    (d / "rollout-x-thread-1.jsonl").write_text("{{}}")
print(json.dumps({{"type": "thread.started", "thread_id": "thread-1"}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": '{{"reply":"hi"}}'}}}}))
""")
    prog.chmod(prog.stat().st_mode | stat.S_IEXEC)
    return prog


def _account(tmp_path) -> Path:
    account = tmp_path / "account"
    account.mkdir()
    (account / "auth.json").write_text("old")
    (account / "AGENTS.md").write_text("the user's own instructions")
    (account / "config.toml").write_text("[hooks]\n")
    return account


@covers("codex_run.use_bwrap", os=("darwin", "wsl", "linux"))
@pytest.mark.parametrize("os_name,installed", [("darwin", False), ("wsl", True), ("linux", True), ("linux", False)])
def test_bwrap_used_when_installed(monkeypatch, os_name, installed):
    monkeypatch.setattr(codex_run.shutil, "which", lambda n: "/usr/bin/bwrap" if n == "bwrap" and installed else None)
    assert codex_run.use_bwrap() is installed


@covers("codex_run.run", os=("darwin", "linux"))
@pytest.mark.parametrize("os_name", ["darwin", "linux"])   # macOS has no bubblewrap; Linux without it installed
def test_without_bwrap_the_turn_runs_in_a_private_home(tmp_path, monkeypatch, os_name):
    monkeypatch.setattr(codex_run, "use_bwrap", lambda: False)
    account = _account(tmp_path)
    out = codex_run.run(str(_fake_codex(tmp_path)), account, "hi", 30, persist=True, schema={"type": "object"})
    assert out.returncode == 0
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert seen["home"] != str(account) and seen["cwd"] != os.getcwd()
    assert "AGENTS.md" not in seen["files"] and "config.toml" not in seen["files"]
    assert "--ignore-user-config" in seen["args"] and "--output-schema" in seen["args"]
    assert (account / "auth.json").read_text() == "refreshed"            # the refreshed login went back
    assert list((account / "sessions").rglob("*thread-1.jsonl"))       # the thread is in the account


@covers("codex_run.run", os="wsl")
@covers("codex_run.bwrap_command", os=("wsl", "linux"))
@pytest.mark.parametrize("os_name", ["wsl", "linux"])
def test_with_bwrap_the_turn_runs_in_the_jail(tmp_path, monkeypatch, os_name):
    monkeypatch.setattr(codex_run, "use_bwrap", lambda: True)
    account = _account(tmp_path)
    seen = {}
    monkeypatch.setattr(codex_run.subprocess, "run", lambda argv, **k: seen.update(argv=argv, **k))
    codex_run.run("/usr/bin/true", account, "hi", 30)
    cmd = seen["argv"]
    assert cmd[0] == "bwrap" and "--unshare-all" in cmd and "--clearenv" in cmd and seen["input"] == "hi"
    binds = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--bind"]
    assert binds == [str(account / "auth.json")]                         # only the login, no AGENTS.md / config
    assert cmd[cmd.index("CODEX_HOME") + 1] == "/cx"


# ---- the page chat goes through codex_run ----

def test_page_chat_without_bwrap(tmp_path, monkeypatch):
    """No bubblewrap (macOS, or Linux without it): the page chat still answers, from a private home."""
    monkeypatch.setattr(codex_run, "use_bwrap", lambda: False)
    account = _account(tmp_path)
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", f"work={account}")
    monkeypatch.setattr(server, "_codex_command", lambda: str(_fake_codex(tmp_path)))
    assert server.run_codex("the prompt", "work", "gpt-x") == '{"reply":"hi"}'
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert "the prompt" in seen["stdin"] and "[SYSTEM]" in seen["stdin"]
    assert "AGENTS.md" not in seen["files"] and seen["home"] != str(account)
    assert seen["args"][seen["args"].index("--model") + 1] == "gpt-x"
    assert "--ephemeral" in seen["args"] and not (account / "sessions").exists()   # the page chat keeps no thread
    assert (account / "auth.json").read_text() == "refreshed"


def test_codex_account_usable_without_bwrap(tmp_path, monkeypatch):
    """An account is offered when codex is there and signed in; bubblewrap is no longer required."""
    x1 = tmp_path / "x1"
    x1.mkdir()
    (x1 / "auth.json").write_text("{}")
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", f"work1={x1}")
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    monkeypatch.setattr(server.platforms, "find_bin", lambda n: "")
    assert [a["key"] for a in server.account_list() if a["ok"] and a["vendor"] == "codex"] == []                # no codex program
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/codex" if n == "codex" else None)
    assert [a["key"] for a in server.account_list() if a["ok"] and a["vendor"] == "codex"] == ["work1"]         # no bwrap needed
