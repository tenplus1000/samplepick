"""A conversation called into the room: real session, member file, account / vendor rules, replies."""
import json
from pathlib import Path

import pytest

import room_link
import samplepick as sp
import server


class FakeRoom:
    """The rooms server and the room command, in memory."""

    def __init__(self):
        self.members = {}   # session -> {name, kind, off}
        self.posts = []     # (seq, from_name, text)
        self.seq = 10
        self.calls = []
        self.left = {}      # session -> off mark of members moved out
        self.adopted = {}   # session -> what `room adopt` was told: room, account, model, cwd

    def room(self):
        return {"id": "R1", "name": "test room",
                "members": [{"name": m["name"], "kind": m["kind"], "online": True, "off": m["off"], "session": s,
                             "account": self.adopted.get(s, {}).get("account", ""),
                             "model": self.adopted.get(s, {}).get("model", ""), "background": s in self.adopted}
                            for s, m in self.members.items()]}

    def send(self, name, text, via=""):
        self.via = via
        self.seq += 1
        self.posts.append((self.seq, "user", f"@{name} {text}"))
        return self.seq

    def say(self, who, text):
        self.seq += 1
        self.posts.append((self.seq, who, text))

    def replies(self, name, since):
        return [{"seq": s, "at": 0, "text": t} for s, f, t in self.posts if f == name and s > since]

    def room_cmd(self, *args, sid=""):
        self.calls.append((args, sid))
        if args[0] == "adopt":   # as the user; the target conversation comes right after the command
            target, opt = args[1], dict(zip(args[2::2], args[3::2]))
            old = self.members.get(target) or {"name": None, "off": self.left.pop(target, False)}
            self.members[target] = {"name": opt.get("--name") or old["name"],
                                    "kind": "claude" if "--permission-mode" in opt else "codex", "off": False}
            self.adopted[target] = {**self.adopted.get(target, {}), "room": opt["--room"], "account": opt["--account"],
                                    **({"model": opt["--model"]} if "--model" in opt else {}),
                                    **({"cwd": opt["--cwd"]} if "--cwd" in opt else {})}
            return
        if not sid:   # as the user: find the member by name
            sid = next(s for s, m in self.members.items() if m["name"] == args[1])
        if args[0] == "join":
            # like the rooms server: coming back keeps the off mark it left with
            self.members[sid] = {"name": args[args.index("--name") + 1], "kind": args[args.index("--kind") + 1],
                                 "off": self.left.pop(sid, False)}
        elif args[0] == "model":
            if sid not in self.adopted:
                raise room_link.RoomError("opened in its own window: change it there (/model)")
            self.adopted[sid]["model"] = "" if args[2] == "default" else args[2]
        elif args[0] in ("on", "off"):
            self.members[sid]["off"] = args[0] == "off"
        elif args[0] == "move":
            gone = self.members.pop(sid, None)
            if gone:
                self.left[sid] = gone["off"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "DATA", tmp_path / "data")
    monkeypatch.setattr(sp, "ROOT", tmp_path / "picks")
    monkeypatch.setattr(room_link, "STATE", tmp_path / "state")
    (tmp_path / "program.txt").write_text("# program conversations\n")
    monkeypatch.setenv("SAMPLEPICK_PROGRAM_CONVERSATIONS", str(tmp_path / "program.txt"))
    c1, c2, x1, x2 = (tmp_path / n for n in ("c1", "c2", "x1", "x2"))
    for d in (c1, c2, x1, x2):
        d.mkdir()
    monkeypatch.setenv("SAMPLEPICK_CLAUDE_HOMES", f"c1={c1}:c2={c2}")
    monkeypatch.setenv("SAMPLEPICK_CODEX_HOMES", f"x1={x1}:x2={x2}")
    fake = FakeRoom()
    monkeypatch.setattr(server.room_bridge, "room", fake.room)
    monkeypatch.setattr(server.room_bridge, "room_id", lambda: "R1")
    monkeypatch.setattr(server.room_bridge, "send", fake.send)
    monkeypatch.setattr(server.room_bridge, "replies", fake.replies)
    monkeypatch.setattr(server.room_bridge, "_call", lambda *a, **k: [{"seq": fake.seq}])
    monkeypatch.setattr(room_link, "_room", fake.room_cmd)
    turns = []
    codex_saved = {"value": True}

    def turn(ag, text, new=False):
        turns.append((dict(ag), text, new))
        if new and ag["vendor"] == "codex":
            ag["id"] = "thread-1"
            if codex_saved["value"]:
                sessions = server.account(ag["account"])["home"] / "sessions" / "2026" / "12" / "17"
                sessions.mkdir(parents=True, exist_ok=True)
                (sessions / f"rollout-thread-{ag['id']}.jsonl").write_text("{}\n")
        if new and ag["vendor"] == "claude":   # claude writes its record under the login folder
            home = server.account(ag["account"])["home"]
            (home / "projects" / "-repo").mkdir(parents=True, exist_ok=True)
            (home / "projects" / "-repo" / f"{ag['id']}.jsonl").write_text("{}\n")
        return "ready"
    monkeypatch.setattr(server, "session_turn", turn)
    monkeypatch.setattr(server, "RUNNER", lambda b, p: '{"reply":"ok","actions":[]}')
    return {"fake": fake, "turns": turns, "c1": c1, "c2": c2, "tmp": tmp_path, "codex_saved": codex_saved}


