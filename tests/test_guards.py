"""Guards over the whole repo, one per kind of mistake that was fixed in one place and left in another.

A fix for a bug of one of these kinds is not done until the rule here covers it; a new kind of bug gets a new
rule here, written so it fails anywhere in the code, not only where it was first found.
(tests/test_platforms.py is the other half of the first rule: every function using these markers needs a test
pretending to be macOS, WSL and Linux.)
"""
import ast
import io
import os
import re
import tokenize
from pathlib import Path

import pytest

import room_link
from oscheck import simulate
from test_platforms import SYSTEM

ROOT = Path(__file__).resolve().parent.parent
PROGRAM = sorted(ROOT.glob("*.py"))
PAGE = (ROOT / "page.html").read_text(encoding="utf-8")
SHARED = ("accounts.py", "codex_run.py")          # one file kept in two repos (highflowlab's tools/)


def code_lines(path):
    """{line number: (the code on it, the innermost function it is in or None)}, without comments and
    docstrings."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    docs, owner = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.update(range(first.lineno, first.end_lineno + 1))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in range(node.lineno, node.end_lineno + 1):
                owner.setdefault(n, []).append(node.name)       # ast.walk goes outer before inner
    lines = dict(enumerate(text.splitlines(), 1))
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            lines[tok.start[0]] = lines[tok.start[0]][:tok.start[1]]
    return {n: (code, (owner.get(n) or [None])[-1]) for n, code in lines.items() if n not in docs and code.strip()}


def hits(pattern, files=PROGRAM):
    """(file, line, function or None) for every code line matching pattern."""
    out = []
    for path in files:
        for n, (code, fn) in sorted(code_lines(path).items()):
            if re.search(pattern, code):
                out.append((path.name, n, fn))
    return out


# ---- code that depends on the system ----

def test_system_specific_code_lives_in_functions():
    # a module-level check runs once at import, where no test can pretend to be another system
    outside = [f"{f}:{n}" for f, n, fn in hits(SYSTEM) if fn is None]
    assert not outside, f"system-specific code outside a function (move it into one, tested in test_platforms): {outside}"


def test_lists_of_folders_are_not_split_on_a_colon():
    # "name=C:\\x" on Windows: lists are split like PATH (os.pathsep, accounts.parse_homes)
    bad = [f"{f}:{n}" for f, n, _ in hits(r"""\.split\(\s*["']:["']\s*\)""")]
    bad += [f"page.html:{PAGE[:m.start()].count(chr(10)) + 1}" for m in re.finditer(r"""\.split\(\s*["']:["']\s*\)""", PAGE)]
    assert not bad, f'split(":") on a list (use os.pathsep / accounts.parse_homes): {bad}'


def test_virtual_env_programs_come_from_one_place():
    bad = [f"{f}:{n} ({fn})" for f, n, fn in hits(r"\.venv\b") if not (f == "accounts.py" and fn == "venv_program")]
    assert not bad, f".venv paths built by hand (bin/ vs Scripts\\ on Windows; use accounts.venv_program): {bad}"


ACCOUNT_NAME = re.compile(r"\b(claude|codex)[-_ ]?([0-9]+|alt|b)\b", re.I)


def test_no_built_in_account_names():
    # accounts are whatever the user names in their own settings (or the rooms tool's)
    files = PROGRAM + [ROOT / "page.html", ROOT / "README.md", ROOT / "README.zh-TW.md", ROOT / "room_guide.md", ROOT / "prompt.md"] + \
        sorted((ROOT / "contrib").iterdir())
    bad = [f"{p.name}:{m.group(0)}" for p in files for m in ACCOUNT_NAME.finditer(p.read_text(encoding="utf-8"))]
    assert not bad, f"account names written into the code (they come from settings): {bad}"


def _highflowlab_tools():
    for d in (os.environ.get("SAMPLEPICK_HIGHFLOWLAB"), ROOT.parent / "highflowlab", Path.home() / "highflowlab"):
        if d and (Path(d) / "tools" / SHARED[0]).is_file():
            return Path(d) / "tools"
    return None


def test_shared_files_match_highflowlab():
    tools = _highflowlab_tools()
    if tools is None:
        pytest.skip("no highflowlab checkout on this computer (next to this one, in the home folder, or SAMPLEPICK_HIGHFLOWLAB)")
    differ = [n for n in SHARED if (tools / n).read_bytes() != (ROOT / n).read_bytes()]
    assert not differ, f"{differ} differ from {tools}: the two copies are one file, change both"


# ---- which programs may be stopped ----

SID = "qa123"
# a window someone opened on this conversation: claude / codex themselves, or run by a JavaScript runner
WINDOWS = [
    ["claude", "--resume", SID], ["claude", "-r", SID], ["claude", f"--resume={SID}"],
    ["/usr/local/bin/codex", "resume", SID], ["codex.exe", "resume", SID],
    ["node", "/x/lib/node_modules/@openai/codex/bin/codex.js", "resume", SID],
    ["node", "/x/@anthropic-ai/claude-code/cli.js", "-r", SID], ["/usr/bin/node", "/x/bin/codex", "resume", SID],
    ["bun", "/x/claude", "--resume", SID], ["deno", "/x/codex.mjs", "resume", SID],
]
# everything else: other programs that carry the words, the room's own background turns, other conversations
NOT_WINDOWS = [
    ["python3", "resume_queue.py", SID], ["vim", "resume-notes", SID], ["vim", "codex", "resume", SID],
    ["python3", "codex", "resume", SID], ["echo", "claude", "--resume", SID], ["bash", "claude", "--resume", SID],
    ["/bin/zsh", "-c", "codex", "resume", SID], ["/bin/zsh", "-c", f"codex resume {SID}"],
    ["sudo", "codex", "resume", SID], ["env", "claude", "--resume", SID], ["nohup", "claude", "-r", SID],
    ["node", "server.js", "codex", "resume", SID], ["node", "claude-helper.js", "--resume", SID],
    ["claude", "--resume", "other", SID], ["claude", "--resume", SID + "x"], ["claude", f"--resume={SID}x"],
    ["claude", "-p", "--resume", SID], ["claude", "--print", "-r", SID], ["codex", "exec", "resume", SID],
    ["codex", "app-server"], ["codex", "resume", "--last"], ["codex", SID, "resume"], ["claude", SID, "--resume"],
    ["claudex", "--resume", SID], ["my-codex", "resume", SID], ["codex", "--resume", SID], ["claude", "resume", SID],
    [], ["node"],
]


@pytest.mark.parametrize("os_name", ["darwin", "wsl", "linux"])
def test_only_claude_and_codex_resuming_this_conversation_count_as_its_window(os_name):
    with simulate(os_name):
        assert [a for a in WINDOWS if not room_link.holds_window(a, SID)] == []
        assert [a for a in NOT_WINDOWS if room_link.holds_window(a, SID)] == []


def test_programs_are_stopped_only_after_holds_window():
    # a second way of picking programs to stop would not meet the list above
    stoppers = {(f, fn) for f, _, fn in hits(r"\bos\.kill(pg)?\(|\bkillall\b|\bpkill\b|\btaskkill\b|\.terminate\(\)|\.kill\(\)|SIGTERM|SIGKILL")}
    unchecked = []
    for f, fn in sorted(stoppers, key=str):
        body = "\n".join(code for code, owner in code_lines(ROOT / f).values() if owner == fn)
        if f in SHARED or re.search(r"\bholds_window\(", body):
            continue
        unchecked.append(f"{f}:{fn}")
    assert unchecked == [], f"stops programs without asking room_link.holds_window: {unchecked}"


# ---- the page: nothing switches while an answer is out ----

def _close(text, start):
    """Index just past the brace that closes the one opened at text[start] (skips strings, regular
    expressions and comments)."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "\"'`":
            i += 1
            while text[i] != c:
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("//", i):
            i = text.index("\n", i)
        elif c == "/" and re.search(r"(^|[(,=:\[!&|?{};]|return)\s*$", text[max(0, i - 8):i]):
            i, cls = i + 1, False                  # a regular expression: to its closing / outside [...]
            while cls or text[i] != "/":
                cls = (cls or text[i] == "[") and text[i] != "]"
                i += 2 if text[i] == "\\" else 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced braces in page.html")


SCRIPT = PAGE[PAGE.index("<script>"):PAGE.rindex("</script>")]
ENTRY = re.compile(r"^(?:async )?function (\w+)\([^)]*\)\s*\{"                       # a top-level function
                   r"|((?:[\w$]+|\$\([^)]*\))\.on\w+)\s*=\s*function\s*\([^)]*\)\s*\{"   # a handler, at any depth
                   r"|addEventListener\(\s*[\"'](\w+)[\"']\s*,\s*function\s*\([^)]*\)\s*\{", re.M)
# changing who answers, which conversation is shown, or the conversation on the server
SWITCH = re.compile(r"""\b(MEMBER|BACKEND)\s*=[^=]|\bsetPick\(|api\(\s*"/api/(talks/(new|switch|delete|rename|account|online|to-room)|chat|room/(send|model))\b""")
# helpers only called from entries that check (or with the server's own answer)
NOT_AN_ENTRY = {"busyNow", "setBackend", "loadConv", "setPick", "takeConv"}


def page_entries():
    """[(name, own body)]: each top-level function and each event handler, without the handlers nested in it
    (those are entries of their own: they run later, when the state may have changed)."""
    found = []
    for m in ENTRY.finditer(SCRIPT):
        start = SCRIPT.index("{", m.end() - 1)
        found.append((m.group(1) or m.group(2) or "on " + m.group(3), m.start(), _close(SCRIPT, start)))
    out = []
    for name, a, b in found:
        inner = [(x, y) for _, x, y in found if a < x and y <= b]
        body = "".join(SCRIPT[i] for i in range(a, b) if not any(x <= i < y for x, y in inner))
        out.append((f"{name}@{SCRIPT[:a].count(chr(10)) + 1}", body))
    return out


def test_every_switch_waits_while_an_answer_is_out():
    # switching the account, model, member or conversation (or sending again) while a chat or a send to the
    # room is out put the answer in the wrong place; every entry that does it asks busyNow first
    entries = page_entries()
    assert any(n.startswith("send@") for n, _ in entries) and len(entries) > 30   # the scan sees the page
    unguarded = [n for n, body in entries if n.split("@")[0] not in NOT_AN_ENTRY
                 and SWITCH.search(body) and "busyNow()" not in body]
    assert not unguarded, f"switches or sends without busyNow(): {unguarded}"


def test_busy_covers_both_kinds_of_answer():
    body = dict((n.split("@")[0], b) for n, b in page_entries())["busyNow"]
    assert "BUSY" in body and "INFLIGHT" in body


# ---- writing the settings ----

WRITE = r"""\.write_text\(|\.write_bytes\(|\bopen\([^)]*["'][wx]b?\+?["']|\.open\(\s*["'][wx]|os\.replace\(|os\.rename\(|json\.dump\(|os\.open\("""
SETTINGS = r"settings_path\(|settings\.json|SAMPLEPICK_CONFIG|local\.env"


def test_settings_are_written_only_by_write_settings():
    # a rewrite that loosened a 0600 file or left no backup was fixed in one writer; every writer goes through it
    bad = []
    for path in PROGRAM:
        if path.name in SHARED:
            continue
        lines = code_lines(path)
        for fn in {owner for _, owner in lines.values() if owner}:
            body = "\n".join(code for code, owner in lines.values() if owner == fn)
            if re.search(SETTINGS, body) and re.search(WRITE, body) and fn not in ("write_settings", "_write_like"):
                bad.append(f"{path.name}:{fn}")
    assert not bad, f"writes the settings file without server.write_settings (backup, same permissions): {bad}"


def test_write_settings_keeps_permissions_and_a_backup(tmp_path):
    import server
    cfg = tmp_path / "settings.json"
    cfg.write_text('{"a": 1}')
    cfg.chmod(0o600)
    server.write_settings(cfg, {"a": 2}, cfg.read_text(), cfg.stat().st_mode & 0o777)
    server.write_settings(cfg, {"a": 3}, cfg.read_text(), cfg.stat().st_mode & 0o777)
    assert [(p.name, p.stat().st_mode & 0o777) for p in sorted(tmp_path.iterdir())] == \
        [("settings.json", 0o600), ("settings.json.bak", 0o600), ("settings.json.bak1", 0o600)]
    assert (tmp_path / "settings.json.bak").read_text() == '{"a": 1}' and '"a": 3' in cfg.read_text()


SOURCES = ("none", "variable", "settings", "rooms")


@pytest.mark.parametrize("alias", ["none", "other", "same"])
@pytest.mark.parametrize("claude", [(s, o) for s in SOURCES for o in ("absent", "listed", "elsewhere")])
@pytest.mark.parametrize("codex", [(s, o) for s in SOURCES for o in ("absent", "listed", "elsewhere")])
def test_rewriting_older_settings_loses_no_account_or_name(tmp_path, monkeypatch, claude, codex, alias):
    """Every source of accounts for each vendor (none, a SAMPLEPICK_*_HOMES variable, the settings' own list,
    the rooms tool's list), with the old second-login field absent, on a folder in that list, or elsewhere:
    every account and every name (the old <vendor>-alt, an alias of the user's pointing at it) seen before the
    rewrite still reaches the same folder of the same vendor after it, and at the next start too (when a
    variable given for one start is gone). A saved alias may be named what the rewrite would name the old
    folder ("team" for Claude, then "codex-team" for Codex) and point at the other vendor's old account or
    its own."""
    import server
    cfg, rooms, data = tmp_path / "settings.json", {}, {"backend_aliases": {}}
    for vendor, (source, old) in (("claude", claude), ("codex", codex)):
        f = lambda n: str(tmp_path / vendor / n)
        mate = "team" if vendor == "claude" else "studio"
        listed = f"{vendor[:2]}1={f('one')}:{mate}={f(mate)}"   # the old folder elsewhere is .team: either name taken
        if source == "variable":
            monkeypatch.setenv(f"SAMPLEPICK_{vendor.upper()}_HOMES", listed)
        elif source == "settings":
            data[f"{vendor}_homes"] = listed
        elif source == "rooms":
            rooms[f"ROOMS_{vendor.upper()}_HOMES"] = listed
        if old != "absent":
            data[server._OLD_SECOND[vendor]] = f(mate) if old == "listed" else str(tmp_path / "w" / vendor / ".team")
            data["backend_aliases"][f"my-{vendor}"] = f"{vendor}-alt"
    if alias != "none":
        data["backend_aliases"].update({"team": "codex-alt", "codex-team": "claude-alt"} if alias == "other" else
                                       {"team": "claude-alt", "codex-team": "codex-alt"})
    data["extra_codex_homes"] = {"spare": str(tmp_path / "spare")}
    monkeypatch.setattr(server.room_link, "rooms_env", lambda: rooms)
    cfg.write_text(__import__("json").dumps(data))

    def where(name):
        key = server.backend_name(name)
        acc = server.account(key)
        return acc["vendor"], os.path.realpath(acc["home"])

    before = {n: where(n) for n in [*server.homes()[0], *server.homes()[1]]}
    kept = {}
    for vendor, key in server._OLD_SECOND.items():
        if key in data:
            home = server.accounts.claude_home if vendor == "claude" else server.accounts.codex_home
            names = [n for n, v in data["backend_aliases"].items() if v == f"{vendor}-alt"] + [f"{vendor}-alt"]
            kept.update({n: (vendor, os.path.realpath(home(data[key]))) for n in names if n not in before})
    assert server.migrate_settings() is bool(kept)
    after = {**before, **kept}
    assert {n: where(n) for n in after} == after
    for vendor in ("claude", "codex"):
        monkeypatch.delenv(f"SAMPLEPICK_{vendor.upper()}_HOMES", raising=False)
    assert {n: where(n) for n in kept} == kept
    assert server.account_warnings() == []


# ---- the page: who answers is picked with three buttons (the same as highflowlab's agent window) ----

PICKERS = ("acct-btn", "model-btn", "member-btn")


def test_one_button_each_for_account_model_and_member():
    # one button per account side by side was replaced by an account button whose menu lists them; nothing on
    # the page may make a button for each account (or each model, or each member) again: those go in the menus
    for pid in PICKERS:
        assert len(re.findall(rf'id="{pid}"', PAGE)) == 1, f"#{pid} should be on the page once"
    loops = re.compile(r"\b(ACCOUNTS|\w*\.models|\w*\.members|ROOM\.members)\)?\.(forEach|map)\(\s*function\s*\([^)]*\)\s*\{")
    bad = []
    for m in loops.finditer(SCRIPT):
        body = SCRIPT[m.end() - 1:_close(SCRIPT, m.end() - 1)]
        if re.search(r"""mk\(\s*["']button["']|createElement\(\s*["']button["']|<button""", body):
            bad.append(f"page.html:{PAGE[:PAGE.index(SCRIPT)].count(chr(10)) + SCRIPT[:m.start()].count(chr(10)) + 1}")
    assert not bad, f"a button made for each account / model / member (list them in the picker's menu): {bad}"


def test_pickers_open_their_menus_and_wait_while_an_answer_is_out():
    handlers = dict((n.split("@")[0], b) for n, b in page_entries())
    for pid in PICKERS:
        body = handlers.get(f'$("{pid}").onclick')
        assert body, f"#{pid} has no click handler"
        assert "busyNow()" in body and "openPopupMenu(" in body, f"#{pid} should check busyNow and open a menu"


def test_the_picker_table_lists_every_button():
    table = (ROOT / "docs" / "pickers.md").read_text(encoding="utf-8")
    for word in ("Account button", "Model button", "Member button"):
        assert word in table, f"docs/pickers.md does not describe the {word}"


def test_the_picker_table_is_the_same_in_highflowlab():
    tools = _highflowlab_tools()
    if tools is None:
        pytest.skip("no highflowlab checkout on this computer")
    theirs = tools.parent / "docs" / "pickers.md"
    assert theirs.is_file(), f"{theirs} is missing: the two tools share one table"
    assert theirs.read_text(encoding="utf-8") == (ROOT / "docs" / "pickers.md").read_text(encoding="utf-8"), \
        "docs/pickers.md differs from highflowlab's: the two pages follow one table, change both"


# ---- the page: which model an account answers with is said in one place ----

def _entry(name):
    return next(b for n, b in page_entries() if n.split("@")[0] == name)


def test_one_function_says_which_model_an_account_uses():
    # the account menu said one model, the model button another and the chat sent a third: each read its own
    # variable. modelOf is the only reader of what was picked and of the conversation's model; everything
    # that shows or sends an account's model asks it
    assert not re.search(r"\bMODEL\b", SCRIPT), "a page-wide MODEL is back: ask modelOf(key)"
    owners = {"modelOf": _entry("modelOf"), "setPick": _entry("setPick")}
    rest = SCRIPT
    for body in owners.values():
        rest = rest.replace(body, "")
    rest = re.sub(r"var PICKS = .*", "", rest)
    assert not re.search(r"\bPICKS\b", rest), "the picked models are read outside modelOf / setPick"
    assert not re.search(r"\bAGENT\.model\b", rest.replace(owners["modelOf"], "")), \
        "the conversation's model is read outside modelOf"
    assert not re.search(r"modelLabel\([^,]+,\s*[\w.]*\.default\)", SCRIPT), "an account's model shown as its default"
    sent = re.findall(r"""api\(\s*"[^"]+",\s*\{[^}]*\bmodel:\s*([^,}]+)""", SCRIPT)
    assert len(sent) >= 4, sent
    bad = [v for v in sent if not re.match(r"\s*((cur \? )?modelOf\(|m\.id\b)", v)]
    assert not bad, f"a request carries a model not from modelOf (or the one just picked in the menu): {bad}"
    for name, word in (("setBackend", "modelOf("), ('$("acct-btn").onclick', "modelOf(a.key)")):
        assert word in _entry(name), f"{name} does not show the model modelOf gives"


# ---- the page: who answers changes only once the switch is settled ----

STATE = re.compile(r"\b(MEMBER|BACKEND|AGENT)\s*=[^=]|\b(setBackend|setPick|loadConv|takeConv)\(|MEMBER_SET\[[^\]]*\]\s*=")
ASYNC = re.compile(r"\b(api|confirmBox|inputBox|loadAgents|saveNotes)\(")
THEN = re.compile(r"\.then\(\s*function\s*\((\w*)\)\s*\{")


def _without_nested_functions(body):
    """body (starting at its own brace) without the functions written inside it."""
    out, i = [], 1
    for m in re.finditer(r"function\s*\w*\s*\([^)]*\)\s*\{", body[1:]):
        a = m.start() + 1
        if a < i:
            continue
        out.append(body[i:a])
        i = _close(body, m.end())
    return "".join(out) + body[i:]


def test_who_answers_changes_only_after_it_is_confirmed_and_done():
    # the member was cleared before the "switch vendor?" box: cancelling left the button on one member and the
    # next message going to another. Before the first question or request, an entry may change who answers only
    # on a path that ends there (return); after a request, only once its answer was checked for an error
    early = []
    for name, body in page_entries():
        if name.split("@")[0] in NOT_AN_ENTRY or not ASYNC.search(body):
            continue
        before = body[:ASYNC.search(body).start()]
        for stmt in re.split(r"[;{}]\s*\n|\n", before):
            line = before[before.index(stmt):].split("\n")[0] if stmt.strip() else ""
            if STATE.search(stmt) and "return" not in line:
                early.append(f"{name}: {stmt.strip()}")
    assert not early, f"who answers changes before it is asked or done: {early}"
    unchecked = []
    for m in THEN.finditer(SCRIPT):
        start = m.end() - 1
        body = SCRIPT[start:_close(SCRIPT, start)]
        own = _without_nested_functions(body)   # nested callbacks and handlers are checked on their own
        hit = STATE.search(own)
        if hit and not (m.group(1) and re.search(rf"\b{m.group(1)}\.error\b", own[:hit.start()])):
            unchecked.append(SCRIPT[m.start():m.start() + 60])
    assert not unchecked, f"who answers changes in an answer not checked for an error: {unchecked}"


def test_the_conversation_from_the_server_is_taken_in_one_place():
    # a change applied to the conversation but not to the list (or the room state) showed the old account when
    # the list was opened again; takeConv takes in all of it, loadConv a whole conversation, and the poll only
    # what the room says now
    setters = sorted({n.split("@")[0] for n, b in page_entries() if re.search(r"\bAGENT\s*=[^=]", b)})
    assert setters == ["loadConv", "pollRoom", "takeConv"], setters
    body = _entry("takeConv")
    for word in ("AGENT =", "setPick(", "setBackend(", "refreshTalks("):
        assert word in body, f"takeConv does not do {word}"


def test_each_entry_asks_busy_before_it_opens_or_changes_anything():
    # a menu or a box that opens while an answer is out lets a switch be picked and only refused after
    late = []
    first = re.compile(ASYNC.pattern + "|" + STATE.pattern + r"|\bopenPopupMenu\(")   # pickAccount / callToRoom ask themselves
    picker = re.compile(r"""openPopupMenu\(\$\("(acct|model|member|conv)-btn"\)|\b(pickAccount|callToRoom)\(""")
    for name, body in page_entries():
        body = body[body.index("{"):]                       # without the function's own name
        if name.split("@")[0] in NOT_AN_ENTRY or not (SWITCH.search(body) or picker.search(body)):
            continue
        hit, busy = first.search(body), body.find("busyNow()")
        if hit and not 0 <= busy < hit.start():
            late.append(f"{name}: {body[hit.start():hit.start() + 40]}")
    assert not late, f"opens or changes something before asking busyNow: {late}"


# ---- the rooms tool: a step that failed is never reported as done ----

def test_room_commands_are_run_in_one_place_that_checks_how_they_ended():
    runs = [h for h in hits(r"\bsubprocess\.(run|Popen|call|check_output)\(|os\.system\(", [ROOT / "room_link.py"])]
    assert [fn for _, _, fn in runs] == ["_room"], runs
    body = "\n".join(code for code, fn in code_lines(ROOT / "room_link.py").values() if fn == "_room")
    assert re.search(r"if r\.returncode:\s*\n\s*raise RoomError", body), "_room does not raise when the command fails"


def test_a_failed_room_step_is_not_swallowed():
    # adopting again and then putting it back off: a failed second step was reported as success. A room step
    # that fails either raises or comes back as a warning the page shows; only deleting a conversation goes on
    # regardless
    tree = ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))
    swallowed = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name == "leave_room":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Try) and "room_link." in ast.unparse(node.body):
                for h in node.handlers:
                    if not any(isinstance(x, ast.Raise) or isinstance(x, ast.Return) and "warning=" in ast.unparse(x)
                               for x in ast.walk(h)):
                        swallowed.append(f"{fn.name}:{h.lineno}")
    assert not swallowed, f"a failed room step is dropped: {swallowed}"


