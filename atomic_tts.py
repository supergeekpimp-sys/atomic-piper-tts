#!/usr/bin/env python
"""Atomic Chat TTS Reader - speaks new chat responses aloud using a local voice.

Polls chat engines and reads each new assistant response aloud (Piper onnx
preferred, pyttsx3/SAPI as fallback). The reader is toggled by
tts_start_stop.bat (double-click to start/stop).

Engines watched simultaneously: "atomic" (Atomic Chat threads), "strata"
(Strata chats in ~/.strata/data/chats) and "hermes" (Hermes Agent sessions in
%LOCALAPPDATA%\\hermes\\state.db). Narrow with the "engines" config key or
ATOMIC_TTS_ENGINES (comma-separated). Per-engine voice/rate via a config
section ({"strata": {"voice_piper": "..."}}) or ATOMIC_TTS_STRATA_VOICE /
ATOMIC_TTS_STRATA_VOICE_PIPER / ATOMIC_TTS_STRATA_RATE; the hermes engine
follows the same ATOMIC_TTS_HERMES_* pattern. Engines are kept on different
voices automatically, and Hermes sessions additionally each get a unique
voice when the installed voice pool allows, so every source is obvious.

Settings (first hit wins): environment variables, then keys of atomic_tts.json
next to this script, then defaults. Generic keys: voice, rate, piper,
voice_piper, threads_dir, strata_chats, reset, jitter, engines, plus the
ATOMIC_TTS_* equivalent of each.

Runtime state (seen/pid/log/wavs) lives in %LOCALAPPDATA%\\AtomicTTS unless
ATOMIC_TTS_DATA overrides it; older copies next to this script are migrated on
first run. ATOMIC_TTS_LIBS overrides the pyttsx3 libs folder.
"""
import os, sys, json, time, re, glob, subprocess, random, ctypes, traceback, sqlite3

# --- Local libs: pyttsx3 + pywin32 (override the folder with ATOMIC_TTS_LIBS) ---
TTS_LIBS = os.environ.get("ATOMIC_TTS_LIBS", os.path.join(os.path.expanduser("~"), "tts-libs"))
if os.path.isdir(TTS_LIBS):
    sys.path.insert(0, TTS_LIBS)
    for sub in ("pywin32_system32", os.path.join("win32", "lib"), "win32"):
        p = os.path.join(TTS_LIBS, sub)
        if os.path.isdir(p) and p not in sys.path:
            sys.path.append(p)  # pywin32 DLL redirect + pywintypes shim live here

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VOICES_DIR = os.path.join(SCRIPT_DIR, "voices")          # drop .onnx + .onnx.json pairs here
CONFIG_FILE = os.path.join(SCRIPT_DIR, "atomic_tts.json")
_local_appdata = os.environ.get("LOCALAPPDATA", "")
# Runtime state lives outside OneDrive-synced folders by default; override with
# ATOMIC_TTS_DATA. Runtime files next to the script are migrated on first run.
DATA_DIR = os.environ.get("ATOMIC_TTS_DATA") or (
    os.path.join(_local_appdata, "AtomicTTS") if _local_appdata else SCRIPT_DIR)
STATE_FILE = os.path.join(DATA_DIR, "atomic_tts_seen.json")
PID_FILE = os.path.join(DATA_DIR, "atomic_tts.pid")
LOG_FILE = os.path.join(DATA_DIR, "atomic_tts.log")
WAV_DIR = os.path.join(DATA_DIR, "tts_wav")
LEGACY_STATE_FILE = os.path.join(SCRIPT_DIR, "atomic_tts_seen.json")
LEGACY_PID_FILE = os.path.join(SCRIPT_DIR, "atomic_tts.pid")
LEGACY_LOG_FILE = os.path.join(SCRIPT_DIR, "atomic_tts.log")
POLL = 0.75
LOG_MAX_BYTES = 256 * 1024
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    pass


def log(msg):
    """Append a timestamped line to atomic_tts.log (rotating at LOG_MAX_BYTES);
    echo only on a real console."""
    line = time.strftime("%Y-%m-%d %H:%M:%S  ") + msg
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            os.replace(LOG_FILE, LOG_FILE + ".1")          # keep one rotated backup
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if sys.stdout is not None and sys.stdout.isatty():
        print(line)