def test_cli_pinned_to_its_conversation(env, monkeypatch, capsys):
    a = sp.new_conv()
    b = sp.new_conv()   # the page now shows b
    a["items"] = [{"n": 71, "path": "/x/a.wav", "file": "/x/a.wav", "name": "a", "slot": "", "question": "", "score": 1}]
    sp.save_conv(a)
    monkeypatch.setenv("SAMPLEPICK_TALK", a["id"])
    assert sp.main(["list"]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["n"] == 71
    assert sp.main(["notes", "--set", "likes warm keys"]) == 0
    capsys.readouterr()
    assert (sp.DATA / "current.txt").read_text() == b["id"]           # the page's choice is untouched
    assert sp.load_conv(a["id"])["messages"][-1]["role"] == "note"   # the page sees what it did
    assert sp.load_conv(b["id"])["messages"] == []
    monkeypatch.setenv("SAMPLEPICK_TALK", "nope")
    assert sp.main(["list"]) == 1


def test_call_to_room_opens_a_session_and_joins(env):
    c = sp.new_conv()
    server.chat("a warm piano loop", "c2", model="haiku")
    c = server.to_room(c["id"], "piano")
    ag = c["agent"]
    seeded = env["turns"][0]
    assert seeded[2] is True and seeded[0]["account"] == "c2" and seeded[0]["model"] == "haiku"
    assert "SAMPLEPICK_TALK=" + c["id"] in seeded[1] and "a warm piano loop" in seeded[1]
    assert "SAMPLEPICK_DATA=" in seeded[1] and "SAMPLEPICK_ROOT=" in seeded[1]
    assert env["fake"].adopted[ag["id"]] == {"room": "R1", "account": "c2", "model": "haiku",
                                             "cwd": str(server.config.HERE)}
    assert env["fake"].members[ag["id"]] == {"name": "piano", "kind": "claude", "off": False}
    assert server.public_agent(ag) == {"vendor": "claude", "account": "c2", "model": "haiku", "room": "R1",
                                       "name": "piano", "on": True}
    with pytest.raises(ValueError, match="stateless|room"):
        server.chat("more", "c2")
    with pytest.raises(ValueError, match="already"):
        server.to_room(c["id"], "piano")


def test_a_conversation_that_talked_goes_in_with_what_it_last_used(env):
    c = sp.new_conv()
    server.chat("a warm piano loop", "c2", model="haiku")
    c = server.to_room(c["id"], "piano", "x1", "gpt-x")   # the page's pick changed, nothing sent since
    assert (c["agent"]["vendor"], c["agent"]["account"], c["agent"]["model"]) == ("claude", "c2", "haiku")


def test_opened_session_is_listed_as_a_program_conversation(env):
    c = server.to_room(sp.new_conv()["id"], "drums", "x2", "")
    lines = (env["tmp"] / "program.txt").read_text().splitlines()
    assert lines[1].startswith("thread-1  # ") and c["id"] in lines[1]


def test_waiting_survives_a_reload(env):
    c = sp.new_conv()
    r = server.room_send(c["id"], "find me a bass", name="helper")
    assert r["waiting"] == ["helper"] and server.state()["waiting"] == ["helper"]


def test_codex_member_file(env):
    c = sp.new_conv()
    c = server.to_room(c["id"], "drums", "x2", "gpt-x")
    assert c["agent"]["id"] == "thread-1"
    assert env["fake"].adopted["thread-1"] == {"room": "R1", "account": "x2", "model": "gpt-x"}
    assert env["fake"].members["thread-1"] == {"name": "drums", "kind": "codex", "off": False}


def test_codex_without_saved_session_is_not_registered(env):
    env["codex_saved"]["value"] = False
    c = sp.new_conv()
    with pytest.raises(ValueError, match="not saved under.*not added to the room"):
        server.to_room(c["id"], "drums", "x2", "gpt-x")

    saved = sp.load_conv(c["id"])
    assert not saved.get("agent")
    assert env["fake"].members == {}
    assert not (env["tmp"] / "state" / "codex-members" / "thread-1.json").exists()


def test_claude_without_saved_session_is_not_registered(env, monkeypatch):
    monkeypatch.setattr(server, "session_turn", lambda ag, text, new=False: "ready")   # writes nothing
    c = sp.new_conv()
    with pytest.raises(ValueError, match="not saved under.*not added to the room"):
        server.to_room(c["id"], "keys", "c1", "")
    assert not sp.load_conv(c["id"]).get("agent") and env["fake"].members == {}


@pytest.mark.parametrize("key", ["c1", "x1"])
def test_called_back_in_catches_up_and_is_online(env, key):
    c = server.to_room(sp.new_conv()["id"], "keys", key, "")
    sid = c["agent"]["id"]
    server.set_online(c["id"], False)
    room_link.move_out("keys", sid)            # moved out still marked off
    server.poll(c["id"], 0)                    # the page notices it is out
    sp.switch_conv(c["id"])
    server.chat("a brighter one", key)
    n = len(env["turns"])
    c = server.to_room(c["id"], "keys", key, "")
    assert c["agent"]["id"] == sid
    caught = env["turns"][n:]
    assert len(caught) == 1 and caught[0][2] is False and "a brighter one" in caught[0][1]
    assert env["fake"].members[sid]["off"] is False   # online again, not left off from last time
    assert server.public_agent(c["agent"])["on"] is True


def test_codex_still_held_by_the_room_is_not_called_back(env, monkeypatch):
    c = server.to_room(sp.new_conv()["id"], "drums", "x1", "")
    server.set_online(c["id"], False)
    room_link.move_out("drums", c["agent"]["id"])
    server.poll(c["id"], 0)
    sp.switch_conv(c["id"])
    server.chat("more snare", "x1")

    def held(ag, text, new=False):
        raise server.ChatError("codex: thread thread-1 already has an active writer")
    monkeypatch.setattr(server, "session_turn", held)
    with pytest.raises(ValueError, match="still holds.*not added to the room"):
        server.to_room(c["id"], "drums", "x1", "")
    assert sp.load_conv(c["id"])["agent"]["room"] == "" and c["agent"]["id"] not in env["fake"].members


def test_vendor_locked_while_online_then_moves_out_into_a_new_conversation(env):
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "sonnet")
    with pytest.raises(ValueError, match="offline"):
        server.change_account(c["id"], "x1")
    server.set_online(c["id"], False)
    fresh = server.change_account(c["id"], "x1", "gpt-x")
    assert fresh["id"] != c["id"] and fresh["backend"] == "x1" and fresh["messages"] == []
    old = sp.load_conv(c["id"])
    assert old["agent"]["room"] == "" and c["agent"]["id"] not in env["fake"].members
    assert ("move", "keys", "none") in [x[0] for x in env["fake"].calls]


