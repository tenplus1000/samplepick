"""Where things live: the data dir, the save-folders root, the sample libraries, the bundled files.

Everything is read from the environment on each call (nothing is fixed at import), so a changed
variable takes effect on the next call and tests can point the tool at a temp folder.
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def settings_path() -> Path:
    return Path(os.environ.get("SAMPLEPICK_CONFIG") or Path.home() / ".config/samplepick/settings.json").expanduser()


def settings() -> dict:
    """Optional per-user paths for launchers that do not load the shell environment."""
    try:
        return json.loads(settings_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def judge_key() -> str:
    """Read just the judge credential. Do not source a shell file or export it to child processes."""
    names = ("SAMPLEPICK_JUDGE_KEY", "OPENROUTER_API_KEY")
    for name in names:
        if value := os.environ.get(name, "").strip():
            return value
    path = os.environ.get("SAMPLEPICK_ENV_FILE") or settings().get("env_file")
    if not path:
        return ""
    values = {}
    with Path(path).expanduser().open(encoding="utf-8") as f:
        for line in f:
            name, _, value = line.strip().removeprefix("export ").partition("=")
            if name.strip() in names:
                values[name.strip()] = value.strip().strip("'\"")
    return next((values[k] for k in names if values.get(k)), "")


def data_dir() -> Path:
    """index.jsonl, analysis.jsonl, judge.jsonl, talks/, notes.md, stats.json ... (gitignored)."""
    return Path(os.environ["SAMPLEPICK_DATA"]).expanduser() if os.environ.get("SAMPLEPICK_DATA") else HERE / "data"


def root_dir() -> Path:
    """Where the save folders (the keepers, copied) go."""
    return Path(os.environ.get("SAMPLEPICK_ROOT") or settings().get("root") or Path.home() / "Music" / "Sample Picks").expanduser()


def libraries(extra=()) -> list[Path]:
    """The sample folders to index: --library values first, else SAMPLEPICK_LIBRARY (os.pathsep-separated).
    Each value may itself hold several folders separated by os.pathsep."""
    raw = [v for e in extra or () for v in str(e).split(os.pathsep)]
    if not raw:
        raw = (os.environ["SAMPLEPICK_LIBRARY"].split(os.pathsep)
               if "SAMPLEPICK_LIBRARY" in os.environ else settings().get("libraries", []))
    out = []
    for v in raw:
        v = v.strip()
        if v:
            p = Path(os.path.abspath(Path(v).expanduser()))
            if p not in out:
                out.append(p)
    return out


def asset(name: str) -> Path:
    """A bundled file (page.html, prompt.md): next to the code, else where `pip install` put it."""
    for d in (HERE, Path(sys.prefix) / "share" / "samplepick"):
        if (d / name).is_file():
            return d / name
    return HERE / name
