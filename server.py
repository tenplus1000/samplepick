"""Local page for samplepick: chat with a picking agent, a numbered list you can play, check and save.

  python3 server.py [--port 8772]      # then open http://127.0.0.1:8772/

Binds 127.0.0.1 only. The conversations live in data/talks/; each model call is stateless (the whole
transcript goes in the prompt) so the claude and codex backends behave the same. The agent has no tools:
it answers with a JSON object and this program carries out its actions through samplepick.py.
"""
import argparse
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import accounts
import codex_run
import config
import platforms
import room_bridge
import room_link
import samplepick as sp

PROMPT = config.asset("prompt.md")
TIMEOUT = 180
MAX_EXTRA_ROUNDS = 3  # look -> ask -> reply is common
LOCK = __import__("threading").Lock()
ROOM_LOCK = __import__("threading").Lock()   # short reads and writes of a conversation's messages: never held
                                             # during a model call


class ChatError(Exception):
    pass


def data_dir() -> Path:
    sp.DATA.mkdir(parents=True, exist_ok=True)
    return sp.DATA


# ---- talk state: the current conversation (data/talks/<id>.json, kept by samplepick) ----

def load_talk() -> dict:
    c = sp.current_conv()
    return {"id": c["id"], "title": c["title"], "renamed": c.get("renamed", False),
            "messages": c["messages"], "backend": backend_name(c["backend"]), "model": c.get("model") or "",
            "agent": c.get("agent")}


def save_talk(d: dict, new: list) -> tuple[list, int]:
    """Add the new messages to the conversation as it is now and write backend/model/title back (room replies
    may have come in meanwhile, so the messages are appended, not overwritten); its numbered list is only ever
    changed by samplepick. Returns (the messages as saved, where the new ones start)."""
    with ROOM_LOCK:
        c = sp.load_conv(d["id"])
        if c is None:
            return d["messages"], len(d["messages"]) - len(new)
        start = len(c["messages"])
        c["messages"].extend(new)
        c["backend"], c["model"] = d["backend"], d.get("model") or ""
        if d.get("title") is not None:
            c["title"] = d["title"]
        sp.save_conv(c)
        return c["messages"], start


def convs_state() -> dict:
    return {"current": sp.current_conv()["id"], "talks": sp.list_convs()}


def log_call(backend, seconds, prompt_chars, reply_chars, ok):
    with (data_dir() / "calls.jsonl").open("a") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "backend": backend,
                            "seconds": round(seconds, 1), "prompt_chars": prompt_chars,
                            "reply_chars": reply_chars, "ok": ok}) + "\n")


# ---- backends ----

def transcript(messages: list[dict]) -> str:
    out, last_user = [], None
    for m in messages:
        if m["role"] in ("error", "judge", "look", "note", "block"):  # display only
            continue
        if m["role"] == "assistant":
            out.append("[ASSISTANT]\n" + (m.get("raw") or m["text"]))
        else:
            out.append("[USER]\n" + m["text"])
            if m["role"] == "user":
                last_user = len(out) - 1
    # the folders as they are now ride on the latest user message, for the model only (never stored)
    if last_user is not None:
        out[last_user] += "\n[folders]\n" + sp.folders_summary()
        out[last_user] += "\n[notes]\n" + (sp.get_notes().strip() or "(no notes yet)")
        nb = len(sp.blocked())
        if nb:
            out[last_user] += f"\n[blocked] {nb} samples"
    return "\n\n".join(out) + "\n\n[ASSISTANT]\n"


# The backends run outside the user's own setup: no hooks (each call would register a session with the
# user's tools), no global CLAUDE.md / AGENTS.md, from an empty folder outside the home directory.
AGENT_CWD = Path(tempfile.gettempdir()) / "samplepick-agent"


# ---- accounts: Claude config folders and Codex homes from the user's own settings (accounts.py reads them) ----

def _parse_homes(value) -> dict:
    """'name=folder' entries separated like PATH (as the rooms tool's ROOMS_*_HOMES; ";" on Windows), or a
    {name: folder} mapping; an empty folder is the program's own default login."""
    if isinstance(value, dict):
        return {str(k): str(v or "") for k, v in value.items()}
    return accounts.parse_homes(str(value or ""))


def _vendor_homes(vendor: str) -> dict:
    """{account name: folder} for one vendor, from the first of: SAMPLEPICK_<VENDOR>_HOMES, the settings'
    <vendor>_homes, the rooms tool's ROOMS_<VENDOR>_HOMES (same names as the room uses), or the program's own
    default login named after the vendor (SAMPLEPICK_CLAUDE_CONFIG_DIR / SAMPLEPICK_CODEX_HOME pick its folder);
    then the settings' extra_<vendor>_homes, added after whichever list that is (a name already in it keeps it)."""
    homes_ = next((h for h in map(_parse_homes, _homes_sources(vendor)) if h),
                  {vendor: os.environ.get(_DEFAULT_ENV[vendor], "")})
    return {**homes_, **{k: v for k, v in _extra_homes(vendor).items() if k not in homes_}}


def _extra_homes(vendor: str, data: dict | None = None) -> dict:
    data = config.settings() if data is None else data
    return _parse_homes(data.get(f"extra_{vendor}_homes"))


_DEFAULT_ENV = {"claude": "SAMPLEPICK_CLAUDE_CONFIG_DIR", "codex": "SAMPLEPICK_CODEX_HOME"}
_OLD_SECOND = {"claude": "alt_claude_config_dir", "codex": "alt_codex_home"}


def _homes_sources(vendor: str, data: dict | None = None) -> tuple:
    up = vendor.upper()
    data = config.settings() if data is None else data
    return (os.environ.get(f"SAMPLEPICK_{up}_HOMES"), data.get(f"{vendor}_homes"),
            room_link.rooms_env().get(f"ROOMS_{up}_HOMES"))


def _same_folder(vendor: str, a: str, b: str) -> bool:
    home = accounts.claude_home if vendor == "claude" else accounts.codex_home
    return os.path.realpath(home(a)) == os.path.realpath(home(b))