def test_same_vendor_account_switch_moves_the_record(env):
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "")
    sid = c["agent"]["id"]
    same = server.change_account(c["id"], "c2")
    assert same["id"] == c["id"] and same["agent"]["account"] == "c2"
    assert (env["c2"] / "projects" / "-repo" / f"{sid}.jsonl").is_file()
    assert env["fake"].adopted[sid]["account"] == "c2"   # adopted again with the new account
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(room_link, "running", lambda v, s: True)   # the room is running a turn of it
    try:
        with pytest.raises(room_link.RoomError, match="answering"):
            server.change_account(c["id"], "c1")
    finally:
        mp.undo()


def test_room_replies_come_into_the_conversation(env):
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "")
    r = server.room_send(c["id"], "darker please", selected=[3])
    assert r["messages"][0]["to"] == "keys"
    sent = env["fake"].posts[-1][2]
    assert sent.startswith("@keys ") and "darker please" in sent and "[ticked: 3]" in sent
    env["fake"].say("keys", "@user asked for darker keys, 1 and 2 are the best")
    n = len(sp.load_conv(c["id"])["messages"]) - 1
    got = server.poll(c["id"], n)
    assert got["messages"][-1] == {"role": "assistant", "from": "keys", "seq": env["fake"].seq,
                                   "text": "asked for darker keys, 1 and 2 are the best"}
    assert server.poll(c["id"], got["count"])["messages"] == []   # not twice


