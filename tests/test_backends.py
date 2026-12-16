import json

import pytest

import samplepick as sp
import server


def fake_node(tmp_path):
    node = tmp_path / "node"
    (node / "bin").mkdir(parents=True)
    (node / "bin" / "node").write_text("")
    (node / "bin" / "codex").write_text("")
    codex = node / "bin" / "codex"
    return node, codex


def test_codex_refuses_without_bwrap(tmp_path, monkeypatch):
    _, codex = fake_node(tmp_path)
    monkeypatch.setattr(server.shutil, "which", lambda n: str(codex) if n == "codex" else None)
    ran = []
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(server.ChatError, match="bwrap"):
        server.run_codex("hello")
    assert ran == []  # nothing was run unjailed


def test_codex_command_is_jailed(tmp_path, monkeypatch):
    node, codex = fake_node(tmp_path)
    home = tmp_path / "cx"
    home.mkdir()
    (home / "auth.json").write_text("{}")
    (home / "config.toml").write_text("secret = 1")
    (home / "AGENTS.md").write_text("private")
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOME", str(home))
    cmd = server.codex_command(str(codex))
    assert cmd[0] == "bwrap" and "--unshare-all" in cmd and "--clearenv" in cmd and "--die-with-parent" in cmd
    assert ["--bind", str(home / "auth.json"), "/cx/auth.json"] == cmd[cmd.index("--bind"):cmd.index("--bind") + 3]
    joined = " ".join(cmd)
    assert "config.toml" not in joined and "AGENTS.md" not in joined  # only the login files are shown
    assert "--sandbox" in cmd and cmd[cmd.index("--sandbox") + 1] == "read-only"
    for feature in ("shell_tool", "hooks", "plugins"):
        assert cmd[cmd.index(feature) - 1] == "--disable"
    assert cmd[cmd.index("CODEX_HOME") + 1] == "/cx"


