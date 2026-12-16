"""Run one `codex exec` turn for a page, away from the user's own Codex setup.

Shared by highflowlab and samplepick (each keeps a copy of this file; keep them identical).

The model sees the prompt and nothing of the user's: no AGENTS.md (the global one in CODEX_HOME or
any in the folders above where it runs), hooks, rules, MCP servers, history, memories or skills, and
it gets no tools. What it does get: the account's login, and for a conversation the account's own
sessions folder, so the thread can be resumed here or by the room.

Two ways to get there, same result:
- bwrap (Linux and WSL with bubblewrap installed): a namespace holding only the system, the codex
  install, the login files and (for a conversation) the sessions folder.
- everywhere else (macOS, Windows, Linux without bubblewrap): a private CODEX_HOME in a temporary
  folder holding only those files, an empty working folder outside any repository, the user's
  config and rules ignored, every tool feature off, and Codex's own read-only sandbox (Seatbelt on
  macOS, Landlock on Linux, its sandbox on Windows). Files are linked where the system allows it and
  copied where it does not; a login Codex refreshed during the turn, and a conversation's session
  file, are written back to the account.

  run(codex, home, prompt, timeout, model=, thread=, persist=, schema=) -> subprocess.CompletedProcess
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

# The files of an account a turn needs: the login and what codex reads to start.
KEEP = ("auth.json", "version.json", "installation_id", "models_cache.json")
# Every feature that would give the model a tool or bring in the user's setup.
DISABLED = (
    "code_mode_host", "goals", "multi_agent", "in_app_local_automation",
    "realtime_conversation", "worktrees", "workspace_dependencies",
    "tool_call_mcp_elicitation", "mentions_v2", "shell_tool", "unified_exec", "apps",
    "browser_use", "browser_use_external", "browser_use_full_cdp_access", "computer_use",
    "in_app_browser", "plugins", "remote_plugin", "hooks", "image_generation",
    "view_image", "skill_search", "tool_suggest", "sleep_tool",
    "skill_mcp_dependency_install", "shell_snapshot",
)


def use_bwrap() -> bool:
    return shutil.which("bwrap") is not None


def exec_args(model: str = "", thread: str = "", persist: bool = False, schema_path: str = "") -> list:
    """Everything after the program name."""
    args = ["exec", *(["resume", thread] if thread else []), "--json", *([] if persist else ["--ephemeral"]),
            "--skip-git-repo-check", *([] if thread else ["--sandbox", "read-only"]), "-c", 'sandbox_mode="read-only"',
            "--ignore-user-config", "--ignore-rules", "-c", "project_doc_max_bytes=0",
            "-c", 'web_search="disabled"', "-c", "tools.web_search=false"]
    for feature in DISABLED:
        args += ["--disable", feature]
    if model:
        args += ["--model", model]
    if schema_path:
        args += ["--output-schema", schema_path]
    return args


def install_root(codex: str) -> Path:
    """The folder codex runs from: the node install of an npm codex, or the native build's own folder."""
    real = Path(os.path.realpath(codex))
    try:
        with real.open("rb") as handle:
            if handle.read(4) == b"\x7fELF":
                return real.parent.parent
    except OSError:
        pass
    for parent in real.parents:
        if (parent / "bin" / "node").exists():
            return parent
    return real.parent


def bwrap_command(codex: str, home: Path, args: list, persist: bool, schema_path: str) -> list:
    root = install_root(codex)
    inner = root / "bin" / "codex"
    program = str(inner) if inner.exists() else codex
    keep = []
    for name in KEEP:
        if (home / name).is_file():
            keep += ["--bind", str(home / name), f"/cx/{name}"]
    if persist:
        (home / "sessions").mkdir(parents=True, exist_ok=True)
        keep += ["--bind", str(home / "sessions"), "/cx/sessions"]
    if schema_path:
        keep += ["--ro-bind", schema_path, "/schema.json"]
    optional = []
    for path in ("/etc/ca-certificates", "/etc/nsswitch.conf"):
        if Path(path).exists():
            optional += ["--ro-bind", path, path]
    return [
        "bwrap", "--unshare-all", "--share-net", "--die-with-parent", "--clearenv",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
        "--ro-bind", "/etc/resolv.conf", "/etc/resolv.conf", "--ro-bind", "/etc/ssl", "/etc/ssl",
        "--ro-bind", "/etc/hosts", "/etc/hosts", *optional,
        "--ro-bind", str(root), str(root),
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/cx", *keep,
        "--setenv", "PATH", f"{root}/bin:/usr/bin", "--setenv", "HOME", "/tmp", "--setenv", "CODEX_HOME", "/cx",
        "--chdir", "/tmp",
        program, *[("/schema.json" if a == schema_path and schema_path else a) for a in args],
    ]