def _write_like(path: Path, text: str, mode: int) -> None:
    """Write a new file that has `mode` from the moment it exists (a 0600 settings file stays private)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def migrate_settings() -> bool:
    """Older settings named a second login alt_claude_config_dir / alt_codex_home; removed once, at start.
    The accounts keep following where they are set up: when a lasting list is in use for that vendor (the
    settings' own <vendor>_homes, else the rooms tool's ROOMS_<VENDOR>_HOMES), no list is written; an account
    on the same folder (in it or in extra_<vendor>_homes) takes the old name (backend_aliases), and a folder in
    neither goes into extra_<vendor>_homes, which is added after whichever list is in use, so the old account
    stays and accounts added to that list later still show up. A SAMPLEPICK_*_HOMES variable lasts one start,
    so with only that the folder also goes into extra_<vendor>_homes (seen beside the variable's accounts now,
    beside the default login later). Only with no list at all is <vendor>_homes written: the default login
    plus the old folder. A new name comes from the folder (".codex-work" -> "codex-work") clear of every account name in
    use for either vendor. The file is backed up first (settings.json.bak); both keep the old file's
    permissions from the moment they exist. Returns whether the file was rewritten."""
    path = config.settings_path()
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        mode = path.stat().st_mode & 0o777
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not any(k in data for k in _OLD_SECOND.values()):
        return False
    aliases = dict(data.get("backend_aliases") or {})
    # a new name must not take an account name of either vendor, a saved alias (its old conversations
    # would then reach the new account) or an old name the older versions used
    taken = set(_OLD_SECOND) | {f"{v}-alt" for v in _OLD_SECOND} | set(aliases) | {
        n for v in _OLD_SECOND for src in (*_homes_sources(v, data), data.get(f"extra_{v}_homes"))
        for n in _parse_homes(src)}
    for vendor, key in _OLD_SECOND.items():
        folder = str(data.pop(key, "") or "")
        if not folder:
            continue
        env, saved, room = (_parse_homes(v) for v in _homes_sources(vendor, data))
        lasting = saved or room
        homes_ = dict(lasting or {vendor: os.environ.get(_DEFAULT_ENV[vendor], "")})
        extra = _extra_homes(vendor, data)
        name = next((n for n, f in [*homes_.items(), *extra.items()] if _same_folder(vendor, f, folder)), "")
        if not name:
            base = Path(folder.rstrip("/\\")).name.lstrip(".") or vendor
            name = next(n for n in [base, f"{vendor}-{base}"] + [f"{vendor}-{base}-{i}" for i in range(2, 99)]
                        if n not in taken)
            if lasting or env:   # kept without freezing a list: it is added after whichever list is in use
                data[f"extra_{vendor}_homes"] = {**extra, name: folder}
            else:
                data[f"{vendor}_homes"] = {**homes_, name: folder}
        taken.add(name)
        old = vendor + "-alt"     # the name the older versions gave that second account
        aliases = {k: (name if v == old else v) for k, v in aliases.items() if k != name}
        aliases.setdefault(old, name)
    if aliases:
        data["backend_aliases"] = aliases
    write_settings(path, data, text, mode)
    return True


def write_settings(path: Path, data: dict, old_text: str, mode: int) -> None:
    """Replace the settings file: the old text is kept as settings.json.bak (.bak1, .bak2 ... when there is
    one already), and the new file and the backup both have the old file's permissions from the start."""
    backup = path.with_name(path.name + ".bak")
    i = 1
    while backup.exists():
        backup, i = path.with_name(f"{path.name}.bak{i}"), i + 1
    _write_like(backup, old_text, mode)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    _write_like(tmp, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode)
    os.replace(tmp, path)


def homes() -> tuple[dict, dict]:
    """({name: claude config folder}, {name: codex home}): the accounts the user set up, none built in.
    A name set for both vendors is not used for either (see account_warnings()): it cannot say which one."""
    claude, codex = _vendor_homes("claude"), _vendor_homes("codex")
    return {k: v for k, v in claude.items() if k not in codex}, {k: v for k, v in codex.items() if k not in claude}


def account_warnings() -> list[str]:
    claude, codex = _vendor_homes("claude"), _vendor_homes("codex")
    return [_tr(f"Both Claude and Codex have an account named \"{k}\", so neither is used: rename one of them "
                "in the settings (claude_homes / codex_homes / extra_claude_homes / extra_codex_homes).",
                f"Claude 和 Codex 都有叫「{k}」的帳號，兩個都不能用：請在設定（claude_homes／codex_homes／extra_claude_homes／extra_codex_homes）把其中一個改名。")
            for k in codex if k in claude] + \
        [_tr(f"The Codex account \"{k}\" keeps its login in the system keyring, which the page cannot use: set "
             "cli_auth_credentials_store = \"file\" in its config.toml and log in again.",
             f"Codex 帳號「{k}」的登入存在系統鑰匙圈，頁面用不到：在它的 config.toml 設 "
             "cli_auth_credentials_store = \"file\"，再登入一次。")
         for k, folder in codex.items() if k not in claude and not accounts.codex_signed_in(accounts.codex_home(folder))
         and accounts.codex_keyring(accounts.codex_home(folder))] + \
        [_tr(f"{v} is no longer read: name every account in SAMPLEPICK_{v.split('_')[2]}_HOMES (\"name=folder:name=folder\").",
             f"{v} 已經不讀了：請把每個帳號寫進 SAMPLEPICK_{v.split('_')[2]}_HOMES（「名字=資料夾:名字=資料夾」）。")
         for v in ("SAMPLEPICK_ALT_CLAUDE_CONFIG_DIR", "SAMPLEPICK_ALT_CODEX_HOME") if os.environ.get(v)]


def account_list() -> list[dict]:
    """Every configured account; the page shows only the signed-in ones (ok)."""
    return accounts.accounts(*homes(), codex_ok=lambda h: _has_codex())


def account(key: str) -> dict:
    """{key, vendor, folder, home}: folder is what the settings say ('' = default), home the real path."""
    claude, codex = homes()
    if key in claude:
        return {"key": key, "vendor": "claude", "folder": claude[key], "home": accounts.claude_home(claude[key])}
    if key in codex:
        return {"key": key, "vendor": "codex", "folder": codex[key], "home": accounts.codex_home(codex[key])}
    raise ChatError(" ".join(account_warnings()) or f"no such account: {key} (set claude_homes / codex_homes)")


def backend_name(name: str = "") -> str:
    """The account to use for a saved name: itself, its alias (settings backend_aliases), else the first account
    of the same vendor (a name from older settings starts with it), else the first account."""
    claude, codex = homes()
    for n in (name, config.settings().get("backend_aliases", {}).get(name) or ""):
        if n in claude or n in codex:
            return n
    for vendor, homes_ in (("codex", codex), ("claude", claude)):
        if name.startswith(vendor) and homes_:
            return next(iter(homes_))
    return next(iter(claude or codex), "")   # "" when no account can be used: only using one fails