def _load_config():
    """Optional atomic_tts.json next to the script; env vars still win."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            return cfg
        log("WARNING: atomic_tts.json is not a JSON object; ignoring it.")
    except FileNotFoundError:
        return {}
    except ValueError:
        log("WARNING: atomic_tts.json is not valid JSON; ignoring it.")
    except OSError as exc:
        log(f"WARNING: atomic_tts.json unreadable ({exc}); ignoring it.")
    return {}


_cfg = _load_config()


def _setting(name, env_var, default):
    """Env var wins, then atomic_tts.json, then the default."""
    v = os.environ.get(env_var)
    if v:
        return v
    v = _cfg.get(name)
    if v is not None and str(v) != "":
        return str(v)
    return default


APPDATA = os.environ.get("APPDATA", "")
_default_threads = os.path.join(APPDATA, "Atomic Chat", "data", "threads")
VOICE = _setting("voice", "ATOMIC_TTS_VOICE", "David")
RATE_RAW = _setting("rate", "ATOMIC_TTS_RATE", "200")
try:
    RATE = int(RATE_RAW)
except (TypeError, ValueError):
    log(f"WARNING: rate={RATE_RAW!r} is not a number; using 200.")
    RATE = 200
PIPER_EXE = _setting("piper", "ATOMIC_TTS_PIPER", "")
VOICE_PICK = _setting("voice_piper", "ATOMIC_TTS_VOICE_PIPER", "")
THREADS_DIR = _setting("threads_dir", "ATOMIC_TTS_THREADS", _default_threads)
RESET = _setting("reset", "ATOMIC_TTS_RESET", "0").strip().lower() in ("1", "true", "yes")
JITTER = _setting("jitter", "ATOMIC_TTS_JITTER", "0").strip().lower() in ("1", "true", "yes")

def find_voices():
    """Complete Piper voices (.onnx WITH a paired .onnx.json): <script>\voices
    first, then alongside piper.exe. Returns (voices, incomplete) where
    incomplete lists .onnx files whose config pair is missing."""
    found, incomplete = {}, []
    for d in (VOICES_DIR, os.path.dirname(PIPER_EXE) if PIPER_EXE else ""):
        if not d or not os.path.isdir(d):
            continue
        for f in sorted(glob.glob(os.path.join(d, "*.onnx"))):
            name = os.path.basename(f)[:-len(".onnx")]
            if name in found:
                continue                          # first hit wins (voices dir priority)
            if os.path.isfile(f + ".json"):       # .onnx.json config pair
                found[name] = f
            elif name not in incomplete:
                incomplete.append(name)
    return found, incomplete

def resolve_piper_model(pick):
    """Resolve a voice selector to a Piper model path (shared by all engines)."""
    voices, incomplete = find_voices()
    if not voices:
        if incomplete:
            log(f"WARNING: every voice is missing its .onnx.json pair: {', '.join(incomplete)}")
        return None, []
    names = list(voices)
    norm = lambda n: n.lower().replace("-", "_")
    if pick:
        # tolerate hyphens/underscores and case when matching voice names
        p = pick.lower().replace("-", "_")
        exact = [n for n in names if norm(n) == p]
        if exact:
            return voices[exact[0]], names
        partial = [n for n in names if p in norm(n)]
        if partial:
            if len(partial) > 1:
                log(f"WARNING: voice selector {pick!r} is ambiguous "
                    f"({', '.join(partial)}); using {partial[0]!r}.")
            return voices[partial[0]], names
        # allow full path override
        if os.path.isfile(pick):
            return pick, names
        # maybe it named a voice whose .onnx.json pair is missing
        inc = [n for n in incomplete if norm(n) == p or p in norm(n)]
        if inc:
            log(f"WARNING: voice {inc[0]!r} exists but its .onnx.json pair is missing; using SAPI.")
        else:
            log(f"WARNING: voice selector {pick!r} matched nothing.")
        return None, names
    first = next(iter(voices))
    return voices[first], names

piper_model, available_voices = (None, [])
if PIPER_EXE:
    piper_model, available_voices = resolve_piper_model(VOICE_PICK)


# ---- Engines ---------------------------------------------------------------
# Which chat engines to watch. Both by default; narrow via config "engines"
# or ATOMIC_TTS_ENGINES (comma-separated). Each engine gets its own voice/rate
# (per-engine config section or ATOMIC_TTS_<ENGINE>_* env vars); when both are
# active they are kept on different voices so the speech source is obvious.

def _engines_list():
    env = os.environ.get("ATOMIC_TTS_ENGINES")
    if env:
        return [e.strip().lower() for e in env.split(",") if e.strip()]
    v = _cfg.get("engines")
    if isinstance(v, str):
        return [e.strip().lower() for e in v.split(",") if e.strip()]
    if isinstance(v, list):
        return [str(e).strip().lower() for e in v if str(e).strip()]
    return ["atomic", "strata", "hermes"]


ENGINES = _engines_list()
_unknown = [e for e in ENGINES if e not in ("atomic", "strata", "hermes")]
if _unknown:
    log(f"WARNING: unknown engine(s) {', '.join(_unknown)}; ignoring.")
    ENGINES = [e for e in ENGINES if e not in _unknown]
if not ENGINES:
    ENGINES = ["atomic", "strata", "hermes"]

STRATA_DIR = _setting("strata_chats", "ATOMIC_TTS_STRATA",
                      os.path.join(os.path.expanduser("~"), ".strata", "data", "chats"))


def _engine_setting(engine, key, env_var, gen_env, gen_key, default=""):
    """Per-engine env var -> per-engine config section -> generic setting -> default."""
    v = os.environ.get(env_var)
    if v:
        return v
    sec = _cfg.get(engine)
    if isinstance(sec, dict):
        v = sec.get(key)
        if v is not None and str(v) != "":
            return str(v)
    v = os.environ.get(gen_env)
    if v:
        return v
    v = _cfg.get(gen_key)
    if v is not None and str(v) != "":
        return str(v)
    return default


ENGINE_CFG = {}
if "atomic" in ENGINES:
    ENGINE_CFG["atomic"] = {"name": "atomic", "voice": VOICE, "rate": RATE,
                            "voice_piper": VOICE_PICK, "piper_exe": PIPER_EXE,
                            "piper_model": piper_model}
if "strata" in ENGINES:
    s_voice = _engine_setting("strata", "voice", "ATOMIC_TTS_STRATA_VOICE",
                              "ATOMIC_TTS_VOICE", "voice", "David")
    s_rate_raw = _engine_setting("strata", "rate", "ATOMIC_TTS_STRATA_RATE",
                                 "ATOMIC_TTS_RATE", "rate", "200")
    try:
        s_rate = int(s_rate_raw)
    except (TypeError, ValueError):
        log(f"WARNING: strata rate={s_rate_raw!r} is not a number; using 200.")
        s_rate = 200
    s_vp = _engine_setting("strata", "voice_piper", "ATOMIC_TTS_STRATA_VOICE_PIPER",
                           "ATOMIC_TTS_VOICE_PIPER", "voice_piper", "")
    s_model = None
    if PIPER_EXE:
        s_model, _ = resolve_piper_model(s_vp)
    ENGINE_CFG["strata"] = {"name": "strata", "voice": s_voice, "rate": s_rate,
                            "voice_piper": s_vp, "piper_exe": PIPER_EXE,
                            "piper_model": s_model}

HERMES_DB = _setting("hermes_db", "ATOMIC_TTS_HERMES",
                     os.path.join(_local_appdata, "hermes", "state.db")
                     if _local_appdata else os.path.expanduser("~\\.hermes\\state.db"))

if "hermes" in ENGINES:
    h_voice = _engine_setting("hermes", "voice", "ATOMIC_TTS_HERMES_VOICE",
                              "ATOMIC_TTS_VOICE", "voice", "David")
    h_rate_raw = _engine_setting("hermes", "rate", "ATOMIC_TTS_HERMES_RATE",
                                 "ATOMIC_TTS_RATE", "rate", "200")
    try:
        h_rate = int(h_rate_raw)
    except (TypeError, ValueError):
        log(f"WARNING: hermes rate={h_rate_raw!r} is not a number; using 200.")
        h_rate = 200
    h_vp = _engine_setting("hermes", "voice_piper", "ATOMIC_TTS_HERMES_VOICE_PIPER",
                           "ATOMIC_TTS_VOICE_PIPER", "voice_piper", "")
    h_model = None
    if PIPER_EXE:
        h_model, _ = resolve_piper_model(h_vp)
    ENGINE_CFG["hermes"] = {"name": "hermes", "voice": h_voice, "rate": h_rate,
                            "voice_piper": h_vp, "piper_exe": PIPER_EXE,
                            "piper_model": h_model, "per_session_voices": True}


def _different_sapi_voice(current):
    """First installed SAPI voice whose name differs from `current` (or None)."""
    try:
        import pyttsx3
        names = [v.name or "" for v in pyttsx3.init().getProperty("voices")]
    except Exception:
        return None
    cand = [n for n in names if current.lower() not in n.lower()]
    return cand[0] if cand else None


def enforce_unique_voices():
    """Keep the engines' configured voices distinct so the speech source is obvious.

    Same Piper model or same SAPI name across engines -> move the later engine
    to an unused voice and log why. Mixed backends (one Piper, one SAPI) are
    inherently unique. Hermes sessions additionally each get a unique voice via
    _hermes_voice_for when the installed voice pool allows it.
    """
    if len(ENGINE_CFG) < 2:
        return
    used_piper, used_sapi = {}, {}
    for name, e in ENGINE_CFG.items():
        if e["piper_exe"] and e["piper_model"]:
            coll = [n for n, p in used_piper.items() if p == e["piper_model"]]
            if coll:
                voices, _ = find_voices()
                cand = next((n for n in voices if voices[n] not in used_piper.values()), None)
                if cand:
                    log(f"WARNING: {name} voice collides with {coll[0]} "
                        f"({os.path.basename(e['piper_model'])!r}); using {cand!r} instead.")
                    e["voice_piper"] = cand
                    e["piper_model"] = voices[cand]
                else:
                    log(f"WARNING: no unused Piper voice left; {name} shares one anyway.")
            used_piper[name] = e["piper_model"]
        else:
            coll = [n for n, v in used_sapi.items() if v.lower() == e["voice"].lower()]
            if coll:
                alt = _different_sapi_voice(e["voice"])
                if alt:
                    log(f"WARNING: {name} SAPI voice collides with {coll[0]} ({e['voice']!r}); "
                        f"using a different voice.")
                    e["voice"] = alt
                else:
                    log(f"WARNING: no alternative SAPI voice found; {name} shares one anyway.")
            used_sapi[name] = e["voice"]


enforce_unique_voices()


def _sapi_names():
    """Installed SAPI voice names (empty list if pyttsx3 is unavailable)."""
    try:
        import pyttsx3
        return [v.name or "" for v in pyttsx3.init().getProperty("voices")]
    except Exception:
        return []


def _assign_unique_voice(sorted_names, default, reserved, rank):
    """Pick a voice name for one session; rank 0 is the newest session.

    The newest session uses `default` (the engine's configured voice) when it
    is free; older concurrent sessions cycle the remaining voices, so every
    session gets a distinct voice while the installed pool allows it. When the
    pool is exhausted the sessions share voices - the documented fallback.
    `reserved` is a set of names already taken by other engines (lowercased).
    """
    reserved = {r.lower() for r in reserved}
    names = [n for n in sorted_names if n.lower() not in reserved]
    if default and default.lower() not in reserved:
        if rank == 0:
            return default
        for n in list(names):
            if n.lower() == default.lower():
                names.remove(n)
    if not names:
        return default or (sorted_names[0] if sorted_names else "")
    return names[rank % len(names)]


def _hermes_voice_for(session_id):
    """Unique voice for one Hermes session.

    The newest session gets the configured Hermes voice; older concurrent
    sessions each get a distinct voice from the installed pool (minus any
    voice another engine already uses). Voice selection never collides with
    the atomic/strata engines.
    """
    ecfg = ENGINE_CFG["hermes"]
    order = list(_hermes_sessions)          # first-activity order, set by scan_hermes
    rank = (len(order) - 1 - order.index(session_id)) if session_id in order else len(order)
    if ecfg["piper_exe"] and ecfg["piper_model"]:
        installed, _ = find_voices()
        reserved_paths = {e["piper_model"] for n, e in ENGINE_CFG.items()
                          if n != "hermes" and e["piper_model"]}
        reserved = {n for n, p in installed.items() if p in reserved_paths}
        default = next((n for n, p in installed.items() if p == ecfg["piper_model"]),
                       ecfg["voice_piper"] or "")
        return _assign_unique_voice(sorted(installed), default, reserved, rank)
    reserved = {e["voice"].lower() for n, e in ENGINE_CFG.items() if n != "hermes"}
    return _assign_unique_voice(_sapi_names(), ecfg["voice"].lower(), reserved, rank)


def _hermes_ecfg_for(session_id):
    """Copy of the Hermes engine config with that session's unique voice applied."""
    ecfg = dict(ENGINE_CFG["hermes"])
    sel = _hermes_voice_for(session_id)
    if ecfg["piper_exe"] and ecfg["piper_model"]:
        installed, _ = find_voices()
        if sel in installed:
            ecfg["voice_piper"] = sel
            ecfg["piper_model"] = installed[sel]
    elif sel:
        ecfg["voice"] = sel
    return ecfg


# Arrow/bullet glyphs that clutter speech (strip or replace with a spoken word):
_ARROW_RE = re.compile(r"[\u2190-\u2193\u2194-\u21FF\u2796\u2B06\u2B07]")  # arrows incl. ←↑→↓↔ etc.
_BULLET_LEAD_RE = re.compile(r"^\s*[•▪▸►‣⁃]\s+", flags=re.M)                    # bullet at line start
_BULLET_MID_RE = re.compile(r"[•▪▸►‣⁃]\s+(?=\S)")                                 # bullet mid-line (before a word)

def strip_markdown(text):
    text = re.sub(r"```.*?```", lambda m: " Code block. ", text, flags=re.S)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*]\s+", "", text, flags=re.M)          # markdown - / * bullets
    text = _BULLET_LEAD_RE.sub("", text)                            # drop bullets at line start
    text = _BULLET_MID_RE.sub("", text)                             # drop mid-line bullet glyphs
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", text, flags=re.S)
    text = re.sub(r"^\s*\|.*\|\s*$", " ", text, flags=re.M)
    text = re.sub(r"!\[(.*?)\]\(.*?\)", " ", text)           # images: drop entirely
    text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
    text = re.sub(r"^\s*>+\s?", "", text, flags=re.M)         # blockquote markers
    # Arrows: leading-on-a-line ones drop entirely; mid-line become a short pause.
    text = re.sub(r"^\s*[\u2190-\u21FF]\s*", "", text, flags=re.M)   # drop line-leading arrows
    text = _ARROW_RE.sub(" then ", text)                                # remaining mid-line arrows -> "then"
    # Em/en dashes: Piper reads them as "circumflex"/"minus". Replace with a spoken pause.
    text = re.sub(r"\u2014", ",", text)                                   # em dash -> comma (pause)
    text = re.sub(r"\u2013", "-", text)                                    # en dash -> hyphen
    # Colons: Piper reads them as "colon" — replace with a pause or drop entirely.
    text = re.sub(r"(?<=\w):(?=\s)", ",", text)                          # word-boundary colon -> comma (pause)
    text = re.sub(r":(?=\s)", "", text)                                    # remaining colons -> drop
    # Ellipses: Piper reads them as three separate periods. Replace with a comma (pause),
    # then clean up any stray period left next to the replacement:
    text = re.sub(r"(?<!\w)\.{2,}(?!\.)", ",", text)                       # ... -> ,  (ellipsis pause)
    text = re.sub(r"\.?,(?=\s|$)", "", text)                                  # ",." or ".," at end/mid-sentence -> ","
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()

