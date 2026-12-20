![samplepick — Pick samples by describing them.](docs/cover.png)

# samplepick：用說的挑 sample

[English](README.md) · 繁體中文

用文字描述一個聲音（「80 bpm 左右的溫暖鋼琴 loop」「鼓再髒一點」）。LLM 判官（TypeSafe Jev，OpenRouter 上的
小型決策模型）會替你自己音色庫裡的 sample 排名，你試聽、勾選喜歡的，留下來的會複製到一個資料夾，
可以直接拖進你的 DAW。

- 判官**只讀文字**：sample 送到它那裡的是檔名、資料夾標籤、音色包、調性和速度（如果設定了聆聽分析，
  還有一段描述它聽起來怎樣的短文字）。音訊從來不會送給判官。
- Sample 檔只會被**複製**，從不移動或改名。複本留在你的電腦上。
- 只靠檔名就能用。聆聽分析（音色、和弦）是可選的。

## 安裝

只要 Python 3.10 以上（只用標準函式庫）。可以在 Linux、WSL（Windows 的 Linux 子系統）和 macOS 上跑；
Windows 請在 WSL 裡跑。各系統需要的東西：

| | Linux | WSL | macOS |
|---|---|---|---|
| Python 3.10+ | 用你的套件管理器 | `sudo apt install python3` | `brew install python`（或 python.org） |
| `ffmpeg`（只有聆聽分析需要） | `sudo apt install ffmpeg` | `sudo apt install ffmpeg` | `brew install ffmpeg` |
| 用 `claude` 聊天 | Claude Code 的安裝程式 | Claude Code 的安裝程式，裝在 WSL 裡 | Claude Code 的安裝程式（存在鑰匙圈的登入算已登入） |
| 用 `codex` 聊天 | `npm i -g @openai/codex`；裝了 `sudo apt install bubblewrap` 會在 bwrap 監牢裡跑 | 同 Linux | `npm i -g @openai/codex`（在 Codex 自己的 Seatbelt 沙箱裡跑） |
| 「顯示位置」 | `xdg-open`（你的檔案管理員） | Windows 檔案總管 | Finder |

啟動器（systemd 服務、launchd agent、桌面捷徑）通常只帶很短的 PATH。`claude`、`codex` 或 `ffmpeg` 不在 PATH 上時，
samplepick 也會去 `~/.local/bin`、`/opt/homebrew/bin`、`/usr/local/bin` 和 npm/bun/volta 的全域資料夾找
（`platforms.find_bin`）；用 nvm 裝的 Codex，請在設定裡填 `codex_command`。`contrib/samplepick.service`
（systemd 使用者服務，Linux/WSL）和 `contrib/samplepick.plist`（launchd agent，macOS）會在登入時啟動頁面；
怎麼安裝寫在各檔案開頭。

macOS 和 WSL 的路徑用模擬系統測試（`tests/oscheck.py`）；依賴系統的函式在三個系統中任一個缺測試時，
`tests/test_platforms.py` 會失敗。日常使用一直是在 WSL 和 Linux；macOS 還沒在真的 Mac 上試過
（鑰匙圈登入和沒有 bubblewrap 的 codex 聊天，用模擬系統和替身 codex 測過；沒有 bubblewrap 的 codex 路徑
在 Linux 上實際跑過）。

```
git clone <this repo> samplepick && cd samplepick
python3 -m pip install .          # optional: gives you the `samplepick` and `samplepick-server` commands
```

也可以直接在資料夾裡跑：`python3 samplepick.py ...` 和 `python3 server.py`。
測試：`python3 -m pip install pytest numpy && python3 -m pytest -q`（判官和聊天模型都是假的；不連網、不花錢）。

設定判官 key（一個有一點額度的 OpenRouter 帳號）：

```
export SAMPLEPICK_JUDGE_KEY=sk-or-...      # or OPENROUTER_API_KEY
```

啟動器不帶 shell 變數時，把 `SAMPLEPICK_ENV_FILE` 指到一個私人檔案，裡面寫 `OPENROUTER_API_KEY=...` 或
`SAMPLEPICK_JUDGE_KEY=...`。程式只讀這兩個 key，而且環境變數優先。OpenRouter 請求只走零資料保留、
關閉資料收集的供應商。資料夾裡的本機紀錄仍會記下判官呼叫。

路徑也可以寫在 `~/.config/samplepick/settings.json`（或 `SAMPLEPICK_CONFIG`）。所有欄位都是可選的。
不填 `language` 就是英文。啟動器的 PATH 找不到 Codex 指令、或音色分析的直譯器是另外一個時，
把 `codex_command` 或 `timbre_python` 設成絕對路徑。