def vendor_of(key: str) -> str:
    return "codex" if backend_name(key) in homes()[1] else "claude"


def first_account(vendor: str) -> str:
    return next(iter(homes()[0 if vendor == "claude" else 1]), "")


def claude_env(key: str = "") -> dict:
    """The environment for one Claude login: CLAUDE_CONFIG_DIR is its folder (unset for claude's own default)."""
    # also drop a parent Claude Code session's variables (CLAUDECODE, CLAUDE_CODE_*): with them the child
    # rides on that session's login instead of the one chosen here
    env = {k: v for k, v in os.environ.items()
           if k != "CLAUDE_CONFIG_DIR" and k != "CLAUDECODE" and not k.startswith("CLAUDE_CODE_") and k != "CLAUDE_PID"}
    folder = account(key or first_account("claude"))["folder"]
    if folder:
        env["CLAUDE_CONFIG_DIR"] = str(Path(folder).expanduser())
    return env


def _claude_command() -> str:
    """claude from PATH, else from where its installer or Homebrew/npm put it (a launcher's PATH is short)."""
    found = platforms.find_bin("claude")
    if not found:
        raise ChatError("claude: the `claude` command was not found (install Claude Code, or use the codex backend)")
    return found


def run_claude(prompt: str, key: str = "", model: str = "") -> str:
    cwd = AGENT_CWD
    cwd.mkdir(exist_ok=True)
    claude = _claude_command()
    r = subprocess.run([claude, "-p", "--output-format", "json", "--system-prompt", PROMPT.read_text(),
                        "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
                        "--setting-sources", "project", "--settings", '{"disableAllHooks": true}',
                        "--tools", ""] + (["--model", model] if model else []),
                       input=prompt, capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd,
                       env=platforms.with_bin_dir(claude_env(key), claude))
    try:
        body = json.loads(r.stdout)
    except ValueError:
        raise ChatError("claude: " + (r.stderr or r.stdout)[-300:])
    if r.returncode or body.get("is_error"):
        raise ChatError("claude: " + str(body.get("result") or r.stderr)[-300:])
    return body.get("result") or ""


def _has_codex() -> bool:
    try:
        return bool(_codex_command())
    except ChatError:
        return False


def _codex_command() -> str:
    configured = config.settings().get("codex_command")
    name = configured or "codex"      # on Windows, which() finds codex.exe / codex.cmd itself
    f = shutil.which(name) or platforms.find_bin(name)
    if f:
        return f
    raise ChatError("codex: the `codex` command was not found")


# codex_run (shared with highflowlab) keeps the user's AGENTS.md, hooks, history and config away from the
# model and switches every tool off: in a bwrap jail where bubblewrap is installed, elsewhere (macOS, Linux
# without it) in a private CODEX_HOME and an empty folder under Codex's own read-only sandbox.
def codex_home(key: str = "") -> Path:
    return account(key or first_account("codex"))["home"]


def codex_text(stdout: str) -> str:
    """The last agent message of a `codex exec --json` run ('' if none)."""
    for ln in reversed((stdout or "").splitlines()):
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        item = e.get("item") or {}
        if e.get("type") == "item.completed" and item.get("type") == "agent_message" and item.get("text"):
            return item["text"]
    return ""


def run_codex(prompt: str, key: str = "", model: str = "") -> str:
    text = ("[SYSTEM]\n" + PROMPT.read_text() +
            "\n\nDo not inspect local files, run commands, or describe your process. Reply with only the JSON object.\n\n" + prompt)
    r = codex_run.run(_codex_command(), codex_home(key), text, TIMEOUT, model=model)
    out = codex_text(r.stdout)
    if out:
        return out
    raise ChatError("codex: " + ((r.stderr or "").strip()[-300:] or "no text came back"))


RUNNER = None  # tests: a function (backend, prompt) -> reply text


def call_model(backend: str, prompt: str, model: str = "") -> str:
    t0 = time.time()
    try:
        if RUNNER:
            out = RUNNER(backend, prompt)
        elif not backend_name(backend):
            account("")   # no usable account: says why (e.g. one name set for both vendors)
        elif vendor_of(backend) == "codex":
            out = run_codex(prompt, backend_name(backend), model)
        else:
            out = run_claude(prompt, backend_name(backend), model)
    except subprocess.TimeoutExpired:
        log_call(backend, time.time() - t0, len(prompt), 0, False)
        raise ChatError(f"{backend} timed out ({TIMEOUT} s)")
    except ChatError:
        log_call(backend, time.time() - t0, len(prompt), 0, False)
        raise
    log_call(backend, time.time() - t0, len(prompt), len(out), True)
    return out


def parse_reply(text: str) -> dict | None:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    for cand in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t else ""):
        try:
            d = json.loads(cand)
            if isinstance(d, dict) and isinstance(d.get("reply", ""), str):
                d.setdefault("reply", "")
                if not isinstance(d.get("actions"), list):
                    d["actions"] = []
                return d
        except ValueError:
            pass
    return None


def get_reply(backend: str, messages: list[dict], model: str = "") -> tuple[dict, str]:
    prompt = transcript(messages)
    raw = call_model(backend, prompt, model)
    d = parse_reply(raw)
    if d is None:
        raw = call_model(backend, model=model, prompt=prompt + "\n[USER]\n(Your last reply was not JSON. Reply with a single JSON object {\"reply\":…, \"actions\":[…]} and nothing else.)\n\n[ASSISTANT]\n")
        d = parse_reply(raw)
    if d is None:
        raise ChatError("The model's reply was not JSON, and a retry failed too.")
    return d, raw


# ---- a conversation called into the room: a real CLI session that works the CLI itself ----
# Out of the room each call is stateless (above). "Call to the room" opens the conversation as a real
# session (Claude: claude -p --session-id; Codex: codex exec without --ephemeral) with the room guide and
# the transcript so far, then registers it as a room member (room_link). From then on the room wakes it
# and it runs samplepick.py itself, pinned to its own conversation (SAMPLEPICK_TALK).

ROOM_GUIDE = config.asset("room_guide.md")
SEED_TIMEOUT = 600
WATCH_OTHER = 1800  # how long the page keeps watching for another member's answer (seconds)


def member_cwd() -> str:
    return str(config.HERE)


def cli_command(cid: str) -> str:
    """The samplepick.py command a member uses: bound to this conversation and to this page's data."""
    env = [("SAMPLEPICK_DATA", sp.DATA), ("SAMPLEPICK_ROOT", sp.ROOT)]
    env += [(k, os.environ[k]) for k in ("SAMPLEPICK_CONFIG", "SAMPLEPICK_LIBRARY") if os.environ.get(k)]
    env.append(("SAMPLEPICK_TALK", cid))
    return " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env) + \
        f" {shlex.quote(sys.executable)} {shlex.quote(str(config.HERE / 'samplepick.py'))}"


