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


def test_codex_run_reads_agent_message(tmp_path, monkeypatch):
    _, codex = fake_node(tmp_path)
    monkeypatch.setattr(server.shutil, "which", lambda n: str(codex) if n == "codex" else "/usr/bin/bwrap")

    class R:
        stdout = "\n".join(json.dumps(e) for e in (
            {"type": "thread.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"reply":"hi"}'}}))
        stderr = ""
    seen = {}
    monkeypatch.setattr(server.codex_run, "run", lambda codex, home, prompt, timeout, **k: seen.update(
        codex=codex, prompt=prompt, **k) or R)
    assert server.run_codex("the prompt", model="gpt-x") == '{"reply":"hi"}'
    assert seen["codex"] == str(codex) and "the prompt" in seen["prompt"] and "[SYSTEM]" in seen["prompt"]
    assert seen["model"] == "gpt-x"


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


def test_older_settings_are_rewritten_once(tmp_path, monkeypatch):
    """alt_codex_home (a second login the older versions called codex-alt) becomes codex_homes, named after
    its folder; the old file is kept as .bak; a conversation saved under the old name still finds it."""
    cfg = tmp_path / "settings.json"
    old = {"alt_codex_home": "/x/.codex-work", "backend_aliases": {"old": "codex-alt"}, "language": "zh"}
    cfg.write_text(json.dumps(old))
    assert server.migrate_settings() is True
    new = json.loads(cfg.read_text())
    assert new["codex_homes"] == {"codex": "", "codex-work": "/x/.codex-work"} and "alt_codex_home" not in new
    assert new["language"] == "zh" and "claude_homes" not in new
    assert json.loads((tmp_path / "settings.json.bak").read_text()) == old
    assert server.homes() == ({"claude": ""}, {"codex": "", "codex-work": "/x/.codex-work"})
    assert server.backend_name("old") == "codex-work" and server.backend_name("codex-alt") == "codex-work"
    assert str(server.codex_home("codex-work")) == "/x/.codex-work"
    with pytest.raises(server.ChatError, match="no such account"):
        server.claude_env("claude-alt")
    assert server.migrate_settings() is False                     # next start: nothing to do
    assert json.loads(cfg.read_text()) == new and not (tmp_path / "settings.json.bak1").exists()


def test_older_setting_on_a_rooms_folder_keeps_following_the_rooms_tool(tmp_path, monkeypatch):
    """Both old folders are in the rooms tool's lists: the old fields are removed, the old names point at the
    accounts on those folders, and no list is written, so an account added to the rooms tool later shows up."""
    cfg = tmp_path / "settings.json"
    rooms = {"ROOMS_CLAUDE_HOMES": "c1=:c2=/h/.claude-two", "ROOMS_CODEX_HOMES": "x1=:x2=/h/.codex-two"}
    monkeypatch.setattr(server.room_link, "rooms_env", lambda: rooms)
    cfg.write_text(json.dumps({"alt_claude_config_dir": "/h/.claude-two", "alt_codex_home": "/h/.codex-two/",
                               "language": "zh"}))
    assert server.migrate_settings() is True
    assert json.loads(cfg.read_text()) == {"language": "zh",
                                           "backend_aliases": {"claude-alt": "c2", "codex-alt": "x2"}}
    assert server.backend_name("codex-alt") == "x2" and server.backend_name("claude-alt") == "c2"
    rooms["ROOMS_CODEX_HOMES"] += ":x3=/h/.codex-three"                      # added in the rooms tool later
    assert server.homes()[1] == {"x1": "", "x2": "/h/.codex-two", "x3": "/h/.codex-three"}
    assert server.migrate_settings() is False


def test_older_setting_beside_a_rooms_list_without_its_folder_is_kept_as_extra(tmp_path, monkeypatch):
    """The rooms tool's list is in use and the old folder is not in it: the old account goes into
    extra_codex_homes, added after that list, so the room's accounts still follow it (a fifth one shows up)
    and the old names, a user's own alias too, stay on that Codex folder."""
    cfg = tmp_path / "settings.json"
    rooms = {"ROOMS_CLAUDE_HOMES": "c1=:c2=/c", "ROOMS_CODEX_HOMES": "x1=:x2=/w"}
    monkeypatch.setattr(server.room_link, "rooms_env", lambda: rooms)
    cfg.write_text(json.dumps({"alt_codex_home": "/elsewhere/.studio", "backend_aliases": {"mine": "codex-alt"}}))
    assert server.migrate_settings() is True
    assert json.loads(cfg.read_text()) == {"extra_codex_homes": {"studio": "/elsewhere/.studio"},
                                           "backend_aliases": {"mine": "studio", "codex-alt": "studio"}}
    assert server.homes()[1] == {"x1": "", "x2": "/w", "studio": "/elsewhere/.studio"}
    rooms["ROOMS_CODEX_HOMES"] += ":x3=/x3"                                    # added in the rooms tool later
    assert list(server.homes()[1]) == ["x1", "x2", "x3", "studio"]
    for old in ("mine", "codex-alt"):
        assert server.backend_name(old) == "studio" and server.vendor_of(old) == "codex"
    assert server.migrate_settings() is False


def test_extra_accounts_are_added_after_the_list_in_use(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({"extra_claude_homes": "more=/m:claude=/x"}))
    assert server.homes()[0] == {"claude": "", "more": "/m"}                  # after the default login, which keeps its name
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", "a=/a")
    assert server.homes()[0] == {"a": "/a", "more": "/m", "claude": "/x"}     # after a variable's list
    monkeypatch.setattr(server.room_link, "rooms_env", lambda: {"ROOMS_CLAUDE_HOMES": "more=/r"})
    monkeypatch.delenv("SAMPLEPICK_CLAUDE_HOMES")
    assert server.homes()[0] == {"more": "/r", "claude": "/x"}                # a name in the list keeps it


def test_older_setting_with_a_rooms_list_for_the_other_vendor_only(tmp_path, monkeypatch):
    """The rooms tool lists Codex accounts only; the old Claude folder's name is taken by one of them."""
    cfg = tmp_path / "settings.json"
    monkeypatch.setattr(server.room_link, "rooms_env", lambda: {"ROOMS_CODEX_HOMES": "xa=/xa:team=/w"})
    cfg.write_text(json.dumps({"alt_claude_config_dir": "/y/.team", "alt_codex_home": "/w/",
                               "backend_aliases": {"old": "codex-alt"}}))
    assert server.migrate_settings() is True
    new = json.loads(cfg.read_text())
    assert new["claude_homes"] == {"claude": "", "claude-team": "/y/.team"} and "codex_homes" not in new
    assert new["backend_aliases"] == {"old": "team", "codex-alt": "team", "claude-alt": "claude-team"}
    assert server.homes() == ({"claude": "", "claude-team": "/y/.team"}, {"xa": "/xa", "team": "/w"})
    assert server.account_warnings() == []


def test_older_setting_with_a_variable_given_once_is_kept(tmp_path, monkeypatch):
    """A *_HOMES variable lasts one start: the old account is written out and still there at the next one."""
    cfg = tmp_path / "settings.json"
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", "main=")
    cfg.write_text(json.dumps({"alt_claude_config_dir": "/x/.claude-b"}))
    (tmp_path / "settings.json.bak").write_text("{}")
    assert server.migrate_settings() is True
    monkeypatch.delenv("SAMPLEPICK_CLAUDE_HOMES")
    assert server.homes()[0] == {"claude": "", "claude-b": "/x/.claude-b"}
    assert (tmp_path / "settings.json.bak1").exists()                             # earlier backups kept


def test_rewritten_settings_keep_their_permissions(tmp_path):
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps({"alt_codex_home": "/x/.codex-b"}))
    cfg.chmod(0o600)
    assert server.migrate_settings() is True
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "settings.json.bak").stat().st_mode & 0o777 == 0o600


def test_name_from_the_folder_does_not_take_another_account(tmp_path):
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps({"alt_claude_config_dir": "/x/codex", "alt_codex_home": "/y/codex"}))
    server.migrate_settings()
    new = json.loads(cfg.read_text())
    assert new["claude_homes"] == {"claude": "", "claude-codex": "/x/codex"}   # "codex" is the default codex
    assert new["codex_homes"] == {"codex": "", "codex-codex": "/y/codex"}
    assert server.account_warnings() == []


def test_old_second_login_variable_says_what_to_use(monkeypatch):
    monkeypatch.setenv("SAMPLEPICK_ALT_CODEX_HOME", "/x")
    assert server.homes()[1] == {"codex": ""}
    assert any("SAMPLEPICK_CODEX_HOMES" in w for w in server.account_warnings())

def test_model_reaches_the_claude_command(tmp_path, monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/" + n)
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