def test_another_member_gets_the_binding(env):
    c = sp.new_conv()
    server.room_send(c["id"], "find me a bass", name="helper")
    sent = env["fake"].posts[-1][2]
    assert sent.startswith("@helper ") and c["id"] in sent and "guide-" in sent
    env["fake"].say("helper", "on it")
    got = server.poll(c["id"], 0)
    assert got["messages"][-1]["from"] == "helper" and got["waiting"] == []


def test_room_send_returns_what_came_since_the_page_count(env):
    c = sp.new_conv()
    server.room_send(c["id"], "find me a bass", name="helper")
    env["fake"].say("helper", "bass: 1 and 2")
    server.poll(c["id"], 1)                    # saved by a poll whose answer the page never applied
    r = server.room_send(c["id"], "and a kick", name="helper", n=1)
    assert r["from"] == 1 and r["count"] == 3 and [m["text"] for m in r["since"]] == ["bass: 1 and 2", "and a kick"]


def test_two_messages_to_another_member_bring_each_reply_once(env):
    c = sp.new_conv()
    server.room_send(c["id"], "find me a bass", name="helper")
    server.room_send(c["id"], "and a kick", name="helper")
    assert len(sp.load_conv(c["id"])["watch"]) == 1
    env["fake"].say("helper", "bass: 1 and 2")
    got = server.poll(c["id"], 0)
    assert [m["text"] for m in got["messages"] if m.get("from")] == ["bass: 1 and 2"]
    assert got["waiting"] == ["helper"]           # still waiting for the second answer
    env["fake"].say("helper", "kick: 5")
    got = server.poll(c["id"], 0)
    assert [m["text"] for m in got["messages"] if m.get("from")] == ["bass: 1 and 2", "kick: 5"]
    assert got["waiting"] == [] and server.poll(c["id"], got["count"])["messages"] == []


def test_a_room_reply_during_a_page_chat_is_kept(env, monkeypatch):
    c = sp.new_conv()
    server.room_send(c["id"], "find me a bass", name="helper")

    def slow_model(backend, prompt):   # the member answers while the page's model is still thinking
        env["fake"].say("helper", "bass: 1 and 2")
        server.poll(c["id"], 0)
        return '{"reply":"ok","actions":[]}'
    monkeypatch.setattr(server, "RUNNER", slow_model)
    r = server.chat("and something else", "c1", n=1)   # the page had shown its one line
    assert r["from"] == 1 and r["count"] == 4
    assert [m["text"] for m in r["since"]] == ["bass: 1 and 2", "and something else", "ok"]
    kept = [(m["role"], m["text"]) for m in sp.load_conv(c["id"])["messages"]]
    assert kept == [("user", "find me a bass"), ("assistant", "bass: 1 and 2"),
                    ("user", "and something else"), ("assistant", "ok")]


def test_moved_out_elsewhere_goes_back_to_not_in_room(env):
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "")
    env["fake"].members.clear()   # someone ran `room move keys none`
    got = server.poll(c["id"], 0)
    assert got["agent"]["room"] == "" and sp.load_conv(c["id"])["agent"]["room"] == ""
    assert sp.list_convs()[0]["room"] == ""


def test_account_name_is_the_rooms_name_for_that_folder(tmp_path, monkeypatch):
    import room_link
    monkeypatch.setattr(room_link, "rooms_env", lambda: {
        "ROOMS_CODEX_HOMES": f"x1=:x2={tmp_path}/.codex-two", "ROOMS_CLAUDE_HOMES": f"c1={tmp_path}/c"})
    assert room_link.account_name("codex", tmp_path / ".codex-two", "fb") == "x2"
    assert room_link.account_name("codex", Path.home() / ".codex", "fb") == "x1"        # the default login
    assert room_link.account_name("claude", tmp_path / ".codex-two", "fb") == "fb"     # not a Claude folder


def test_the_model_of_another_member_is_changed_by_the_rooms_tool(env, monkeypatch):
    listed = server.account_list
    monkeypatch.setattr(server, "account_list", lambda: [dict(a, ok=True) for a in listed()])   # all signed in
    c = sp.new_conv()
    server.chat("a warm piano loop", "c2", model="")
    c = server.to_room(c["id"], "keys")
    sp.new_conv()                                   # the page is on another conversation now
    env["fake"].members["win-1"] = {"name": "window", "kind": "claude", "off": False}   # opened in a window
    room = server.agents_state()["room"]
    keys = next(m for m in room["members"] if m["name"] == "keys")
    assert (keys["background"], keys["account_key"]) == (True, "c2")
    assert next(m for m in room["members"] if m["name"] == "window")["background"] is False
    assert server.member_model("keys", "opus") == {"name": "keys", "model": "opus"}
    assert env["fake"].calls[-1] == (("model", "keys", "opus", "--room", "R1"), "")
    assert env["fake"].adopted[c["agent"]["id"]]["model"] == "opus"
    again = sp.load_conv(c["id"])                    # the page's own record of it follows
    assert again["agent"]["model"] == again["model"] == "opus"
    server.member_model("keys", "")                  # back to the account's default
    assert env["fake"].calls[-1][0][2] == "default"
    with pytest.raises(ValueError, match="window"):
        server.member_model("window", "opus")
    with pytest.raises(ValueError, match="no member"):
        server.member_model("nobody", "opus")