def _link_or_copy(src: Path, dst: Path) -> None:
    try:
        os.symlink(src, dst, target_is_directory=src.is_dir())
    except (OSError, NotImplementedError):   # Windows without the right to make links
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def _read(path: Path):
    try:
        return path.read_bytes()
    except OSError:
        return None


def _write_back(src: Path, dst: Path, before) -> None:
    """A file codex rewrote inside the private home goes back to the account (atomically): only when
    this turn changed it (it differs from `before`, what was copied in) and nothing else changed the
    account's file meanwhile (another turn's newer login is kept)."""
    if src.is_symlink() or not src.is_file():
        return
    now = _read(src)
    # the account's file must still be what was copied in: a file that did not exist then may be
    # created, one deleted meanwhile (a logout) stays deleted, one changed meanwhile stays as it is
    if now is None or now == before or _read(dst) != before:
        return
    tmp = dst.with_name(dst.name + ".codex-run")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def run(codex: str, home, prompt: str, timeout: float, model: str = "", thread: str = "",
        persist: bool = False, schema: dict | None = None) -> subprocess.CompletedProcess:
    """One turn. persist: the thread is kept in the account's sessions folder; thread: resume it.
    schema: the JSON schema the answer must follow."""
    home = Path(os.path.abspath(os.path.expanduser(str(home))))
    with tempfile.TemporaryDirectory(prefix="codex-run-") as tmp:
        tmp = Path(tmp)
        schema_path = ""
        if schema is not None:
            schema_path = str(tmp / "schema.json")
            Path(schema_path).write_text(json.dumps(schema), encoding="utf-8")
        args = exec_args(model, thread, persist, schema_path)
        if use_bwrap():
            cmd = bwrap_command(codex, home, args, persist, schema_path)
            return subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=timeout)
        private = tmp / "home"
        work = tmp / "work"
        private.mkdir()
        work.mkdir()
        before = {}
        for name in KEEP:
            if (home / name).is_file():
                before[name] = _read(home / name)
                _link_or_copy(home / name, private / name)
        if persist:
            (home / "sessions").mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(home / "sessions", private / "sessions", target_is_directory=True)
            except (OSError, NotImplementedError):   # no links: copy in only the thread being resumed
                for f in (home / "sessions").glob(f"*/*/*/*{thread}.jsonl") if thread else []:
                    target = private / "sessions" / f.relative_to(home / "sessions")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, target)
                    before["sessions/" + target.relative_to(private / "sessions").as_posix()] = _read(f)
        env = dict(os.environ, CODEX_HOME=str(private))
        # an npm codex is a node script: its own node first on PATH (a launcher's PATH may not have it)
        env["PATH"] = str(install_root(codex) / "bin") + os.pathsep + str(Path(codex).parent) + os.pathsep + env.get("PATH", "")
        started = time.time()
        try:
            return subprocess.run([codex, *args], input=prompt, text=True, capture_output=True, timeout=timeout,
                                  cwd=work, env=env)
        finally:
            _write_back(private / "auth.json", home / "auth.json", before.get("auth.json"))
            if persist and (private / "sessions").is_dir() and not (private / "sessions").is_symlink():
                # copied in: bring the new or longer thread back
                for f in (private / "sessions").rglob("*.jsonl"):
                    if f.stat().st_mtime >= started - 1:
                        target = home / "sessions" / f.relative_to(private / "sessions")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        rel = "sessions/" + f.relative_to(private / "sessions").as_posix()
                        _write_back(f, target, before.get(rel))
