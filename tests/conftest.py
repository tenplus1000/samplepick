import wave

import pytest

import platforms


def make_wav(path, seconds=1.0, rate=8000):
    """A tiny silent mono 16-bit WAV of the given length."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return path


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """No test may see a real key, library or data dir from the machine it runs on."""
    monkeypatch.setenv("SAMPLEPICK_CONFIG", str(tmp_path / "settings.json"))
    for k in ("SAMPLEPICK_ENV_FILE", "SAMPLEPICK_ALT_CLAUDE_CONFIG_DIR", "SAMPLEPICK_ALT_CODEX_HOME",
              "SAMPLEPICK_JUDGE_KEY", "OPENROUTER_API_KEY", "SAMPLEPICK_JUDGE_URL", "SAMPLEPICK_JUDGE_MODEL",
              "SAMPLEPICK_JUDGE_TIMEOUT", "SAMPLEPICK_LIBRARY", "SAMPLEPICK_DATA", "SAMPLEPICK_ROOT",
              "SAMPLEPICK_TIMBRE_PYTHON", "SAMPLEPICK_PHONON_URL", "SAMPLEPICK_CLAUDE_CONFIG_DIR",
              "SAMPLEPICK_CODEX_HOME", "SAMPLEPICK_CLAUDE_HOMES", "SAMPLEPICK_CODEX_HOMES",
              "SAMPLEPICK_PROGRAM_CONVERSATIONS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SAMPLEPICK_ROOMS_DIR", str(tmp_path / "no-rooms"))   # not the machine's rooms install
    monkeypatch.setattr(platforms, "BIN_DIRS", ())   # programs only from the PATH a test gives
    import samplepick
    monkeypatch.setattr(samplepick, "WINDOWS_EXPLORER", str(tmp_path / "no-windows" / "explorer.exe"))