def guide(c: dict) -> str:
    return (ROOM_GUIDE.read_text().replace("@CMD@", cli_command(c["id"])).replace("@TALK@", c["id"])
            .replace("@TITLE@", c["title"]).replace("@DATA@", str(sp.DATA)).replace("@ROOT@", str(sp.ROOT)))


def guide_file(c: dict) -> Path:
    f = data_dir() / "room" / f"guide-{c['id']}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(guide(c) + "\n\n## How to pick (the page's own instructions; use the commands above instead of its JSON)\n\n"
                 + PROMPT.read_text())
    return f


def _codex_env(home: Path) -> dict:
    codex = _codex_command()
    env = platforms.with_bin_dir(dict(os.environ, CODEX_HOME=str(home), ROOMS_DISPATCHED="1"), codex)
    return platforms.with_bin_dir(env, os.path.realpath(codex))


def session_turn(ag: dict, text: str, new: bool = False) -> str:
    """One turn of the conversation's real CLI session, run by this tool (only while it is not in a room).
    new: start it (Claude gets the id from ag, Codex gives one back and it is stored in ag). Returns the reply."""
    acct = account(ag["account"])
    if acct["vendor"] == "claude":
        claude = _claude_command()
        env = dict(platforms.with_bin_dir(claude_env(acct["key"]), claude), ROOMS_DISPATCHED="1")
        cmd = [claude, "-p", "--output-format", "json", "--permission-mode", "auto",
               *(["--session-id"] if new else ["--resume"]), ag["id"], *(["--model", ag["model"]] if ag.get("model") else [])]
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=SEED_TIMEOUT, cwd=ag["cwd"], env=env)
        try:
            body = json.loads(r.stdout)
        except ValueError:
            raise ChatError("claude: " + (r.stderr or r.stdout)[-300:])
        if r.returncode or body.get("is_error"):
            raise ChatError("claude: " + str(body.get("result") or r.stderr)[-300:])
        return body.get("result") or ""
    head = [_codex_command(), "exec"] + ([] if new else ["resume", ag["id"]])
    cmd = head + ["--json", "--skip-git-repo-check", *(["-s", "read-only"] if new else []),
                  *(["-m", ag["model"]] if ag.get("model") else []), "-"]
    r = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=SEED_TIMEOUT, cwd=ag["cwd"],
                       env=_codex_env(acct["home"]))
    if new:
        for ln in (r.stdout or "").splitlines():
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if e.get("type") == "thread.started" and e.get("thread_id"):
                ag["id"] = e["thread_id"]
                break
        if not ag.get("id"):
            raise ChatError("codex: no conversation id came back: " + ((r.stderr or "").strip()[-300:]))
    out = codex_text(r.stdout)
    if r.returncode and not out:
        raise ChatError("codex: " + ((r.stderr or "").strip()[-300:] or "the turn failed"))
    return out


def seed(c: dict, key: str, model: str) -> dict:
    """Open the conversation as a real session: the guide, then the transcript so far."""
    ag = {"vendor": vendor_of(key), "account": backend_name(key), "model": model or "", "cwd": member_cwd(),
          "id": str(uuid.uuid4()) if vendor_of(key) == "claude" else ""}
    past = transcript(c["messages"]).rsplit("\n\n[ASSISTANT]\n", 1)[0] if c["messages"] else "(nothing yet)"
    text = (guide(c) + f"\n\nThe page's own instructions for picking are in {guide_file(c)} (under 'How to pick'); "
            "read them when you start working.\n\n## The conversation so far (on the page)\n\n" + past +
            "\n\n---\nDo not run any command now. Reply with one line saying you are ready; from now on you are woken "
            "by messages in the room.")
    session_turn(ag, text, new=True)
    mark_program_conversation(ag["id"], c)
    ag["seen"] = len(c["messages"])
    return ag


def mark_program_conversation(sid: str, c: dict):
    """The session opened here is fed by this tool (the guide, the page's transcript, room messages), not typed
    by the user: list it in the conversation-history index's file of such conversations, when there is one
    (setting program_conversations, default ~/history-search/program-conversations.txt)."""
    path = Path(os.environ.get("SAMPLEPICK_PROGRAM_CONVERSATIONS") or config.settings().get("program_conversations")
                or Path.home() / "history-search" / "program-conversations.txt").expanduser()
    if not sid or not path.is_file():
        return
    try:
        if sid not in path.read_text(encoding="utf-8").split():
            with path.open("a", encoding="utf-8") as f:
                f.write(f"{sid}  # Sample Pick room member for conversation {c['id']}\n")
    except OSError:
        pass


def saved_on_disk(ag: dict) -> bool:
    """Is the session the room would resume really saved under its account? (A CLI can hand back an id
    without saving it, e.g. when the login folder is read-only.) Claude: <home>/projects/*/<id>.jsonl;
    Codex: <home>/sessions/<y>/<m>/<d>/*<id>.jsonl."""
    home = account(ag["account"])["home"]
    found = (home / "projects").glob(f"*/{ag['id']}.jsonl") if ag["vendor"] == "claude" else \
        (home / "sessions").glob(f"*/*/*/*{ag['id']}.jsonl")
    return bool(ag.get("id")) and any(p.is_file() and p.stat().st_size for p in found)


def catch_up(c: dict, ag: dict):
    """Messages said on the page (stateless) since the session last saw the conversation go in first."""
    later = [m for m in c["messages"][ag.get("seen", 0):] if m["role"] in ("user", "assistant", "result")]
    if later:
        try:
            session_turn(ag, "Said on the page while you were out of the room (for context, do not reply to it now; "
                             "reply with one line):\n\n" + transcript(later).rsplit("\n\n[ASSISTANT]\n", 1)[0])
        except ChatError as e:
            if "active writer" in str(e):
                raise ValueError("The rooms server still holds this Codex conversation open from its last time in the "
                                 "room, so what was said on the page since then cannot be passed to it. It was not "
                                 "added to the room; the page conversation is unchanged. Try again in a few minutes.") from e
            raise
    ag["seen"] = len(c["messages"])


def _members() -> dict | None:
    """{session: member} of the room; None when there is no room to ask (then nothing is concluded)."""
    r = room_bridge.room()
    return {m["session"]: m for m in r["members"]} if r else None