def chunk(text, size=280):
    out, buf = [], ""
    for sentence in re.split(r"(?<=[.!?\n])\s+", text):
        if len(sentence) > size:
            # over-long sentence: flush the buffer, then hard-wrap at word
            # boundaries so a single run-on sentence still gets spoken
            if buf:
                out.append(buf.strip())
                buf = ""
            for w in sentence.split(" "):
                if buf and len(buf) + 1 + len(w) > size:
                    out.append(buf)
                    buf = w
                else:
                    buf = (buf + " " + w).strip()
                while len(buf) > size:        # one very long token: force split
                    out.append(buf[:size])
                    buf = buf[size:]
            continue
        if len(buf) + len(sentence) > size and buf:
            out.append(buf.strip()); buf = sentence
        else:
            buf = (buf + " " + sentence).strip()
    if buf:
        out.append(buf.strip())
    return [c for c in out if c]

def _mci_send(cmd):
    """MCI needs ASCII bytes - str silently fails with error 292."""
    buf = ctypes.create_string_buffer(256)
    rc = ctypes.windll.winmm.mciSendStringA(cmd.encode("ascii", errors="replace"), buf, 256, None)
    if rc:
        ebuf = ctypes.create_string_buffer(256)
        ctypes.windll.winmm.mciGetErrorStringA(rc, ebuf, 256)
        log(f"[MCI] {cmd!r} -> error {rc}: {ebuf.value.decode(errors='replace')}")
    return buf.value.decode(errors="replace")