```json
{
  "env_file": "~/.config/samplepick/keys.env",
  "root": "~/Music/Sample Picks",
  "libraries": ["~/Samples"],
  "language": "zh-Hant"
}
```

## 指向你的音色庫並建立索引

```
export SAMPLEPICK_LIBRARY="$HOME/Samples:$HOME/Downloads/Packs"    # os.pathsep-separated (";" on Windows)
python3 samplepick.py index                                       # or: index --library DIR --library DIR2
```

`index` 會走過這些資料夾，寫出 `data/index.jsonl`：每個音檔（wav、aif、aiff、flac、mp3、ogg）一行，
包含類型（loop 或 oneshot）、從檔名和資料夾名讀出的調性和 bpm、從 WAV 檔頭讀的長度、資料夾名當標籤，
以及音色包名稱（最上層資料夾；如果最上層只是把五個以上的音色包歸在一起，就用它下一層）。路徑存成絕對路徑。
增刪檔案後重跑 `index`。某個音色庫資料夾讀不到時（硬碟拔掉了），它原本的列會保留並跳過，等它回來再用。

## 問、聽、存

```
python3 samplepick.py ask "Does sample #{n} feel like Christmas?" --type loop --words bell --slot bells
python3 samplepick.py list
python3 samplepick.py reveal 3                  # show item 3 in your file manager
python3 samplepick.py save "Xmas" 1 3 7 --open  # copy items 1, 3, 7 into <root>/Xmas
```

- 問題是一句是非題，用 `#{n}` 標出每個 sample 編號放的位置。要在幾個選項中選一個：
  `--options '{"warm":"warm and soft","dark":"dark and dull"}'`。
- 用 `--type loop|oneshot`、`--words`（檔名、標籤或音色包裡一定要出現的字）、`--key`、`--bpm 120-130` 縮小範圍。
  一次最多問 3000 個候選（`MAX_ASK`）；超過就不問，直接回來叫你再縮小。
- 分兩輪：判官先只看檔名和標籤替所有候選排名（每次呼叫一批 300 個，全部同時送出）；最前面的 30 個
  （`SHORTLIST`）再聽過（如果設定了聆聽分析），帶著聽起來怎樣再問一次，你看到的是第二輪的排名。
  分數是排名，不是門檻。
- 編號會跨次累計；`--new` 開新的對話、清單重新編號。
- `--like "folder/file.wav"` 挑跟你某個存檔資料夾裡已有的檔案相似的。

其他指令：`folders`、`look FOLDER`（存檔資料夾裡的檔案，附索引對每個檔的描述）、`rename OLD NEW`、
`rmdir NAME`（移到 `<root>/.trash`，從不刪除）、`notes [--set TEXT]`、`block 4 7 --why ...` / `unblock` /
`blocked`（以後不再挑這些）、`stats`（每個 sample 被列出和被存的次數）。所有輸出都是 JSON。

`reveal` 在 WSL 用 Windows 檔案總管（`explorer.exe`），在 macOS 用 `open -R`（Finder），在其他 Linux
對資料夾用 `xdg-open`（沒辦法反白單一檔案）。

## 網頁

```
python3 server.py --port 8772        # http://127.0.0.1:8772/  (binds 127.0.0.1 only)
```

左邊和挑選夥伴聊天（它把你說的話轉成問判官的問題），右邊是編號的結果清單：播放、勾選、顯示位置、不再挑、
存進資料夾。挑選夥伴是 `claude` 或 `codex` 命令列工具，當成純文字模型用，**所有工具都關掉**；
它回一個 JSON 物件，由這個程式執行動作。`prompt.md` 是它的系統提示。

- `claude`：需要裝好並登入 Claude Code。從空的暫存資料夾執行，hooks、slash 指令、MCP 和工具全部關閉。
  `SAMPLEPICK_CLAUDE_CONFIG_DIR` 可以指定另一個登入資料夾。
- `codex`：需要登入過的 Codex CLI。裝了 **bubblewrap**（`bwrap`；Linux/WSL：`apt install bubblewrap`）時，
  它在一個 bwrap 監牢裡跑，只看得到系統、codex 安裝和 codex home 的登入檔。沒有的話（macOS，或沒有
  bubblewrap 的 Linux），它用一個私有的暫存 `CODEX_HOME` 跑：裡面只有登入檔，從空資料夾執行，忽略你的
  Codex 設定和 rules、所有工具功能關閉，再加上 Codex 自己的唯讀沙箱；Codex 更新過的登入會寫回去。
  兩種方式都不會帶進你的 `AGENTS.md`、hooks、歷史和設定（`codex_run.py`，和 highflowlab 共用）。
  `SAMPLEPICK_CODEX_HOME` 指定登入資料夾（預設 `~/.codex`）。Codex 帳號有 `auth.json` 就算已登入；
  存在系統 keyring 的登入（`cli_auth_credentials_store`）跟不進私有 home，頁面會列成警告：
  在那個帳號的 `config.toml` 設 `cli_auth_credentials_store = "file"` 再重新登入。