def test_a_saved_change_is_not_reported_as_a_failure():
    # the new account was saved and adopted, then putting it back off failed and came back as an error: the page
    # kept the old account on its button until a reload. Once a function has saved a conversation, what fails
    # after it comes back with the conversation as a warning, not as an error
    late = []
    for fn in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))):
        if not isinstance(fn, ast.FunctionDef):
            continue
        saved = False
        for stmt in fn.body:   # in order: once the change is saved (a save on the function's own path) ...
            if saved:
                late += [f"{fn.name}:{n.lineno}" for n in ast.walk(stmt) if isinstance(n, ast.Raise)]
            if isinstance(stmt, ast.Expr) and ast.unparse(stmt.value).startswith("sp.save_conv("):
                saved = True
    assert not late, f"an error after the conversation was saved: {late}"
    # and the page takes such an answer like a success: takeConv first, the warning after
    for m in re.finditer(r'api\("/api/talks/account"', SCRIPT):
        start = SCRIPT.index("function (r)", m.end())
        body = SCRIPT[start:_close(SCRIPT, SCRIPT.index("{", start))]
        err = re.search(r"if \(r\.error\) \{([^}]*)\}", body)
        assert err and "takeConv" not in err.group(1) and "warning" not in err.group(1), body[:200]
        assert "takeConv(r)" in body and "r.warning" in body and body.index("takeConv(r)") < body.index("r.warning"), \
            f"an answer with a warning is not taken through takeConv: {body[:200]}"


def test_only_a_member_known_to_be_offline_is_moved_or_adopted_again():
    # online / offline / unknown: the rooms server not answering is unknown, and change_account refuses then
    body = ast.unparse(next(f for f in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8")))
                            if isinstance(f, ast.FunctionDef) and f.name == "change_account"))
    refuse = body.find("get('on') is None")
    assert refuse > 0, "change_account does not refuse when it cannot tell whether the member is online"
    for step in ("room_link.move_out(", "room_link.adopt(", "room_link.set_account(", "room_link.set_online("):
        assert body.find(step) > refuse, f"{step} can run before the unknown case is refused"