_piper_dev = "atomicpiper"

_dev_open = False  # track whether our alias is currently open

def play_wav(wav_path):
    """Play a WAV file through Windows' built-in MCI waveaudio device."""
    global _dev_open
    if _dev_open:
        _mci_send("close " + _piper_dev)                     # reset in case of leftovers
    _mci_send(f'open "{wav_path}" alias {_piper_dev}')         # open the actual file under our alias
    _dev_open = True
    _mci_send(f"play {_piper_dev} wait")                      # blocking playback


_engines = {}   # (voice, rate) -> pyttsx3 engine, one cached per engine config


def make_pyttsx3(voice, rate):
    key = (voice.lower(), rate)
    if key in _engines:
        return _engines[key]
    import pyttsx3
    eng = pyttsx3.init()
    for v in eng.getProperty("voices"):
        if voice.lower() in (v.name or "").lower() or voice == "":
            eng.setProperty("voice", v.id); break
    eng.setProperty("rate", rate)
    _engines[key] = eng
    return eng

def speak_fallback(text, ecfg):
    """Blocking speech: pyttsx3's runAndWait drives the COM loop until done."""
    try:
        import pyttsx3
    except ImportError:
        log("pyttsx3 not installed. Run: python -m pip install pyttsx3")
        sys.exit(1)
    eng = make_pyttsx3(ecfg["voice"], ecfg["rate"])
    for c in chunk(text):
        eng.say(c)
    # runAndWait blocks until the last utterance finishes speaking:
    try:
        eng.runAndWait()
    except RuntimeError:
        pass