聊天是可選的；除了對話以外，命令列什麼都能做。

頁面會列出你自己的登入；只顯示已經登入的。在頂端列選目前要用的那個。在設定裡用 `claude_homes` 和
`codex_homes` 命名它們，格式是 `"名稱=資料夾:名稱=資料夾"`（或 `{"名稱": "資料夾"}` 物件；資料夾留空就是
程式預設的登入），也可以用 `SAMPLEPICK_CLAUDE_HOMES` / `SAMPLEPICK_CODEX_HOMES`。都沒設時，如果裝了
agent-rooms，就用它的 `ROOMS_CLAUDE_HOMES` / `ROOMS_CODEX_HOMES`（名稱和房間一樣），否則每種後端用一個
預設登入。設定裡的 `extra_claude_homes` / `extra_codex_homes`（同樣格式）會把帳號加在目前用的清單後面，
不會取代它；清單裡已有的名稱保留它自己的資料夾。

舊版從設定的 `alt_claude_config_dir` / `alt_codex_home` 取第二個登入。頁面啟動時會移除這兩個欄位一次，
舊檔留在旁邊叫 `settings.json.bak`（權限相同）。帳號照舊從原本設定的地方來：設定自己的 `claude_homes` /
`codex_homes`、或房間工具的清單正在使用時，不寫任何清單（那時舊欄位本來就沒被讀）。那裡（或
`extra_*_homes` 裡）有同一個資料夾的帳號會接下舊名稱；哪裡都找不到的資料夾會放進 `extra_claude_homes` /
`extra_codex_homes`，這樣它會留著，之後加進那個清單的帳號也照樣出現。只有 `SAMPLEPICK_*_HOMES` 變數時
也一樣處理，效果持續一次啟動。完全沒有清單時才會寫 `claude_homes` / `codex_homes`：預設登入加上那個資料夾。
新名稱由資料夾來（`~/.codex-work` -> `codex-work`），不會佔用兩種後端已在用的帳號名稱，你自己指向舊帳號的
`backend_aliases` 也會跟過去。用舊帳號存的對話照樣找得到它。`SAMPLEPICK_ALT_CLAUDE_CONFIG_DIR` /
`SAMPLEPICK_ALT_CODEX_HOME` 已經不讀了；有設的話頁面會告訴你。

## 可選：本機音訊搜尋

在程式環境裝 NumPy（`pip install '.[audio]'`）。要建立索引、或把文字描述或新的參考檔轉成向量，把
`SAMPLEPICK_CLAP_PYTHON` 設成一個裝了 Tactus 和它 models extra 的 Python（預設是 `~/tactus/.venv` 的 python：
`bin/python`，Windows 是 `Scripts\python.exe`）。固定版本的 CLAP Music 權重
（`openmirlab/larger_clap_music`，版本寫在 `clap_index.py`）必須已經快取在本機。
CLAP 在本機處理音訊。判官收到的是文字和相似度分數。

```sh
python3 clap_index.py status
python3 clap_index.py build --history --limit 500
python3 clap_index.py build --words 808 --type oneshot --limit 2000
python3 clap_index.py near 71 --other-packs
python3 samplepick.py ask "Does #{n} sound like the reference?" --like-item 71 --other-packs --type oneshot
python3 samplepick.py ask "Is #{n} a dark bass?" --sound "clean dark 808" --words 808 --exclude-pack "Pack A"
```

安裝後的指令叫 `samplepick-clap`。每次 build 會在 `data/clap` 底下加新的部分，跳過沒變的檔案，
包括記在 `failed.jsonl` 的失敗項。用目前對話的清單編號，或用 `--like` 指定存過的檔案。最多 150 個相近的
（每個音色包 15 個）會加進文字比對到的結果。類型、調性、速度和音色包的篩選照樣適用。
沒有可用的音訊索引時，程式退回只用文字。

## 可選：聆聽分析

沒有它，排名只看檔名。有了它，候選名單會附上描述送給判官（「聽起來溫暖、柔和；有殘響；和弦：Am F」）。

