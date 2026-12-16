"""Every function that depends on the system has a test on macOS, WSL and Linux.

Each function (and method) in the program's *.py files that uses one of MARKERS counts as system-specific;
the tests' @covers("module.function", os=...) marks say which systems it is tested on, and a missing one fails
here, naming it. Code that quietly assumes one system without any of these markers is not caught.
"""
import ast
import re
from pathlib import Path

from oscheck import OSES

ROOT = Path(__file__).resolve().parent.parent
# the kinds of code that went wrong on another system (tests/test_guards.py also keeps them inside functions)
SYSTEM = r'sys\.platform|os\.name\b|/proc/|"bwrap"|/usr/bin/security|os\.symlink|os\.pathsep|\.exe"'
MARKERS = re.compile(r"(?<![\w])system\(\)|bwrap|platforms\.system\(\)|sys\.platform|has_proc\(\)|/proc/|wslpath|explorer\.exe|"
                     r"xdg-open|osascript|/usr/bin/security|launchctl|systemctl|/mnt/|microsoft|homebrew|"
                     r'"ps"|"open"|' + SYSTEM)
# reached on one system only (the function that calls it is tested on all three): only that one is required
SINGLE = {"samplepick.to_win": ("wsl",), "platforms._ps": ("darwin",), "accounts.in_keychain": ("darwin",),
          "codex_run.bwrap_command": ("wsl", "linux"), "samplepick.explorer_exe": ("wsl",)}
# Keychain: macOS only; bwrap: Linux and WSL only; Windows Explorer: WSL only


def _defs(tree):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{sub.name}", sub


def platform_functions() -> dict:
    found = {}
    for path in sorted(ROOT.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        for name, node in _defs(ast.parse(src)):
            body = re.sub(r'"""[\s\S]*?"""', "", ast.get_source_segment(src, node) or "")   # docstrings do not count
            body = "\n".join(line.split("#")[0] for line in body.splitlines())
            hits = sorted(set(m.group(0) for m in MARKERS.finditer(body)))
            if hits:
                found[f"{path.stem}.{name}"] = hits
    return found


def coverage() -> dict:
    got = {}
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for deco in node.decorator_list:
                if not (isinstance(deco, ast.Call) and getattr(deco.func, "id", "") == "covers"):
                    continue
                oses = ()
                for kw in deco.keywords:
                    if kw.arg == "os":
                        v = ast.literal_eval(kw.value)
                        oses = (v,) if isinstance(v, str) else tuple(v)
                for n in (a.value for a in deco.args if isinstance(a, ast.Constant)):
                    for o in oses:
                        got.setdefault(n, set()).add(o)
    return got


def test_every_system_specific_function_has_a_test_on_each_system():
    cov = coverage()
    missing = [f"{name} (uses {', '.join(hits)}) lacks a test on {', '.join(o for o in SINGLE.get(name, OSES) if o not in cov.get(name, ()))}"
               for name, hits in platform_functions().items()
               if any(o not in cov.get(name, ()) for o in SINGLE.get(name, OSES))]
    assert missing == [], "\n" + "\n".join(missing) + \
        "\nadd tests that fake the system with oscheck.simulate(...) and mark them @covers(function, os=...)"


def test_marks_point_at_real_functions():
    funcs = platform_functions()
    assert [n for n in coverage() if n not in funcs] == []