def piper_synth(chunk_text, wav_path, ecfg):
    """Run piper.exe on one text chunk -> WAV file. Returns True if a valid WAV exists."""
    # Piper's own defaults are used unless jitter is enabled (ATOMIC_TTS_JITTER /
    # config "jitter"): random scales add variety but audible speed variance.
    cmd = [ecfg["piper_exe"], "-m", ecfg["piper_model"], "-f", wav_path]
    if JITTER:
        cmd += ["--length-scale", str(round(random.uniform(0.75, 1.25), 3)),
                "--noise-scale", str(round(random.uniform(0.667, 1.00), 3)),
                "--noise-w-scale", str(round(random.uniform(0.667, 1.00), 3))]
    try:
        subprocess.run(cmd, input=chunk_text.encode("utf-8"), capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        log("WARNING: piper timed out after 120s; skipping this chunk.")
        return False
    except OSError as exc:
        log(f"WARNING: piper failed to run: {exc}")
        return False
    # Trust the output file over piper's exit code (it sometimes returns non-zero on warnings):
    return os.path.exists(wav_path) and os.path.getsize(wav_path) > 1000

def speak(text, ecfg=None):
    if ecfg is None:
        ecfg = ENGINE_CFG.get("atomic") or next(iter(ENGINE_CFG.values()))
    text = strip_markdown(text)
    if not text:
        return
    log(f"[SPEAK:{ecfg['name']}] {text[:80]}...")
    if ecfg["piper_exe"] and ecfg["piper_model"]:
        wav_dir = WAV_DIR
        os.makedirs(wav_dir, exist_ok=True)
        for i, c in enumerate(chunk(text, 600)):
            wav_path = os.path.join(wav_dir, f"{ecfg['name']}_chunk_{i}.wav")
            if piper_synth(c, wav_path, ecfg):
                play_wav(wav_path)
    else:
        speak_fallback(text, ecfg)

SEEN_MAX = 2000

def load_seen():
    """Seen map "engine:mid" -> ts. Bare legacy keys are treated as atomic;
    a legacy plain-list file is accepted too."""
    if RESET:
        return {}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {(k if ":" in str(k) else "atomic:" + str(k)): v
                        for k, v in data.items()}
            if isinstance(data, list):                 # legacy list format
                return {"atomic:" + str(mid): 0 for mid in data}
        except (OSError, ValueError) as exc:
            log(f"WARNING: state file unreadable ({exc!r}); starting fresh.")
    return {}

def save_seen(seen):
    """Persist seen ids, trimming IN PLACE to the most recent SEEN_MAX entries."""
    if len(seen) > SEEN_MAX:
        excess = len(seen) - SEEN_MAX
        for mid, _ts in sorted(seen.items(), key=lambda kv: kv[1])[:excess]:
            del seen[mid]
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(seen, f)
    os.replace(tmp, STATE_FILE)

def extract_text(msg):
    parts = []
    content = msg.get("content")
    if not isinstance(content, list):
        return ""
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            val = block.get("text")
            if isinstance(val, str):                  # plain-string form
                if val:
                    parts.append(val)
            elif isinstance(val, dict):               # {"value": "..."} form
                v = val.get("value") or ""
                if v:
                    parts.append(v)
    return "\n".join(parts)

_file_cache = {}   # messages.jsonl path -> [size, mtime_ns, consumed_bytes]


def _read_appended_lines(path):
    """Complete lines appended since the last scan (byte-offset cache).

    Unchanged files (same size AND mtime) are skipped entirely; a file that
    grew is tail-read (append-only assumption - Atomic Chat appends lines);
    a shrunk or same-size-but-changed file is re-read in full. A partial
    trailing line is held back until terminated. Returns None on read error.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    cached = _file_cache.get(path)
    if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
        return []                                   # unchanged since last scan
    if cached is not None and st.st_size > cached[0]:
        offset = cached[2]                          # grew: read only appended bytes
    else:
        offset = 0                                  # rewritten/shrunk: full re-read
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read()
    except OSError:
        return None
    cut = raw.rfind(b"\n")
    consumed = (cut + 1) if cut != -1 else 0        # hold back a partial trailing line
    _file_cache[path] = [st.st_size, st.st_mtime_ns, offset + consumed]
    return raw[:consumed].decode("utf-8", errors="replace").splitlines()


def scan_atomic(seen):
    """Atomic Chat: new completed assistant messages (append-only JSONL).

    Returns (engine, ts, mid, text) tuples.
    """
    fresh = []
    paths = set(glob.glob(os.path.join(THREADS_DIR, "*", "messages.jsonl")))
    for stale in list(_file_cache):
        if stale not in paths:
            del _file_cache[stale]                  # thread closed or renamed
    for mj in sorted(paths):
        lines = _read_appended_lines(mj)
        if not lines:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if (msg.get("role") == "assistant" and msg.get("status") == "ready"
                    and (msg.get("completed_at") or 0) > 0):
                mid = msg.get("id")
                if mid and f"atomic:{mid}" not in seen:
                    fresh.append(("atomic", msg.get("created_at") or 0, mid, extract_text(msg)))
    return fresh


# Strata rewrites each chat JSON wholesale on every change, so per-line tail
# reads don't apply: re-parse the whole file whenever its size/mtime changes.
_strata_cache = {}   # chat json path -> [size, mtime_ns]


def _iso_to_epoch(s):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0


def scan_strata(seen):
    """Strata: new completed assistant messages (whole-file JSON rewrite)."""
    fresh = []
    paths = set(glob.glob(os.path.join(STRATA_DIR, "s_*.json")))
    for stale in list(_strata_cache):
        if stale not in paths:
            del _strata_cache[stale]                # chat deleted or renamed
    for cp in sorted(paths):
        try:
            st = os.stat(cp)
        except OSError:
            continue
        cached = _strata_cache.get(cp)
        if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            continue                                # unchanged since last scan
        try:
            with open(cp, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue                                # mid-write or corrupt: retry next poll
        _strata_cache[cp] = [st.st_size, st.st_mtime_ns]
        messages = (data.get("session") or {}).get("messages") or []
        for msg in messages:
            if msg.get("role") != "assistant" or msg.get("streaming"):
                continue                            # still generating
            mid = msg.get("id")
            if not mid or f"strata:{mid}" in seen:
                continue
            content = msg.get("content")
            text = content if isinstance(content, str) else extract_text(msg)
            if text:
                fresh.append(("strata", _iso_to_epoch(msg.get("at")), mid, text))
    return fresh


# Hermes keeps every session in one SQLite database (state.db, WAL mode), so
# the adapter opens it read-only each poll and filters by seen ids. Completed
# assistant responses are the rows with finish_reason='stop'.
_hermes_sessions = []      # session ids in first-activity order (drives voices)
_hermes_db_warned = False


def scan_hermes(seen):
    """Hermes Agent: new completed assistant responses (read-only SQLite poll).

    Returns (engine, ts, mid, text) tuples; mid = "<session_id>:<row id>" so
    the session id can drive per-session voice assignment. Only rows with
    role='assistant' and finish_reason='stop' are spoken (final answers;
    intermediate tool-turn messages are skipped).
    """
    global _hermes_db_warned
    fresh = []
    if not os.path.isfile(HERMES_DB):
        if not _hermes_db_warned:
            log(f"WARNING: hermes state.db not found: {HERMES_DB}")
            _hermes_db_warned = True
        return fresh
    try:
        con = sqlite3.connect(f"file:{HERMES_DB}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        if not _hermes_db_warned:
            log(f"WARNING: hermes state.db unavailable ({exc}); retrying.")
            _hermes_db_warned = True
        return fresh
    try:
        _hermes_sessions[:] = [r[0] for r in con.execute(
            "SELECT session_id FROM messages GROUP BY session_id "
            "ORDER BY MIN(timestamp), session_id")]
        for rid, sid, ts, content in con.execute(
                "SELECT id, session_id, timestamp, content FROM messages "
                "WHERE role='assistant' AND finish_reason='stop' ORDER BY id"):
            if not content or not content.strip():
                continue
            mid = f"{sid}:{rid}"
            if f"hermes:{sid}:{rid}" not in seen:
                fresh.append(("hermes", ts or 0, mid, content))
    except sqlite3.Error:
        pass                                # locked or mid-write: retry next poll
    finally:
        con.close()
    return fresh


def scan_all(seen):
    """New assistant messages from every active engine, oldest first."""
    fresh = []
    if "atomic" in ENGINE_CFG:
        fresh += scan_atomic(seen)
    if "strata" in ENGINE_CFG:
        fresh += scan_strata(seen)
    if "hermes" in ENGINE_CFG:
        fresh += scan_hermes(seen)
    fresh.sort(key=lambda x: x[1])
    return fresh

def voices_debug():
    print("PIPER_EXE:", PIPER_EXE or "(not set)")
    v, incomplete = find_voices()
    print("voices found:", list(v.keys()) or "(none)")
    if incomplete:
        print("incomplete (missing .onnx.json pair):", ", ".join(incomplete))
    for name, ecfg in ENGINE_CFG.items():
        if ecfg["piper_model"]:
            print(f"engine {name}: Piper, voice {os.path.basename(ecfg['piper_model'])!r} "
                  f"(selector {ecfg['voice_piper']!r})")
        else:
            print(f"engine {name}: SAPI, voice {ecfg['voice']!r}, rate {ecfg['rate']}")
    ecfg_h = ENGINE_CFG.get("hermes")
    if ecfg_h and ecfg_h.get("per_session_voices"):
        installed, _ = find_voices()
        reserved_paths = {e["piper_model"] for n, e in ENGINE_CFG.items()
                          if n != "hermes" and e["piper_model"]}
        pool = [n for n, p in sorted(installed.items()) if p not in reserved_paths]
        print(f"engine hermes: per-session voice assignment; pool of {len(pool)}: "
              f"{', '.join(pool) or '(none)'}")
    if PIPER_EXE and not os.path.isfile(PIPER_EXE):
        print("WARNING: ATOMIC_TTS_PIPER points at a missing file!")

def test():
    if PIPER_EXE and available_voices:
        names = ", ".join(available_voices)
        print(f"Available Piper voices: {names}")
        if piper_model is None:
            print(f"WARNING: ATOMIC_TTS_VOICE_PIPER={VOICE_PICK!r} matched nothing; using SAPI.")
    speak("Atomic Chat reader online. Testing one two three.")

def pid_alive(pid):
    """True if a process with this PID currently exists (Windows)."""
    if pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def ensure_single_instance():
    """Exit if another live reader is running; otherwise claim the pid file.

    The pid file is created with O_EXCL so two near-simultaneous launches
    cannot both win; a stale pid file (dead process) is taken over.
    """
    for _attempt in (0, 1):
        try:
            fd = os.open(PID_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            old_pid = None
            try:
                with open(PID_FILE) as f:
                    old_pid = int(f.read().strip())
            except (OSError, ValueError):
                pass
            if old_pid and old_pid != os.getpid() and pid_alive(old_pid):
                log(f"Another TTS reader is already running (PID {old_pid}); exiting.")
                sys.exit(0)
            try:
                os.unlink(PID_FILE)                     # stale pid file -> take over
            except OSError:
                sys.exit(0)
            continue
        else:
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return


def migrate_legacy_state():
    """One-time move of runtime files that lived next to the script."""
    for old, new in ((LEGACY_STATE_FILE, STATE_FILE),
                     (LEGACY_LOG_FILE, LOG_FILE),
                     (LEGACY_PID_FILE, PID_FILE)):
        try:
            if os.path.isfile(old) and not os.path.exists(new):
                os.makedirs(os.path.dirname(new), exist_ok=True)
                os.replace(old, new)
        except OSError:
            pass    # locked or other drive: leave it where it was


def main():
    migrate_legacy_state()
    if len(sys.argv) > 1 and sys.argv[1] == "--voices":
        return voices_debug()
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        return test()
    if len(sys.argv) >= 3 and sys.argv[1] == "--speak":
        return speak(" ".join(sys.argv[2:]))

    # Single-instance guard + pid file (tts_start_stop.bat stops us via it):
    ensure_single_instance()

    seen = load_seen()
    if not os.path.exists(STATE_FILE):
        for engine, ts, mid, _ in scan_all(seen):
            seen[f"{engine}:{mid}"] = ts
        save_seen(seen)
        log("First run: baseline set. Watching for new responses...")
    else:
        # An engine with no seen keys yet (e.g. strata added to an existing
        # install) baselines silently instead of re-speaking its whole history.
        for name in ENGINE_CFG:
            prefix = name + ":"
            if not any(k.startswith(prefix) for k in seen):
                n = 0
                scan = {"atomic": scan_atomic, "strata": scan_strata,
                        "hermes": scan_hermes}[name]
                for engine, ts, mid, _ in scan(seen):
                    seen[f"{engine}:{mid}"] = ts
                    n += 1
                save_seen(seen)
                log(f"{name}: baseline set ({n} messages); watching for new responses.")

    for name, ecfg in ENGINE_CFG.items():
        backend = (f"Piper ({os.path.basename(ecfg['piper_model'])})" if ecfg["piper_model"]
                   else f"SAPI ({ecfg['voice']})")
        if name == "atomic":
            watch, ok = THREADS_DIR, os.path.isdir(THREADS_DIR)
        elif name == "strata":
            watch, ok = STRATA_DIR, os.path.isdir(STRATA_DIR)
        else:
            watch, ok = HERMES_DB, os.path.isfile(HERMES_DB)
        if not ok:
            log(f"WARNING: {name} engine data source not found: {watch}")
        log(f"engine {name}: {backend} | watching {watch}")
    while True:
        try:
            fresh = scan_all(seen)
            for engine, ts, mid, text in fresh:
                seen[f"{engine}:{mid}"] = ts
                save_seen(seen)
                ecfg = ENGINE_CFG[engine]
                if engine == "hermes" and ecfg.get("per_session_voices"):
                    ecfg = _hermes_ecfg_for(mid.rsplit(":", 1)[0])
                speak(text, ecfg)
        except Exception:
            # Never let one bad cycle kill the daemon; retry on the next poll.
            log("ERROR in polling loop (continuing):\n" + traceback.format_exc().rstrip())
            time.sleep(2)
        time.sleep(POLL)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("FATAL:\n" + traceback.format_exc().rstrip())
        raise