def public_agent(ag, members=None) -> dict | None:
    """What the page needs: vendor, account, model, room, name and whether it is on (not marked off)."""
    if not ag:
        return None
    out = {k: ag.get(k) for k in ("vendor", "account", "model", "room", "name")}
    if ag.get("room"):
        members = members if members is not None else _members()
        if members is None:
            out["on"] = None    # the rooms server did not answer
        elif ag.get("id") not in members:   # moved out of the room from somewhere else: back to "not in a room"
            out["room"] = ""
        else:
            out["on"] = not members[ag["id"]]["off"]
    return out


def sync_room(c: dict, members=None) -> bool:
    """Forget the room of a conversation that is no longer in it (someone moved it out). True if changed."""
    ag = c.get("agent")
    if not (ag and ag.get("room")):
        return False
    members = members if members is not None else _members()
    if members is None or ag.get("id") in members:   # no answer, or still there
        return False
    ag["room"] = ""
    c["watch"] = [w for w in c.get("watch", []) if not w.get("own")]
    return True


NAME_RE = re.compile(r"[^\s@,，:：]{1,24}")


def to_room(cid: str, name: str, key: str = "", model=None) -> dict:
    c = sp.load_conv(cid)
    if c is None:
        raise ValueError(f"no such conversation: {cid}")
    r = room_bridge.room()
    if not r:
        raise ValueError("this tool is not attached to a room (or the rooms server is not running)")
    name = (name or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("the member name must be 1-24 characters without spaces, @, commas or colons")
    ag = c.get("agent") or {}
    if ag.get("room") and ag.get("id") in (_members() or {}):
        raise ValueError("it is already in the room")
    if any(m["name"] == name and m["session"] != ag.get("id") for m in r["members"]):
        raise ValueError(f"the room already has a member called {name}")
    if ag or any(m["role"] == "user" for m in c["messages"]):
        # a conversation that has talked goes in with the account and model it last really used (the page's
        # current pick may have changed since without a message being sent); only an empty one takes the pick
        key = backend_name(c.get("backend") or key)
        model = c.get("model") or ""
    else:
        key = backend_name(key or c.get("backend") or "")
        model = c.get("model") or "" if model is None else str(model)
    if ag and ag.get("vendor") != vendor_of(key):
        ag = {}
    if not ag:
        ag = seed(c, key, model)
    else:
        if ag["account"] != key:
            room_link.set_account(ag["vendor"], ag["id"], account(ag["account"])["home"], account(key)["home"])
            ag["account"] = key
        ag["model"] = model
        catch_up(c, ag)
    if not saved_on_disk(ag):
        raise ValueError(f"{ag['vendor']} gave back a conversation id, but the conversation is not saved under "
                         f"{account(ag['account'])['home']}, so the room could not resume it. It was not added to the "
                         "room and the page conversation is unchanged. Check that this account can write its folder.")
    acct = account(ag["account"])
    room_link.adopt(ag["vendor"], ag["id"], r["id"], room_link.account_name(ag["vendor"], acct["home"], acct["key"]),
                    name, ag["cwd"], ag.get("model") or "")
    c = sp.load_conv(cid) or c   # it may have changed while the session was opened
    ag.update(room=r["id"], name=name)
    c["agent"], c["backend"], c["model"] = ag, ag["account"], ag.get("model") or ""
    c["watch"] = [w for w in c.get("watch", []) if not w.get("own")] + [{"name": name, "since": latest_seq(), "own": True}]
    c["messages"].append({"role": "note", "by": "room", "text": f"{name} @ {r['id']}"})
    sp.save_conv(c)
    return c


def latest_seq() -> int:
    rid = room_bridge.room_id()
    try:
        rows = room_bridge._call("GET", f"/api/rooms/{rid}/history", limit=1) if rid else []
    except Exception:
        rows = []
    return int(rows[-1]["seq"]) if rows else 0


def set_online(cid: str, on: bool) -> dict:
    c = sp.load_conv(cid)
    ag = (c or {}).get("agent") or {}
    if not ag.get("room"):
        raise ValueError("it is not in a room")
    # Codex is marked online by the user (that is what makes it a background member); Claude by itself
    room_link.set_online(ag["name"], ag["id"], on, ag["room"] if ag.get("vendor") == "codex" else "")
    return c


def change_account(cid: str, key: str, model=None) -> dict:
    """The account (or model) buttons on a conversation that has a real session. Returns the conversation
    to show: the same one, or a new one when the vendor changed (the two vendors' records do not mix)."""
    c = sp.load_conv(cid)
    if c is None:
        raise ValueError(f"no such conversation: {cid}")
    key = backend_name(key)
    ag = c.get("agent")
    if not ag:
        c["backend"] = key
        if model is not None:
            c["model"] = str(model)
        sp.save_conv(c)
        return c
    members = _members()
    if sync_room(c, members):
        sp.save_conv(c)
    pub = public_agent(ag, members)
    if pub.get("room") and pub.get("on") is None:
        # moving it out, or adopting it again and putting it back off, both need to know where it is: only one
        # known to be offline may leave the room
        raise ValueError(f"cannot tell whether {ag['name']} is online in the room (the rooms server did not answer); "
                         "nothing was changed, try again in a moment")
    if vendor_of(key) != ag["vendor"]:
        if pub.get("room") and pub.get("on"):
            raise ValueError("it is online in the room: take it offline before changing the vendor")
        if pub.get("room"):
            room_link.move_out(ag["name"], ag["id"])
            ag["room"] = ""
            c["watch"] = [w for w in c.get("watch", []) if not w.get("own")]
            sp.save_conv(c)
        fresh = sp.new_conv()
        fresh["backend"], fresh["model"] = key, "" if model is None else str(model)
        sp.save_conv(fresh)
        return fresh
    old = (ag["account"], ag.get("model") or "")
    if key != ag["account"]:
        room_link.set_account(ag["vendor"], ag["id"], account(ag["account"])["home"], account(key)["home"])
        ag["account"] = key
    if model is not None:
        ag["model"] = str(model)
    if pub.get("room") and (ag["account"], ag.get("model") or "") != old:
        # a member: adopt it again with the new account or model (the next turn resumes with them)
        acct = account(ag["account"])
        room_link.adopt(ag["vendor"], ag["id"], ag["room"], room_link.account_name(ag["vendor"], acct["home"], acct["key"]),
                        model=ag.get("model") or "")
    c["backend"], c["model"] = ag["account"], ag.get("model") or ""
    sp.save_conv(c)
    if pub.get("room") and (ag["account"], ag.get("model") or "") != old and pub.get("on") is False:
        # adopting marks it online; it stays off as it was. The change is saved and in effect either way, so a
        # failure here comes back with the conversation as a warning (the page takes the change and shows it)
        try:
            room_link.set_online(ag["name"], ag["id"], False)
        except room_link.RoomError as e:
            return dict(c, warning=f"{ag['name']} now uses {ag['account']} {ag.get('model') or '(account default)'}, "
                                   f"but it could not be taken offline again, so it is online in the room now: {e}")
    return c


def since(messages: list, n) -> dict:
    """The conversation's messages after the page's first n (it counts by position), and the new total; the page
    shows these instead of what it guessed, so a room reply saved meanwhile is neither lost nor shown twice."""
    n = n if isinstance(n, int) and 0 <= n <= len(messages) else None
    return {"since": messages[n:] if n is not None else None, "from": n, "count": len(messages)}


def room_send(cid: str, text: str, name: str = "", selected=(), n=None) -> dict:
    """Send the page's message into the room, to the conversation's own member or to another member."""
    c = sp.load_conv(cid)
    if c is None:
        raise ValueError(f"no such conversation: {cid}")
    ag = c.get("agent") or {}
    own = not name or name == ag.get("name")
    if own:
        if not ag.get("room"):
            raise ValueError("this conversation is not in the room")
        name = ag["name"]
    sel = [int(x) for x in selected if str(x).lstrip("-").isdigit()]
    body = f"〔{_tr('Sample Pick page', '挑 sample 頁面')}〕{text}"
    if sel:
        body += f"\n[ticked: {', '.join(map(str, sel))}]"
    if not own:
        body += (f"\n\nThis is about the Sample Pick conversation {c['id']} (\"{c['title']}\"). How to work on it with "
                 f"the samplepick command: read {guide_file(c)}. Answer in the room.")
    seq = room_bridge.send(name, body, via=_tr("Sample Pick page", "挑 sample 頁面"))
    user = {"role": "user", "text": text + (f"[ticked: {', '.join(map(str, sel))}]" if sel else ""), "to": name}
    c = sp.load_conv(cid) or c
    c["messages"].append(user)
    if not own:
        watches = c.setdefault("watch", [])
        existing = next((w for w in watches if not w.get("own") and w.get("name") == name), None)
        if existing:
            existing["until"] = max(float(existing.get("until", 0)), time.time() + WATCH_OTHER)
            existing["pending"] = int(existing.get("pending", 1)) + 1
        else:
            watches.append({"name": name, "since": seq, "until": time.time() + WATCH_OTHER, "pending": 1})
    if not c.get("renamed") and sum(m["role"] == "user" for m in c["messages"]) == 1 and sp.title_from(text):
        c["title"] = sp.title_from(text)
    sp.save_conv(c)
    return {"seq": seq, "messages": [user], "title": c["title"], "waiting": waiting(c), **since(c["messages"], n)}


def _tr(en: str, tw: str) -> str:
    return tw if config.settings().get("language") == "zh-Hant" else en


def poll(cid: str, n: int) -> dict:
    """Bring in what room members said for this conversation, then return its messages after the first n."""
    c = sp.load_conv(cid)
    if c is None:
        raise ValueError(f"no such conversation: {cid}")
    members = _members() if c.get("agent") else {}
    changed = sync_room(c, members) if c.get("agent") else False
    keep = []
    replies_by_seq = {}
    seen = {int(m["seq"]) for m in c["messages"] if m.get("role") == "assistant" and m.get("seq") is not None}
    for w in c.get("watch", []):
        try:
            got = room_bridge.replies(w["name"], int(w["since"]))
        except Exception:
            got = []
        for r in got:
            seq = int(r["seq"])
            if seq not in seen:   # a room message comes in once, also when two watches see it
                replies_by_seq.setdefault(seq, {"role": "assistant", "from": w["name"], "seq": seq,
                                                "text": re.sub(r"^(?:@\S+\s*)+", "", r["text"])})
            w["since"] = max(int(w["since"]), seq)
        if got:   # one watch per member, waiting for as many replies as messages were sent to it
            w["pending"] = max(0, int(w.get("pending", 1)) - len(got))
            changed = True
        if w.get("own") or (int(w.get("pending", 1)) > 0 and time.time() < w.get("until", 0)):
            keep.append(w)
    if replies_by_seq:
        c["messages"].extend(replies_by_seq[seq] for seq in sorted(replies_by_seq))
        changed = True
    if changed or len(keep) != len(c.get("watch", [])):
        c["watch"] = keep
        sp.save_conv(c)
    out = {"messages": c["messages"][n:], "count": len(c["messages"]), "agent": public_agent(c.get("agent"), members),
           "waiting": waiting(c), "title": c["title"]}
    if cid == sp.current_conv()["id"]:
        out.update(items=sp.with_counts(sp.list_items()), folders=sp.folders(), **notes_state())
    return out


def leave_room(cid: str):
    """Before a conversation is deleted: take its member offline and out of the room (best effort)."""
    ag = ((sp.load_conv(cid) if sp._valid_id(cid) else None) or {}).get("agent") or {}
    if ag.get("room") and ag.get("name"):
        for step in (lambda: room_link.set_online(ag["name"], ag["id"], False), lambda: room_link.move_out(ag["name"], ag["id"])):
            try:
                step()
            except Exception:
                pass


def member_account(member: dict, accts: list) -> str:
    """The account here (key) a room member runs on: the one the rooms server knows by the member's account
    name; '' when it is none of the signed-in accounts here (another account's models would only be a guess,
    so the page greys the model button and says why)."""
    named = [a for a in accts if a["vendor"] == member.get("kind")
             and room_link.account_name(a["vendor"], account(a["key"])["home"], a["key"]) == member.get("account")]
    return named[0]["key"] if named else ""


def agents_state() -> dict:
    accts = [a for a in account_list() if a["ok"]]
    r = room_bridge.room()
    for m in (r or {}).get("members", []):
        m["account_key"] = member_account(m, accts)
    return {"accounts": accts, "room": r, "warnings": account_warnings()}


def member_model(name: str, model: str) -> dict:
    """The model button with a room member picked: change that member's model (`room model`); a conversation
    of this page that is that member keeps the new model too."""
    r = room_bridge.room()
    m = next((x for x in (r or {}).get("members", []) if x["name"] == name), None)
    if not m:
        raise ValueError(f"the room has no member called {name}")
    if not m["background"]:
        raise ValueError(f"{name} is a conversation someone opened in a window: pick its model there (/model)")
    room_link.set_model(name, r["id"], model)
    for t in sp.list_convs():
        c = sp.load_conv(t["id"])
        ag = (c or {}).get("agent") or {}
        if ag.get("id") == m["session"]:
            ag["model"] = model
            c["model"] = model
            sp.save_conv(c)
    return {"name": name, "model": model}


# ---- actions ----

def run_actions(actions: list) -> tuple[list[str], bool, list[dict]]:
    """Returns (outcome lines, whether any ask ran, display-only judge messages)."""
    lines, asked, shows = [], False, []
    for a in actions:
        if not isinstance(a, dict):
            continue
        do = a.get("do")
        try:
            if do == "ask":
                asked = True
                like = a.get("like") or None
                if isinstance(like, str):
                    like = [like]
                words = a.get("words") or None
                if isinstance(words, str):
                    words = words.split()
                like_items = a.get("like_items") or None
                if isinstance(like_items, (int, str)):
                    like_items = [like_items]
                if like_items:
                    like_items = [int(x) for x in like_items]
                exclude_packs = a.get("exclude_packs") or None
                if isinstance(exclude_packs, str):
                    exclude_packs = [exclude_packs]
                got = sp.ask(str(a.get("question") or ""), a.get("type") or None, words,
                             a.get("key") or None, a.get("bpm") or None, a.get("options") or None,
                             a.get("slot") or "", like=like, like_items=like_items,
                             sound=str(a.get("sound") or "").strip() or None,
                             other_packs=bool(a.get("other_packs")), exclude_packs=exclude_packs)
                head = f"[results] {a.get('slot') or ''}: asked {got['asked']}"
                if got.get("audio_note"):
                    head += " (" + got["audio_note"] + ")"
                if got.get("skip_packs"):
                    head += " (excluded packs: " + ", ".join(got["skip_packs"]) + ")"
                if got.get("too_many") or got.get("note"):
                    head += ", " + str(got.get("note") or "scope too large, narrow it")
                if got.get("blocked_skipped"):
                    head += f" ({got['blocked_skipped']} more were blocked by the user and skipped)"
                lines.append(head)
                shows.append({"role": "judge", "slot": a.get("slot") or "", "question": str(a.get("question") or ""),
                              "asked": got["asked"], "ns": [i["n"] for i in got["items"]],
                              **({"like": got["like"]} if got.get("like") else {})})
                for i in got["items"]:
                    lines.append(f"{i['n']}. [{i['slot']}] {i['score']} {i['name']} — {i['about'][:160]}"
                                 + (f" (audio similarity {i['facts']['near']:.2f})" if (i.get("facts") or {}).get("near") is not None else "")
                                 + f" (shown {i['shown']} times, saved {i['saved']} times)")
            elif do == "look":
                asked = True
                got = sp.look(str(a.get("folder") or ""))
                lines.append(f"[folder] {got['folder']}: " + ("(no audio files)" if not got["files"] else ""))
                for f in got["files"]:
                    lines.append(f"- {f['file']} — {f['line']}")
                shows.append({"role": "look", "folder": got["folder"], "files": [f["file"] for f in got["files"]]})
            elif do == "save":
                r = sp.save(str(a.get("folder") or ""), [int(x) for x in a.get("items") or []])
                lines.append("[saved] " + (r["error"] if "error" in r else
                             f"{r['folder']}: added {len(r['added'])}, skipped {len(r['skipped'])}"))
            elif do == "note":
                if not isinstance(a.get("text"), str):
                    raise ValueError("note needs text (the complete new notes)")
                changed = sp.set_notes(a["text"], by="agent")
                lines.append("[notes] " + ("updated" if changed else "unchanged"))
                if changed:
                    shows.append({"role": "note", "by": "agent"})
            elif do == "block":
                r = sp.block([int(x) for x in a.get("items") or []], why=str(a.get("why") or ""))
                if "error" in r:
                    lines.append("[block failed] " + r["error"])
                else:
                    names = [b["name"] for b in r["blocked"]]
                    lines.append("[blocked] " + ", ".join(names))
                    shows.append({"role": "block", "names": names, "why": r["why"]})
            elif do == "reveal":
                r = sp.reveal(a.get("item"))
                lines.append("[revealed] " + (r["error"] if "error" in r else f"number {r['revealed']}"))
            else:
                lines.append(f"[unknown action] {do}")
        except Exception as e:
            lines.append(f"[{do} failed] {e}")
    return lines, asked, shows


def chat(text: str, backend: str, selected=(), model=None, n=None) -> dict:
    """n: how many of the conversation's messages the page has (see since())."""
    talk = load_talk()
    if (talk.get("agent") or {}).get("room"):
        raise ValueError("this conversation is in the room: talk to it there")
    talk["backend"] = backend_name(backend)
    backend = talk["backend"]
    if model is not None:
        talk["model"] = str(model)
    new = []

    def add(m):
        talk["messages"].append(m)
        new.append(m)
    first_user = not any(m["role"] == "user" for m in talk["messages"])
    sel = [int(x) for x in selected if str(x).lstrip("-").isdigit()]
    add({"role": "user", "text": text + (f"[ticked: {', '.join(map(str, sel))}]" if sel else "")})
    if first_user and not talk.get("renamed") and sp.title_from(text):
        talk["title"] = sp.title_from(text)
    try:
        for rnd in range(MAX_EXTRA_ROUNDS + 1):
            d, raw = get_reply(backend, talk["messages"], talk.get("model") or "")
            add({"role": "assistant", "text": d["reply"], "raw": raw})
            lines, asked, shows = run_actions(d["actions"])
            for sh in shows:
                add(sh)
            if lines:
                add({"role": "result", "text": "\n".join(lines)})
            if not asked or rnd == MAX_EXTRA_ROUNDS:
                break
    except ChatError as e:
        add({"role": "error", "text": str(e)})
    except Exception as e:
        add({"role": "error", "text": f"Error: {e}"})
    # appended in one go after the model call, after any room reply that came in meanwhile
    saved, _ = save_talk(talk, new)
    return {"messages": new, **since(saved, n), "items": sp.with_counts(sp.list_items()), "folders": sp.folders(), "id": talk["id"], "title": talk["title"],
            **notes_state()}


def notes_state() -> dict:
    return {"notes": sp.get_notes(), "blocked": sp.blocked_list()}


def waiting(c: dict) -> list:
    """Members this conversation still waits on (messages sent to them, not all answered, not timed out)."""
    return [w["name"] for w in c.get("watch", []) if not w.get("own") and int(w.get("pending", 1)) > 0
            and time.time() < w.get("until", 0)]


def state() -> dict:
    t = load_talk()
    c = sp.load_conv(t["id"]) or {}
    return {**notes_state(), "id": t["id"], "title": t["title"], "messages": t["messages"], "backend": t["backend"],
            "model": t["model"], "agent": public_agent(t.get("agent")), "waiting": waiting(c),
            "items": sp.with_counts(sp.list_items()), "folders": sp.folders(), "talks": sp.list_convs()}


# ---- http ----

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, b: bytes, content_type: str, code=200):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            b = config.asset("page.html").read_bytes()
            if config.settings().get("language") == "zh-Hant":
                b = b.replace(b'<html lang="en">', b'<html lang="zh-Hant">', 1)
            self._send(b, "text/html; charset=utf-8")
        elif u.path in ("/favicon.svg", "/apple-touch-icon.png"):
            mime = "image/svg+xml" if u.path.endswith(".svg") else "image/png"
            self._send(config.asset(u.path[1:]).read_bytes(), mime)
        elif u.path == "/api/state":
            self._json(state())
        elif u.path == "/api/notes":
            n = notes_state()
            self._json({"text": n["notes"], "blocked": n["blocked"]})
        elif u.path == "/api/talks":
            self._json(convs_state())
        elif u.path == "/api/agents":
            self._json(agents_state())
        elif u.path == "/api/talks/poll":
            q = parse_qs(u.query)
            try:
                with ROOM_LOCK:
                    self._json(poll(q.get("id", [""])[0], int(q.get("n", ["0"])[0] or 0)))
            except ValueError as e:
                self._json({"error": str(e)}, 400)
        elif u.path == "/api/audio":
            self.audio(parse_qs(u.query).get("n", [""])[0])
        else:
            self._json({"error": "not found"}, 404)

    def audio(self, n):
        it = sp.get_item(n)
        f = Path(it["file"]) if it else None
        if not f or not f.is_file():
            return self._json({"error": "not in the list"}, 404)
        size = f.stat().st_size
        start, end, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
        mime = mimetypes.guess_type(f.name)[0] or "audio/wav"
        if f.suffix.lower() in (".aif", ".aiff"):
            mime = "audio/aiff"
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with f.open("rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        b = self._body()
        p = urlparse(self.path).path
        try:
            if p == "/api/chat":
                with LOCK:
                    self._json(chat(str(b.get("text") or ""), b.get("backend") or "", b.get("selected") or [],
                                    b.get("model"), b.get("n")))
            elif p in ("/api/new", "/api/talks/new"):
                with LOCK:
                    sp.new_conv()
                self._json(state())
            elif p == "/api/talks/switch":
                with LOCK:
                    sp.switch_conv(str(b.get("id") or ""))
                self._json(state())
            elif p == "/api/talks/rename":
                with LOCK:
                    sp.rename_conv(str(b.get("id") or ""), str(b.get("title") or ""))
                self._json({**convs_state(), "title": load_talk()["title"]})
            elif p == "/api/talks/delete":
                with LOCK:
                    leave_room(str(b.get("id") or ""))
                    sp.delete_conv(str(b.get("id") or ""))
                self._json(state())
            elif p == "/api/talks/to-room":
                c = to_room(str(b.get("id") or ""), str(b.get("name") or ""), str(b.get("backend") or ""), b.get("model"))
                self._json({**convs_state(), "id": c["id"], "agent": public_agent(c.get("agent"))})
            elif p == "/api/talks/online":
                c = set_online(str(b.get("id") or ""), bool(b.get("on")))
                self._json({"agent": public_agent(c.get("agent"))})
            elif p == "/api/talks/account":
                with LOCK:
                    c = change_account(str(b.get("id") or ""), str(b.get("backend") or ""), b.get("model"))
                    if c["id"] != str(b.get("id") or ""):
                        sp.switch_conv(c["id"])
                self._json(state() if c["id"] != str(b.get("id") or "") else
                           {"id": c["id"], "backend": c["backend"], "model": c.get("model") or "",
                            "agent": public_agent(c.get("agent")), "warning": c.get("warning") or ""})
            elif p == "/api/room/model":
                with LOCK:
                    self._json(member_model(str(b.get("name") or ""), str(b.get("model") or "")))
            elif p == "/api/room/send":
                with ROOM_LOCK:
                    self._json(room_send(str(b.get("id") or ""), str(b.get("text") or ""), str(b.get("name") or ""),
                                         b.get("selected") or [], b.get("n")))
            elif p == "/api/folders/rename":
                r = sp.rename_folder(str(b.get("old") or ""), str(b.get("new") or ""))
                r["folders"] = sp.folders()
                self._json(r, 400 if "error" in r else 200)
            elif p == "/api/folders/delete":
                r = sp.delete_folder(str(b.get("folder") or ""))
                r["folders"] = sp.folders()
                self._json(r, 400 if "error" in r else 200)
            elif p == "/api/save":
                r = sp.save(str(b.get("folder") or ""), [int(x) for x in b.get("items") or []])
                r["folders"] = sp.folders()
                self._json(r, 400 if "error" in r else 200)
            elif p == "/api/notes":
                if not isinstance(b.get("text"), str):
                    return self._json({"error": "text must be a string"}, 400)
                changed = sp.set_notes(b["text"], by="user")  # no LOCK: saving must not wait for a model call
                self._json({"changed": changed})
            elif p == "/api/block":
                r = sp.block([int(x) for x in b.get("items") or []], why=str(b.get("why") or ""))
                self._json({**r, "blocked": sp.blocked_list()}, 400 if "error" in r else 200)
            elif p == "/api/unblock":
                r = sp.unblock(str(b.get("path") or ""))
                self._json({**r, "blocked": sp.blocked_list()}, 400 if "error" in r else 200)
            elif p == "/api/reveal":
                r = sp.reveal_folder(b["folder"]) if b.get("folder") else sp.reveal(b.get("item"))
                self._json(r, 400 if "error" in r else 200)
            else:
                self._json({"error": "not found"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": str(e)}, 500)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), H)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="samplepick-server")
    ap.add_argument("--port", type=int, default=8772)
    a = ap.parse_args(argv)
    room_bridge.PORT = a.port
    if migrate_settings():
        print(f"samplepick: older account settings rewritten in {config.settings_path()} "
              f"(the old file is kept next to it as .bak)")
    s = make_server(a.port)
    print(f"samplepick: http://127.0.0.1:{a.port}/")
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