def test_codex_run_reads_agent_message(tmp_path, monkeypatch):
    node, codex = fake_node(tmp_path)
    monkeypatch.setattr(server.shutil, "which", lambda n: str(codex) if n == "codex" else "/usr/bin/bwrap")

    class R:
        stdout = "\n".join(json.dumps(e) for e in (
            {"type": "thread.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"reply":"hi"}'}}))
        stderr = ""
    seen = {}
    monkeypatch.setattr(server.subprocess, "run", lambda argv, **k: seen.update(argv=argv, **k) or R)
    assert server.run_codex("the prompt") == '{"reply":"hi"}'
    assert seen["argv"][0] == "bwrap" and "the prompt" in seen["input"] and "[SYSTEM]" in seen["input"]


def test_codex_missing_command(monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    with pytest.raises(server.ChatError, match="codex"):
        server.run_codex("x")


def test_claude_command_and_env(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AGENT_CWD", tmp_path / "agent")
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/claude")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/parent/session")
    seen = {}

    class R:
        returncode = 0
        stdout = json.dumps({"result": "answer"})
        stderr = ""
    monkeypatch.setattr(server.subprocess, "run", lambda argv, **k: seen.update(argv=argv, **k) or R)
    assert server.run_claude("prompt") == "answer"
    a = seen["argv"]
    assert a[0] == "/usr/bin/claude" and a[a.index("--tools") + 1] == "" and "--no-session-persistence" in a
    assert "CLAUDE_CONFIG_DIR" not in seen["env"] and "CLAUDECODE" not in seen["env"]
    assert not any(k.startswith("CLAUDE_CODE_") for k in seen["env"])
    assert seen["cwd"] == tmp_path / "agent"
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_CONFIG_DIR", "/my/claude")
    server.run_claude("prompt")
    assert seen["env"]["CLAUDE_CONFIG_DIR"] == "/my/claude"


def test_claude_errors_are_chat_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "AGENT_CWD", tmp_path / "agent")
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    with pytest.raises(server.ChatError, match="not found"):
        server.run_claude("x")
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/claude")

    class R:
        returncode = 1
        stdout = "not json"
        stderr = "boom"
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: R)
    with pytest.raises(server.ChatError, match="claude"):
        server.run_claude("x")


def test_unknown_backend_falls_back_to_its_vendor(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    monkeypatch.setattr(sp, "ROOT", tmp_path / "picks")
    monkeypatch.setattr(server, "RUNNER", lambda b, p: '{"reply":"ok","actions":[]}')
    server.chat("hi", "codex-work")   # a name from older settings: the first Codex account
    assert server.load_talk()["backend"] == "codex"
    assert server.backend_name("nonsense") == "claude"


def test_timeout_is_a_chat_error_and_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    import subprocess

    def slow(b, p):
        raise subprocess.TimeoutExpired("claude", 1)
    monkeypatch.setattr(server, "RUNNER", slow)
    with pytest.raises(server.ChatError, match="timed out"):
        server.call_model("claude", "p")
    assert json.loads((sp.DATA / "calls.jsonl").read_text())["ok"] is False


def test_analyze_command_needs_setup(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    assert sp.main(["analyze"]) == 1
    assert "not set up" in capsys.readouterr().out


def test_ask_without_index_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    monkeypatch.setattr(sp, "ROOT", tmp_path / "picks")
    assert sp.main(["ask", "Is #{n} warm?"]) == 1
    assert "no index yet" in capsys.readouterr().out


def test_prompt_and_page_are_found():
    assert server.PROMPT.is_file() and "reply" in server.PROMPT.read_text()
    assert "Sample Pick" in server.config.asset("page.html").read_text()


def test_accounts_come_from_the_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", "main=/a:team=/b")
    (tmp_path / "settings.json").write_text(json.dumps({"codex_homes": {"work": "/c", "home": "/d"}}))
    assert server.claude_env()["CLAUDE_CONFIG_DIR"] == "/a"   # the first one is the default
    assert server.claude_env("team")["CLAUDE_CONFIG_DIR"] == "/b"
    assert str(server.codex_home()) == "/c" and str(server.codex_home("home")) == "/d"
    assert server.vendor_of("home") == "codex" and server.vendor_of("team") == "claude"
    seen = []
    monkeypatch.setattr(server, "run_claude", lambda p, k, m: seen.append(("claude", k, m)) or "x")
    monkeypatch.setattr(server, "run_codex", lambda p, k, m: seen.append(("codex", k, m)) or "x")
    monkeypatch.setattr(server, "log_call", lambda *a: None)
    server.call_model("team", "test", "haiku")
    server.call_model("home", "test")
    assert seen == [("claude", "team", "haiku"), ("codex", "home", "")]


def test_one_name_is_one_account(monkeypatch):
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", "main=/testC")
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", "main=/testX:work=/w")
    assert server.homes() == ({}, {"work": "/w"})   # neither "main": it cannot say which one is meant
    assert server.backend_name("main") == "work" and str(server.codex_home()) == "/w"
    with pytest.raises(server.ChatError, match="main"):
        server.claude_env("main")
    assert len(server.account_warnings()) == 1 and "main" in server.account_warnings()[0]


def test_no_usable_account_still_loads_the_conversation(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    monkeypatch.setattr(sp, "ROOT", tmp_path / "picks")
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", "main=/testC")
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", "main=/testX")
    st = server.state()   # the page still opens
    assert st["backend"] == "" and "messages" in st
    r = server.chat("hi", "main")   # using it says why
    assert r["messages"][-1]["role"] == "error" and "main" in r["messages"][-1]["text"]


def test_accounts_from_the_rooms_tool(tmp_path, monkeypatch):
    rooms = tmp_path / "rooms"
    rooms.mkdir()
    (rooms / "local.env").write_text("ROOMS_CODEX_HOMES=one=/x:two=/y\n")
    monkeypatch.setenv("SAMPLEPICK_ROOMS_DIR", str(rooms))
    assert server.homes() == ({"claude": ""}, {"one": "/x", "two": "/y"})   # the room's own names
    (tmp_path / "settings.json").write_text(json.dumps({"backend_aliases": {"two": "three"}}))
    assert server.backend_name("two") == "two"   # a name that exists wins over an older alias


def test_older_settings_still_work(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({
        "alt_codex_home": "/second", "backend_aliases": {"old": "codex-alt"}}))
    assert server.homes() == ({"claude": ""}, {"codex": "", "codex-alt": "/second"})
    assert server.backend_name("old") == "codex-alt"
    assert server.backend_name("codex-alt") == "codex-alt"
    assert str(server.codex_home("codex-alt")) == "/second"
    with pytest.raises(server.ChatError, match="no such account"):
        server.claude_env("claude-alt")


def test_model_reaches_the_command(tmp_path, monkeypatch):
    node, codex = fake_node(tmp_path)
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/" + n)
    cmd = server.codex_command(str(codex), tmp_path, "gpt-x")
    assert cmd[-2:] == ["-m", "gpt-x"]
    monkeypatch.setattr(server, "AGENT_CWD", tmp_path / "agent")
    seen = {}

    class R:
        returncode = 0
        stdout = json.dumps({"result": "answer"})
        stderr = ""
    monkeypatch.setattr(server.subprocess, "run", lambda argv, **k: seen.update(argv=argv) or R)
    server.run_claude("prompt", "claude", "sonnet")
    assert seen["argv"][-2:] == ["--model", "sonnet"]


def test_accounts_shown_are_the_signed_in_ones(tmp_path, monkeypatch):
    c1, c2, x1 = tmp_path / "c1", tmp_path / "c2", tmp_path / "x1"
    for d in (c1, c2, x1):
        d.mkdir()
    (c1 / ".credentials.json").write_text("{}")
    (x1 / "auth.json").write_text("{}")
    (x1 / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "b", "display_name": "B", "visibility": "list", "priority": 2},
        {"slug": "hidden", "visibility": "hide", "priority": 0},
        {"slug": "a", "display_name": "A", "visibility": "list", "priority": 1}]}))
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", f"main={c1}:team2={c2}")   # team2 set but not signed in
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", f"work1={x1}")
    monkeypatch.setattr(server.accounts.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(server.room_bridge, "room", lambda: {})
    got = server.agents_state()["accounts"]
    assert [a["key"] for a in got] == ["main", "work1"]
    assert [m["id"] for m in got[1]["models"]] == ["a", "b"] and got[1]["label"] == "work 1"
    assert [m["id"] for m in got[0]["models"]] == ["opus", "sonnet", "haiku", "fable"]


def test_accounts_file_matches_highflowlab():
    other = server.config.HERE.parent / "highflowlab" / "tools" / "accounts.py"
    if not other.is_file():
        pytest.skip("no highflowlab checkout next to this one")
    assert other.read_text() == (server.config.HERE / "accounts.py").read_text()
