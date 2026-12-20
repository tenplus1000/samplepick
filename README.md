![samplepick — Pick samples by describing them.](docs/cover.png)

# samplepick: pick samples by describing them

English · [繁體中文](README.zh-TW.md)

Describe a sound in words ("a warm piano loop around 80 bpm", "dirtier drums"). An LLM judge
(TypeSafe Jev, a small decision model on OpenRouter) ranks the samples in your own library, you listen,
tick the ones you like, and the keepers are copied into a folder you can drag straight into your DAW.

- The judge reads **text only**: a sample reaches it as its file name, folder tags, pack, key and tempo
  (and, if you set up listening, a short description of how it sounds). Audio is never sent to the judge.
- Sample files are only ever **copied**, never moved or renamed. The copies stay on your machine.
- Works with names alone. Listening analysis (timbre, chords) is optional.

## Install

Python 3.10+ and nothing else (standard library only). It runs on Linux, WSL (Windows Subsystem for Linux)
and macOS; on Windows, run it inside WSL. What each system needs:

| | Linux | WSL | macOS |
|---|---|---|---|
| Python 3.10+ | your package manager | `sudo apt install python3` | `brew install python` (or python.org) |
| `ffmpeg` (listening analysis only) | `sudo apt install ffmpeg` | `sudo apt install ffmpeg` | `brew install ffmpeg` |
| chat with `claude` | Claude Code's installer | Claude Code's installer, inside WSL | Claude Code's installer (a login kept in the Keychain counts as signed in) |
| chat with `codex` | `npm i -g @openai/codex`; with `sudo apt install bubblewrap` it runs in a bwrap jail | same as Linux | `npm i -g @openai/codex` (runs under Codex's own Seatbelt sandbox) |
| "show location" | `xdg-open` (your file manager) | Windows File Explorer | Finder |

A launcher (a systemd service, a launchd agent, a desktop shortcut) usually starts with a short PATH. When
`claude`, `codex` or `ffmpeg` is not on it, samplepick also looks in `~/.local/bin`, `/opt/homebrew/bin`,
`/usr/local/bin` and the npm/bun/volta global folders (`platforms.find_bin`); for a Codex installed with nvm,
set `codex_command` in the settings. `contrib/samplepick.service` (systemd user service, Linux/WSL) and
`contrib/samplepick.plist` (launchd agent, macOS) start the page at login; how to install each is at the top
of the file.

The macOS and WSL paths are tested by faking the system (`tests/oscheck.py`); `tests/test_platforms.py`
fails when a function that depends on the system lacks a test on one of the three. Day-to-day use has been on
WSL and Linux; macOS has not been tried on a real Mac yet (the Keychain login and the codex chat without
bubblewrap are tested with a fake system and a stand-in codex, and the no-bubblewrap codex path was run for
real on Linux).

```
git clone <this repo> samplepick && cd samplepick
python3 -m pip install .          # optional: gives you the `samplepick` and `samplepick-server` commands
```

You can also run it straight from the folder: `python3 samplepick.py ...` and `python3 server.py`.
Tests: `python3 -m pip install pytest numpy && python3 -m pytest -q` (the judge and chat models are faked;
no network, no cost).

Set a judge key (an OpenRouter account with a little credit):

```
export SAMPLEPICK_JUDGE_KEY=sk-or-...      # or OPENROUTER_API_KEY
```

For a launcher that starts without shell variables, point `SAMPLEPICK_ENV_FILE` at a private file
containing `OPENROUTER_API_KEY=...` or `SAMPLEPICK_JUDGE_KEY=...`. The application reads only these keys
and gives environment variables precedence. OpenRouter requests require providers with zero data
retention and data collection disabled. Local logs in the data folder still record the judge calls.

You can also set paths in `~/.config/samplepick/settings.json` (or `SAMPLEPICK_CONFIG`).
All fields are optional. Omit `language` for English. Set `codex_command` or `timbre_python` to an
absolute path if the launcher's PATH lacks the Codex command or the timbre interpreter is separate.

```json
{
  "env_file": "~/.config/samplepick/keys.env",
  "root": "~/Music/Sample Picks",
  "libraries": ["~/Samples"],
  "language": "zh-Hant"
}
```

## Point it at your library and index it

```
export SAMPLEPICK_LIBRARY="$HOME/Samples:$HOME/Downloads/Packs"    # os.pathsep-separated (";" on Windows)
python3 samplepick.py index                                       # or: index --library DIR --library DIR2
```

`index` walks the folders and writes `data/index.jsonl`: one line per audio file (wav, aif, aiff, flac,
mp3, ogg) with type (loop or oneshot), key and bpm read from file and folder names, length from the WAV
header, tags from folder names, and the pack name (the top folder, or the one below it when the top
folder only groups five or more packs). Paths are stored absolute. Re-run `index` when you add or
remove files. If a library folder is unreadable (an unplugged drive) its previous rows are kept and
skipped until it is back.

## Ask, listen, save

```
python3 samplepick.py ask "Does sample #{n} feel like Christmas?" --type loop --words bell --slot bells
python3 samplepick.py list
python3 samplepick.py reveal 3                  # show item 3 in your file manager
python3 samplepick.py save "Xmas" 1 3 7 --open  # copy items 1, 3, 7 into <root>/Xmas
```

- A question is a yes/no sentence with `#{n}` where each sample's number goes. For a choice among options:
  `--options '{"warm":"warm and soft","dark":"dark and dull"}'`.
- Narrow the scope with `--type loop|oneshot`, `--words` (words that must appear in name, tags or pack),
  `--key`, `--bpm 120-130`. One ask covers at most 3000 candidates (`MAX_ASK`); beyond that it comes back
  unasked and tells you to narrow it.
- Two passes: the judge first ranks every candidate by name and tags (batches of 300 per call, all sent at
  once); the best 30 (`SHORTLIST`) are then heard (if listening is set up) and asked again with what they
  sound like, and that second ranking is what you see. Scores are a ranking, not a threshold.
- Numbers keep counting across asks; `--new` starts a new conversation with a fresh list.
- `--like "folder/file.wav"` picks things similar to a file already in one of your save folders.

Other commands: `folders`, `look FOLDER` (files in a save folder with the index's description of each),
`rename OLD NEW`, `rmdir NAME` (moves to `<root>/.trash`, never deletes), `notes [--set TEXT]`,
`block 4 7 --why ...` / `unblock` / `blocked` (never pick these again), `stats` (how often each sample was
shown and saved). All output is JSON.

`reveal` uses Windows Explorer on WSL (`explorer.exe`), `open -R` (Finder) on macOS, and `xdg-open` on the
folder on other Linux (it cannot highlight a single file).

## Web page

```
python3 server.py --port 8772        # http://127.0.0.1:8772/  (binds 127.0.0.1 only)
```

Chat with a picking partner on the left (it turns what you say into questions for the judge), a numbered
result list on the right: play, tick, show location, never-pick, save into a folder. The partner is the
`claude` or the `codex` command-line tool, used as a text-only model with **every tool switched off**; it
answers with a JSON object and this program carries out the actions. `prompt.md` is its system prompt.

- `claude`: needs Claude Code installed and logged in. Runs from an empty temp folder with hooks, slash
  commands, MCP and tools disabled. `SAMPLEPICK_CLAUDE_CONFIG_DIR` picks another login folder.
- `codex`: needs the Codex CLI, logged in. With **bubblewrap** installed (`bwrap`; Linux/WSL:
  `apt install bubblewrap`) it runs inside a bwrap jail that shows only the system, the codex install, and
  the login files of the codex home. Without it (macOS, or Linux without bubblewrap) it runs with a private
  temporary `CODEX_HOME` holding only the login files, from an empty folder, with your Codex config and
  rules ignored, every tool feature off, and Codex's own read-only sandbox; a login Codex refreshed is
  written back. Either way your `AGENTS.md`, hooks, history and config stay out (`codex_run.py`, shared
  with highflowlab). `SAMPLEPICK_CODEX_HOME` picks the login folder (default `~/.codex`). A Codex account
  counts as signed in with `auth.json`; a login kept in the system keyring (`cli_auth_credentials_store`)
  cannot follow into the private home, so the page lists it as a warning: set
  `cli_auth_credentials_store = "file"` in that account's `config.toml` and log in again.

The chat is optional; the CLI does everything except the conversation.

The page lists your own logins; only the ones you have signed in to are shown. Choose the active one in
the top bar. Name them in settings as `claude_homes` and `codex_homes`, each `"name=folder:name=folder"`
(or a `{"name": "folder"}` object; an empty folder is the program's default login), or with
`SAMPLEPICK_CLAUDE_HOMES` / `SAMPLEPICK_CODEX_HOMES`. Without them it uses the agent-rooms install's
`ROOMS_CLAUDE_HOMES` / `ROOMS_CODEX_HOMES` when there is one (same names as the room), else one default
login per backend. `extra_claude_homes` / `extra_codex_homes` in settings (same format) add accounts after
whichever of these lists is in use instead of replacing it; a name the list already has keeps its own folder.

Older versions took a second login from `alt_claude_config_dir` / `alt_codex_home` in the settings. The page
removes those once when it starts, keeping the old file next to it as `settings.json.bak` (same permissions).
The accounts keep coming from where they are set up: when the settings' own `claude_homes` / `codex_homes`, or
else the rooms tool's list, is in use, no list is written (the old field was not read then). An account on the
same folder there (or in `extra_*_homes`) takes over the old name; a folder found nowhere goes into
`extra_claude_homes` / `extra_codex_homes`, so it stays and accounts added to that list later still show up. The
same happens with only a `SAMPLEPICK_*_HOMES` variable, which lasts one start. Only with no list at all is
`claude_homes` / `codex_homes` written: the default login plus that folder. A new name comes from the folder
(`~/.codex-work` -> `codex-work`) without taking any account name in use for either backend, and your own
`backend_aliases` that pointed at the old account follow it. Conversations saved under the
old account still find it. `SAMPLEPICK_ALT_CLAUDE_CONFIG_DIR` / `SAMPLEPICK_ALT_CODEX_HOME` are no longer
read; the page says so when they are set.

## Optional local audio search

Install NumPy in the app environment (`pip install '.[audio]'`). To build the index or embed a text
description or new reference file, set `SAMPLEPICK_CLAP_PYTHON` to a Python with Tactus and its
models extra (default the python of `~/tactus/.venv`: `bin/python`, or `Scripts\python.exe` on Windows). The pinned CLAP Music weights
(`openmirlab/larger_clap_music`, revision in `clap_index.py`) must be cached locally.
CLAP processes audio locally. The judge receives text and similarity scores.

```sh
python3 clap_index.py status
python3 clap_index.py build --history --limit 500
python3 clap_index.py build --words 808 --type oneshot --limit 2000
python3 clap_index.py near 71 --other-packs
python3 samplepick.py ask "Does #{n} sound like the reference?" --like-item 71 --other-packs --type oneshot
python3 samplepick.py ask "Is #{n} a dark bass?" --sound "clean dark 808" --words 808 --exclude-pack "Pack A"
```

The installed command is `samplepick-clap`. Each build adds parts under `data/clap`, skipping
unchanged files, including failures recorded in `failed.jsonl`. Use a list number from the active
conversation or a saved file via `--like`. Up to 150 neighbours (15 per pack) join any word matches.
Type, key, tempo and pack filters still apply. With no usable audio index the app falls back to text.

## Optional: listening analysis

Without it, ranking uses names only. With it, the shortlist is described to the judge ("sounds warm, soft;
reverberant; chords: Am F").

```
export SAMPLEPICK_TIMBRE_PYTHON=/path/to/venv/bin/python   # a python that has AudioCommons `timbral_models`
export SAMPLEPICK_PHONON_URL=https://your-phonon-host/api/ # chords/tempo service (off unless set)
python3 samplepick.py analyze --type loop --words piano --limit 200   # fill data/analysis.jsonl ahead of time
```

- **Timbre** (hardness, depth, brightness, roughness, warmth, sharpness, boominess, reverb) comes from the
  AudioCommons `timbral_models` package. It needs **numpy 1.x and librosa 0.9**, so give it its own
  virtualenv and point `SAMPLEPICK_TIMBRE_PYTHON` at that venv's python. Both it and the Phonon upload need
  `ffmpeg` on your PATH (each sample is cut to its opening seconds, mono 44.1 kHz).
- **Chords** of pitched loops (and tempo when the file name has none) come from a Phonon analysis service.
  It is off unless `SAMPLEPICK_PHONON_URL` is set. A 12-second clip of each shortlisted loop is uploaded to
  that URL, so leave it unset if the audio must not leave your machine.
- Each sample is analysed once; results are cached in `data/analysis.jsonl` and used by later asks even
  if the variables are unset again.

## Environment variables

| Variable | Meaning | Default |
|---|---|---|
| `SAMPLEPICK_LIBRARY` | sample folders, `os.pathsep`-separated | none (`index --library` instead) |
| `SAMPLEPICK_DATA` | index, analysis, judge log, conversations, notes, stats | `./data` next to the code |
| `SAMPLEPICK_ROOT` | where save folders go | `~/Music/Sample Picks` |
| `SAMPLEPICK_JUDGE_KEY` / `OPENROUTER_API_KEY` | judge key (first one set wins) | none |
| `SAMPLEPICK_JUDGE_URL` | judge endpoint (a non-OpenRouter URL gets no Authorization header) | `https://openrouter.ai/api/alpha/decisions` |
| `SAMPLEPICK_JUDGE_MODEL` | judge model id | `typesafe/jev-1.14` |
| `SAMPLEPICK_JUDGE_TIMEOUT` | seconds per judge call | `30` |
| `SAMPLEPICK_TIMBRE_PYTHON` | python with `timbral_models` | off |
| `SAMPLEPICK_PHONON_URL` | Phonon service base URL | off |
| `SAMPLEPICK_CLAUDE_CONFIG_DIR` | Claude login folder for the chat | claude's default |
| `SAMPLEPICK_CODEX_HOME` | Codex login folder for the chat | `~/.codex` |

## Costs

Judge calls cost money on OpenRouter. From the measurements in `sample_judge.py`: a batch of 300 answers
comes back in under a second for about $0.0009, so a question costs roughly **$0.003 to $0.004 per
thousand candidates**, plus a negligible second pass over the 30-sample shortlist. An ask over the
3000-candidate cap would be about $0.01 and take around a minute and a half; a typical narrowed ask
(a few hundred candidates) is a fraction of a cent. Prices can change; the real usage and cost of every
call is in `data/judge.jsonl`. The chat partner (`claude` / `codex`) is billed or rate-limited by
whatever login that tool uses, not by this program.

## What is kept on disk (`data/`, gitignored)

`index.jsonl`, `analysis.jsonl`, `judge.jsonl` (every judge call, failed ones too: state, questions,
answers, model, usage and cost, elapsed time), `talks/` (conversations and their numbered lists),
`saved.jsonl` (what was copied where), `stats.json`, `blocked.json`, `notes.md` (+ `notes-history.jsonl`),
`calls.jsonl` (chat model calls). File names and folder names from your library appear in `judge.jsonl`
and in what is sent to the judge; the audio itself stays on your machine.

## Layout

`samplepick.py` CLI and library functions; `server.py` + `page.html` + `prompt.md` the web page and chat;
`sample_judge.py` candidates / scoring / the two-pass ask; `judge.py` the one call to the judge, logged;
`library.py` the index; `analyze.py` + `timbre_worker.py` optional listening; `config.py` paths.

## License

MIT, see [LICENSE](LICENSE). If samplepick helps your work, a mention or a link back is appreciated.