def test_a_member_on_an_account_known_by_the_rooms_name_maps_to_that_account(env, monkeypatch):
    accts = [{"key": "x1", "vendor": "codex"}, {"key": "x2", "vendor": "codex"}]
    monkeypatch.setattr(room_link, "rooms_env", lambda: {"ROOMS_CODEX_HOMES": f"shared={env['tmp'] / 'x2'}"})
    assert server.member_account({"kind": "codex", "account": "shared"}, accts) == "x2"
    # a login that is none of this page's accounts: no borrowing the first of its vendor (the page greys the
    # model button and says why, instead of offering another account's models)
    assert server.member_account({"kind": "codex", "account": "elsewhere"}, accts) == ""
    assert server.member_account({"kind": "codex", "account": ""}, accts) == ""
    assert server.member_account({"kind": "claude", "account": "shared"}, accts) == ""


@pytest.mark.parametrize("change", [{"model": "opus"}, {"key": "c2"}, {"key": "c2", "model": "haiku"}])
def test_an_offline_member_stays_offline_after_a_new_model_or_account(env, change):
    # adopting again (to take the new model or account) marks a member online; one that was off goes back off,
    # one that was on is only adopted
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "sonnet")
    sid = c["agent"]["id"]
    server.set_online(c["id"], False)
    n = len(env["fake"].calls)
    out = server.change_account(c["id"], change.get("key", "c1"), change.get("model"))
    assert [x[0][0] for x in env["fake"].calls[n:] if x[0][0] in ("adopt", "on", "off")] == ["adopt", "off"]
    assert env["fake"].members[sid]["off"] is True
    assert server.public_agent(out["agent"])["on"] is False
    server.set_online(c["id"], True)
    n = len(env["fake"].calls)
    server.change_account(c["id"], "c1", "haiku")
    assert [x[0][0] for x in env["fake"].calls[n:] if x[0][0] in ("adopt", "on", "off")] == ["adopt"]
    assert env["fake"].members[sid]["off"] is False


def test_an_offline_member_that_cannot_be_taken_off_again_is_reported(env, monkeypatch):
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "sonnet")
    sid = c["agent"]["id"]
    server.set_online(c["id"], False)
    real = env["fake"].room_cmd

    def off_fails(*args, sid=""):
        if args[0] == "off":
            raise room_link.RoomError("exit 1")
        return real(*args, sid=sid)
    monkeypatch.setattr(room_link, "_room", off_fails)
    out = server.change_account(c["id"], "c1", "opus")   # saved, so it comes back as the conversation + a warning
    assert "online in the room now" in out["warning"] and out["model"] == "opus"
    kept = sp.load_conv(c["id"])                     # the new model is in effect and saved, not lost
    assert "warning" not in kept                     # the warning is for this answer only
    assert kept["model"] == kept["agent"]["model"] == "opus"
    assert env["fake"].members[sid]["off"] is False and server.public_agent(kept["agent"])["on"] is True


@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize("change", [("x1", None), ("c2", None), ("c1", "opus")])
def test_nothing_changes_while_the_room_cannot_say_where_a_member_is(env, monkeypatch, off, change):
    # online, offline or unknown: only a member known to be offline may be moved out, and adopting again (which
    # may need putting it back off) needs to know too. The rooms server not answering is unknown, not offline
    c = server.to_room(sp.new_conv()["id"], "keys", "c1", "sonnet")
    if off:
        server.set_online(c["id"], False)
    before = json.dumps(sp.load_conv(c["id"]), sort_keys=True)
    n = len(env["fake"].calls)
    monkeypatch.setattr(server.room_bridge, "room", lambda: {})
    with pytest.raises(ValueError, match="cannot tell whether keys is online"):
        server.change_account(c["id"], *change)
    assert env["fake"].calls[n:] == [] and json.dumps(sp.load_conv(c["id"]), sort_keys=True) == before