```
export SAMPLEPICK_TIMBRE_PYTHON=/path/to/venv/bin/python   # a python that has AudioCommons `timbral_models`
export SAMPLEPICK_PHONON_URL=https://your-phonon-host/api/ # chords/tempo service (off unless set)
python3 samplepick.py analyze --type loop --words piano --limit 200   # fill data/analysis.jsonl ahead of time
```

- **音色**（硬度、深度、亮度、粗糙度、溫暖度、銳利度、低頻感、殘響）來自 AudioCommons 的 `timbral_models`
  套件。它需要 **numpy 1.x 和 librosa 0.9**，所以給它自己的虛擬環境，把 `SAMPLEPICK_TIMBRE_PYTHON` 指到那個
  venv 的 python。它和 Phonon 上傳都需要 PATH 上有 `ffmpeg`（每個 sample 截取開頭幾秒，單聲道 44.1 kHz）。
- **和弦**（有音高的 loop；檔名沒寫速度時也包括速度）來自 Phonon 分析服務。沒設 `SAMPLEPICK_PHONON_URL`
  就是關的。每個進入候選名單的 loop 會上傳一段 12 秒的片段到那個網址，所以音訊不能離開你電腦時就別設。
- 每個 sample 只分析一次；結果快取在 `data/analysis.jsonl`，之後就算變數取消了，後來的提問照樣會用。

## 環境變數

| 變數 | 意思 | 預設 |
|---|---|---|
| `SAMPLEPICK_LIBRARY` | sample 資料夾，用 `os.pathsep` 隔開 | 無（改用 `index --library`） |
| `SAMPLEPICK_DATA` | 索引、分析、判官紀錄、對話、筆記、統計 | 程式旁邊的 `./data` |
| `SAMPLEPICK_ROOT` | 存檔資料夾放哪 | `~/Music/Sample Picks` |
| `SAMPLEPICK_JUDGE_KEY` / `OPENROUTER_API_KEY` | 判官 key（先設的那個優先） | 無 |
| `SAMPLEPICK_JUDGE_URL` | 判官端點（不是 OpenRouter 的網址不帶 Authorization 標頭） | `https://openrouter.ai/api/alpha/decisions` |
| `SAMPLEPICK_JUDGE_MODEL` | 判官模型 id | `typesafe/jev-1.14` |
| `SAMPLEPICK_JUDGE_TIMEOUT` | 每次判官呼叫的秒數 | `30` |
| `SAMPLEPICK_TIMBRE_PYTHON` | 裝了 `timbral_models` 的 python | 關 |
| `SAMPLEPICK_PHONON_URL` | Phonon 服務的基底網址 | 關 |
| `SAMPLEPICK_CLAUDE_CONFIG_DIR` | 聊天用的 Claude 登入資料夾 | claude 的預設 |
| `SAMPLEPICK_CODEX_HOME` | 聊天用的 Codex 登入資料夾 | `~/.codex` |

## 費用

判官呼叫在 OpenRouter 上要花錢。依 `sample_judge.py` 裡的量測：一批 300 個的回答不到一秒就回來，約 $0.0009，
所以一個問題大約是**每千個候選 $0.003 到 $0.004**，再加上 30 個候選名單第二輪那一點點。問到 3000 個上限
大約 $0.01、約一分半鐘；一般縮小過的提問（幾百個候選）不到一分錢。價格可能變動；每次呼叫實際的用量和費用
都在 `data/judge.jsonl`。聊天夥伴（`claude` / `codex`）的計費或用量限制看那個工具用的登入，跟這個程式無關。

## 存在硬碟上的東西（`data/`，gitignore）

`index.jsonl`、`analysis.jsonl`、`judge.jsonl`（每次判官呼叫，包括失敗的：狀態、問題、答案、模型、用量和費用、
耗時）、`talks/`（對話和它們的編號清單）、`saved.jsonl`（什麼複製到了哪裡）、`stats.json`、`blocked.json`、
`notes.md`（+ `notes-history.jsonl`）、`calls.jsonl`（聊天模型呼叫）。你音色庫的檔名和資料夾名會出現在
`judge.jsonl` 和送給判官的內容裡；音訊本身留在你的電腦上。

## 檔案結構

`samplepick.py` 命令列和函式庫；`server.py` + `page.html` + `prompt.md` 網頁和聊天；
`sample_judge.py` 候選／評分／兩輪提問；`judge.py` 對判官的那一次呼叫，含紀錄；
`library.py` 索引；`analyze.py` + `timbre_worker.py` 可選的聆聽分析；`config.py` 路徑。

## 授權

MIT，見 [LICENSE](LICENSE)。如果 samplepick 對你的作品有幫助，歡迎提一下或附上連結。
