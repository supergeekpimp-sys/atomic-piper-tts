# Atomic TTS Reader

Speaks new chat assistant responses aloud using a local voice. It polls the
configured chat engines — Atomic Chat, Strata and Hermes Agent — and reads
each new response with Piper (preferred) or pyttsx3/SAPI (fallback). Each
engine gets its own voice, and every Hermes session gets its own voice when
the installed voice pool allows it, so you can tell the sources apart by ear.

## Quick start

1. Run `setup_check.bat` (or `python setup_check.py`) to verify the system
   requirements and, if you like, download voices from Hugging Face (see
   Setup below). Voices live in the `voices\` folder as matching pairs:
   `NAME.onnx` + `NAME.onnx.json`.
2. Check detection: `python atomic_tts.py --voices`
3. Hear the selected voice: `python atomic_tts.py --test "hello there"`
4. Start/stop: double-click `tts_start_stop.bat` (run it again to stop).

The first run baselines all existing history, so nothing old is re-spoken.

## Setup

`setup_check.bat` (double-click) or `python setup_check.py` verifies:
Windows platform, Python >= 3.8, the Piper executable (via `ATOMIC_TTS_PIPER`,
the `piper` config key, or PATH — with a version probe), complete voice pairs
in `voices\`, the optional pyttsx3 SAPI fallback, `atomic_tts.json`, the
engine data folders, a writable runtime state dir, and the start/stop batch.
Exit code is 1 if any check fails. In a console it then offers to download
voices from Hugging Face (rhasspy/piper-voices): all, English only, pick by
number/name, or skip.

If the Piper check fails, the console offers to install Piper TTS
(`pip install piper-tts`) and record the executable path in
`atomic_tts.json`. Declining skips the voice download — the reader then
falls back to SAPI if pyttsx3 is installed. `--install-piper` installs
without prompting.

Flags (also usable for automation):

    python setup_check.py --check                          # checks only, no prompts
    python setup_check.py --list [LANG]                    # list HF voices with sizes
    python setup_check.py --download all|english|LANG|1,3  # download voices
    python setup_check.py --install-piper                  # install piper-tts if missing
    python setup_check.py --dest DIR --force               # other destination / re-download

Downloaded voices land as flat `NAME.onnx` + `NAME.onnx.json` pairs in
`voices\` (existing complete pairs are skipped).

Third-party license declarations (pyttsx3, piper, onnxruntime, voice data)
are collected in `LICENSES.txt`.

## Engines

- All engines are watched simultaneously by default; narrow the list with the
  `engines` config key or `ATOMIC_TTS_ENGINES` (comma-separated).
- `atomic` — watches `%APPDATA%\Atomic Chat\data\threads` (append-only JSONL;
  tail-reads only the new lines).
- `strata` — watches `%USERPROFILE%\.strata\data\chats` (each chat is one JSON
  file rewritten wholesale; the reader re-parses a chat only when its size or
  modification time changed, and speaks only completed replies — anything
  still streaming is skipped until it finishes).
- `hermes` — watches Hermes Agent sessions in `%LOCALAPPDATA%\hermes\state.db`
  (SQLite, opened read-only on every poll, so it is safe while Hermes runs).
  Only completed assistant responses are spoken (rows with
  `finish_reason='stop'`); intermediate tool-turn messages are skipped.
- Unique voices: engines are kept on different voices automatically. When two
  engines would resolve to the same voice (same Piper model, or same SAPI
  name), the later engine is moved to an unused voice and the log explains
  why. Mixed backends (one Piper, one SAPI) are inherently unique.
- Per-session voices (hermes): every Hermes session gets a unique voice while
  the installed voice pool allows it. The newest session uses the configured
  Hermes voice; older concurrent sessions each get a distinct voice from the
  remaining installed voices (minus any voice another engine already uses).
  When more sessions than voices exist, the voices are cycled — sessions then
  share. The SAPI fallback cycles installed SAPI voices the same way.
- Upgrading an existing install: an engine with no recorded messages yet
  baselines silently on the next start — its whole history is marked as seen
  without being re-spoken.

## Settings

First hit wins: per-engine env var, generic env var, per-engine config
section, generic config key, default.

| What               | Env var                          | Config key / section            | Default                                |
|--------------------|----------------------------------|---------------------------------|----------------------------------------|
| Engines            | `ATOMIC_TTS_ENGINES`             | `engines`                       | `atomic, strata, hermes`               |
| SAPI voice         | `ATOMIC_TTS_VOICE`               | `voice`                         | `David`                                |
| SAPI rate          | `ATOMIC_TTS_RATE`                | `rate`                          | `200`                                  |
| Piper executable   | `ATOMIC_TTS_PIPER`               | `piper`                         | unset -> SAPI fallback                 |
| Piper voice        | `ATOMIC_TTS_VOICE_PIPER`         | `voice_piper`                   | first voice found in `voices\`         |
| Atomic threads dir | `ATOMIC_TTS_THREADS`             | `threads_dir`                   | `%APPDATA%\Atomic Chat\data\threads`   |
| Strata chats dir   | `ATOMIC_TTS_STRATA`              | `strata_chats`                  | `%USERPROFILE%\.strata\data\chats`     |
| Strata voice       | `ATOMIC_TTS_STRATA_VOICE`        | `{"strata": {"voice": ...}}`    | same as generic `voice`                |
| Strata Piper voice | `ATOMIC_TTS_STRATA_VOICE_PIPER`  | `{"strata": {"voice_piper": ...}}` | same as generic `voice_piper`        |
| Strata rate        | `ATOMIC_TTS_STRATA_RATE`         | `{"strata": {"rate": ...}}`     | `200`                                  |
| Hermes state.db    | `ATOMIC_TTS_HERMES`              | `hermes_db`                     | `%LOCALAPPDATA%\hermes\state.db`       |
| Hermes voice       | `ATOMIC_TTS_HERMES_VOICE`        | `{"hermes": {"voice": ...}}`    | same as generic `voice`                |
| Hermes Piper voice | `ATOMIC_TTS_HERMES_VOICE_PIPER`  | `{"hermes": {"voice_piper": ...}}` | same as generic `voice_piper`        |
| Hermes rate        | `ATOMIC_TTS_HERMES_RATE`         | `{"hermes": {"rate": ...}}`     | `200`                                  |
| Re-baseline state  | `ATOMIC_TTS_RESET`               | `reset`                         | `false`                                |
| Piper jitter       | `ATOMIC_TTS_JITTER`              | `jitter`                        | `false`                                |
| Runtime data dir   | `ATOMIC_TTS_DATA`                | -                               | `%LOCALAPPDATA%\AtomicTTS`             |
| pyttsx3 libs dir   | `ATOMIC_TTS_LIBS`                | -                               | `%USERPROFILE%\tts-libs`               |

Example `atomic_tts.json` (shipped as `atomic_tts.json.example`; the live
config is gitignored - copy the example, or let `setup_check.py` create one
when it configures Piper):

    {
      "voice_piper": "en_GB-cori-high",
      "engines": ["atomic", "strata", "hermes"],
      "strata": { "voice_piper": "en_US-amy-medium" },
      "hermes": { "voice_piper": "en_US-libritts_r-medium" },
      "jitter": false
    }

## Runtime files

State, log, pid file and spoken-text WAVs live in `%LOCALAPPDATA%\AtomicTTS`
(outside OneDrive sync) unless `ATOMIC_TTS_DATA` overrides it; the start/stop
batch follows the same override for the pid file. Older copies that sat next
to the script are migrated there on first run.

- `atomic_tts_seen.json` — spoken-message ids, namespaced per engine
  (`atomic:<id>` / `strata:<id>` / `hermes:<session>:<row id>`), trimmed in
  place to the most recent 2000.
- `tts_wav\` — one WAV per spoken chunk, named `atomic_chunk_N.wav` /
  `strata_chunk_N.wav` / `hermes_chunk_N.wav`.
- `atomic_tts.log` — rotates at 256 KB (one `.1` backup is kept).
- Only one reader runs at a time; a second launch exits and logs why.

## Other modes

- `python atomic_tts.py --voices` - show the Piper path, detected voices, the
  resolved voice of every active engine, and the hermes per-session voice pool
- `python atomic_tts.py --test "text"` - speak through the configured engine
- `python atomic_tts.py --speak "text"` - same, then exit

## Troubleshooting

- Errors go to `atomic_tts.log` in the runtime data folder.
- A voice missing its `.onnx.json` pair is skipped with a warning.
- A missing engine data folder (or a missing hermes `state.db`) is warned
  about at startup; the other engines keep running.
- If the reader will not start, check the log for a `FATAL:` entry.
- The hermes engine also reads the session you are chatting in aloud,
  including replies generated while you talk to Hermes - that is the
  feature working as designed, not an echo bug.

## Requirements

- Python 3 (standard library only for the Piper path).
- Optional, for the SAPI fallback: `pip install -r requirements.txt`

## License

MIT License - see `LICENSE` (Copyright (c) 2026 Brian D Atkinson).
Third-party component declarations: `LICENSES.txt`.