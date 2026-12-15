#!/usr/bin/env python3
"""Atomic TTS Reader setup check.

Verifies the system requirements (Python version, Piper executable, voice
files, optional pyttsx3 fallback, data folders, runtime state dir) and can
download Piper voices from the Hugging Face rhasspy/piper-voices repository.

Usage:
  python setup_check.py                     interactive: check, then offer a voice download
  python setup_check.py --check             checks only, no prompts
  python setup_check.py --list [LANG]       list available HF voices (optionally one language)
  python setup_check.py --download SEL      download voices: all | english | LANG | names/numbers
  python setup_check.py --dest DIR          download destination (default: voices\\ next to this script)
  python setup_check.py --force             re-download even if a complete pair already exists
  python setup_check.py --install-piper     install piper-tts if missing, then exit

Exit code: 0 when no check failed, 1 otherwise. Standard library only.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(SCRIPT_DIR, "atomic_tts.json")
VOICES_DIR = os.path.join(SCRIPT_DIR, "voices")
BAT_FILE = os.path.join(SCRIPT_DIR, "tts_start_stop.bat")

HF_API = "https://huggingface.co/api/models/rhasspy/piper-voices?blobs=true"
HF_RAW = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
UA = "atomic-tts-setup-check"

MIN_PY = (3, 8)

_OK, _WARN, _FAIL = "OK", "WARN", "FAIL"
_MARK = {_OK: "[OK]  ", _WARN: "[WARN]", _FAIL: "[FAIL]"}


# ---------------------------------------------------------------- config ----

def _load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


_CFG = _load_config()


def _setting(name, env_var, default):
    v = os.environ.get(env_var)
    if v:
        return v
    v = _CFG.get(name)
    if v:
        return str(v)
    return default


def _local_appdata():
    return os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")


def _paths():
    threads = _setting("threads_dir", "ATOMIC_TTS_THREADS",
                       os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                                    "Atomic Chat", "data", "threads"))
    strata = _setting("strata_chats", "ATOMIC_TTS_STRATA",
                      os.path.join(os.path.expanduser("~"), ".strata", "data", "chats"))
    hermes = _setting("hermes_db", "ATOMIC_TTS_HERMES",
                      os.path.join(_local_appdata(), "hermes", "state.db"))
    data = _setting("", "ATOMIC_TTS_DATA", os.path.join(_local_appdata(), "AtomicTTS"))
    return threads, strata, hermes, data


def _engines():
    env = os.environ.get("ATOMIC_TTS_ENGINES")
    if env:
        return [e.strip() for e in env.split(",") if e.strip()]
    eng = _CFG.get("engines")
    if isinstance(eng, list) and eng:
        return [str(e) for e in eng]
    return ["atomic", "strata", "hermes"]


# ---------------------------------------------------------------- checks ----

def check_python():
    vi = sys.version_info
    label = f"Python {vi.major}.{vi.minor}.{vi.micro}"
    if (vi.major, vi.minor) >= MIN_PY:
        return _OK, f"{label} (requires >= {MIN_PY[0]}.{MIN_PY[1]})"
    return _FAIL, f"{label} is too old (requires >= {MIN_PY[0]}.{MIN_PY[1]})"


def check_piper():
    exe = os.environ.get("ATOMIC_TTS_PIPER") or _CFG.get("piper") or shutil.which("piper")
    if not exe:
        return _FAIL, ("Piper executable not found. Set ATOMIC_TTS_PIPER or the "
                       '"piper" key in atomic_tts.json, or install it with '
                       "--install-piper (or accept the install prompt)."), None
    if not os.path.isfile(exe):
        return _FAIL, f"Piper executable does not exist: {exe}", exe
    if not os.access(exe, os.X_OK):
        return _FAIL, f"Piper executable is not executable: {exe}", exe
    detail = exe
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            detail += f"  ({(r.stdout or r.stderr).strip().splitlines()[0]})"
    except (OSError, subprocess.SubprocessError, IndexError):
        pass
    return _OK, detail, exe


def check_voices():
    if not os.path.isdir(VOICES_DIR):
        return _FAIL, f"voices folder missing: {VOICES_DIR} (use --download to fetch some)"
    names = sorted(n for n in os.listdir(VOICES_DIR) if n.endswith(".onnx"))
    complete = [n for n in names if os.path.isfile(os.path.join(VOICES_DIR, n + ".json"))]
    if not complete:
        return _FAIL, (f"no complete .onnx + .onnx.json pairs in {VOICES_DIR} "
                       f"({len(names)} orphan .onnx files). Use --download to fetch voices.")
    return _OK, f"{len(complete)} complete voice pair(s) in {VOICES_DIR}"


def check_pyttsx3():
    try:
        import pyttsx3  # noqa: F401
        return _OK, "pyttsx3 installed (SAPI fallback available)"
    except ImportError:
        return _WARN, ("pyttsx3 not installed (optional SAPI fallback). "
                       "Install with: python -m pip install pyttsx3")


def check_data_sources():
    threads, strata, hermes, _ = _paths()
    engines = _engines()
    missing = []
    if "atomic" in engines and not os.path.isdir(threads):
        missing.append(f"atomic threads: {threads}")
    if "strata" in engines and not os.path.isdir(strata):
        missing.append(f"strata chats: {strata}")
    if "hermes" in engines and not os.path.isfile(hermes):
        missing.append(f"hermes state.db: {hermes}")
    if missing:
        return _WARN, "engine data not present yet: " + "; ".join(missing)
    return _OK, f"engine data present ({', '.join(engines)})"


def check_state_dir():
    _, _, _, data = _paths()
    try:
        os.makedirs(data, exist_ok=True)
        probe = os.path.join(data, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
    except OSError as exc:
        return _FAIL, f"runtime state dir not writable: {data} ({exc})"
    return _OK, f"runtime state dir writable: {data}"


def check_bat():
    if not os.path.isfile(BAT_FILE):
        return _WARN, f"tts_start_stop.bat missing: {BAT_FILE}"
    with open(BAT_FILE, "rb") as f:
        blob = f.read()
    if b"\r\n" not in blob:
        return _WARN, "tts_start_stop.bat has no CRLF line endings (cmd may misparse it)"
    return _OK, "tts_start_stop.bat present (CRLF ok)"


def run_checks(quiet=False):
    if not quiet:
        print("Atomic TTS Reader - setup check")
        print("=" * 40)
    results = []
    if sys.platform != "win32":
        results.append((_WARN, "Windows", "not on Windows - MCI playback, SAPI and the "
                                          "start/stop batch are Windows-only; checks continue"))
    else:
        results.append((_OK, "Windows", "supported platform"))
    results.append((check_python()[0], "Python", check_python()[1]))
    p_status, p_detail, _ = check_piper()
    results.append((p_status, "Piper", p_detail))
    results.append((check_voices()[0], "Voices", check_voices()[1]))
    results.append((check_pyttsx3()[0], "pyttsx3", check_pyttsx3()[1]))
    results.append((_OK if _CFG else _WARN, "Config",
                    "atomic_tts.json present" if _CFG
                    else "atomic_tts.json missing (built-in defaults will apply)"))
    results.append((check_data_sources()[0], "Data sources", check_data_sources()[1]))
    results.append((check_state_dir()[0], "State dir", check_state_dir()[1]))
    results.append((check_bat()[0], "Start/stop batch", check_bat()[1]))

    counts = {_OK: 0, _WARN: 0, _FAIL: 0}
    for status, label, msg in results:
        counts[status] += 1
        if not quiet:
            print(f"{_MARK[status]} {label}: {msg}")
    if not quiet:
        print("-" * 40)
        print(f"Summary: {counts[_OK]} ok, {counts[_WARN]} warning(s), {counts[_FAIL]} failed")
    return counts[_FAIL] == 0, p_status == _OK


# ------------------------------------------------------------ piper install ----

def _find_piper_exe():
    exe = shutil.which("piper")
    if exe:
        return exe
    import site
    candidates = [
        os.path.join(os.path.dirname(sys.executable), "Scripts", "piper.exe"),
        os.path.join(sys.prefix, "Scripts", "piper.exe"),
        os.path.join(sys.base_prefix, "Scripts", "piper.exe"),
    ]
    try:
        usersite = site.getusersitepackages()
        candidates.append(os.path.join(os.path.dirname(usersite), "Scripts", "piper.exe"))
    except Exception:
        pass
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _configure_piper(exe):
    cfg = {}
    if os.path.isfile(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
            cfg = loaded if isinstance(loaded, dict) else {}
        except ValueError:
            cfg = {}
    cfg["piper"] = exe
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    _CFG["piper"] = exe  # keep same-session checks consistent with the file
    print(f"Configured atomic_tts.json: piper = {exe}")


def install_piper():
    cmd = [sys.executable, "-m", "pip", "install", "piper-tts"]
    print("\nInstalling Piper TTS: " + " ".join(cmd))
    r = None
    for extra in ([], ["--user"]):
        r = subprocess.run([sys.executable, "-m", "pip", "install", *extra, "piper-tts"],
                           capture_output=True, text=True, timeout=900)
        if r.returncode == 0:
            break
    if r is None or r.returncode != 0:
        print("pip install piper-tts failed.")
        if r is not None:
            print(((r.stderr or r.stdout) or "")[-800:])
        return None
    exe = _find_piper_exe()
    if not exe:
        print("piper-tts installed, but piper.exe could not be located.")
        return None
    version = "unknown version"
    try:
        v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
        if v.returncode == 0:
            version = (v.stdout or v.stderr).strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        pass
    _configure_piper(exe)
    print(f"Piper installed: {exe}  ({version})")
    return exe


# ---------------------------------------------------------------- HF voices ----

class Voice:
    __slots__ = ("name", "lang", "tier", "size", "path")

    def __init__(self, path, size):
        self.path = path
        self.name = os.path.basename(path)[:-len(".onnx")]
        parts = path.split("/")
        self.lang = parts[0] if len(parts) > 1 else "?"
        self.tier = parts[-2] if len(parts) > 2 else "?"
        self.size = size or 0


def fetch_voice_list():
    req = urllib.request.Request(HF_API, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    voices = [Voice(s["rfilename"], s.get("size")) for s in data.get("siblings", [])
              if s["rfilename"].endswith(".onnx")]
    voices.sort(key=lambda v: v.name)
    if not voices:
        raise RuntimeError("Hugging Face returned no .onnx voices")
    return voices


def fmt_size(n):
    if not n:
        return "?"
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    return f"{n / 1e6:.0f} MB"


def do_list(lang=None):
    voices = fetch_voice_list()
    if lang:
        lang = lang.lower()
        if lang == "english":
            lang = "en"
        voices = [v for v in voices if v.lang == lang]
        if not voices:
            print(f"No voices for language '{lang}'.")
            return 1
    total = sum(v.size for v in voices)
    print(f"{len(voices)} voice(s) available on Hugging Face "
          f"(rhasspy/piper-voices), {fmt_size(total)} total:")
    for i, v in enumerate(voices, 1):
        print(f"  {i:>3}  {v.name:<38} {v.lang}  {v.tier:<6} {fmt_size(v.size)}")
    return 0


def resolve_selection(sel, voices):
    """Turn 'all' / 'english' / 'de' / '1,3' / 'en_US-lessac-medium,...' into voices."""
    sel = sel.strip()
    low = sel.lower()
    if low in ("all", "*"):
        return list(voices), []
    if low in ("english", "en"):
        return [v for v in voices if v.lang == "en"], []
    if re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", low):
        got = [v for v in voices if v.lang == low]
        if got:
            return got, []
        return [], [sel]
    got, unknown = [], []
    for token in sel.split(","):
        token = token.strip()
        if not token:
            continue
        if token.isdigit():
            i = int(token) - 1
            if 0 <= i < len(voices):
                got.append(voices[i])
            else:
                unknown.append(token)
            continue
        match = [v for v in voices if v.name.lower() == token.lower()]
        if match:
            got.append(match[0])
        else:
            unknown.append(token)
    # de-duplicate, keep order
    seen, out = set(), []
    for v in got:
        if v.name not in seen:
            seen.add(v.name)
            out.append(v)
    return out, unknown


def fetch_to(url, path, expected_size, tries=2):
    last = None
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r, open(path + ".part", "wb") as f:
                shutil.copyfileobj(r, f)
            size = os.path.getsize(path + ".part")
            if expected_size and size != expected_size:
                raise ValueError(f"size mismatch: got {size}, expected {expected_size}")
            os.replace(path + ".part", path)
            return size
        except Exception as exc:  # retry once, then surface
            last = exc
            if attempt < tries:
                time.sleep(2)
    raise last


def do_download(sel, dest, force=False, quiet=False):
    voices = fetch_voice_list()
    chosen, unknown = resolve_selection(sel, voices)
    if unknown:
        print("Unknown selection token(s): " + ", ".join(unknown))
        return 1
    if not chosen:
        print("Nothing to download (selection matched no voices).")
        return 1
    os.makedirs(dest, exist_ok=True)
    total = sum(v.size for v in chosen)
    print(f"Downloading {len(chosen)} voice(s) ({fmt_size(total)}) from Hugging Face "
          f"into {dest}")
    ok = skip = fail = 0
    for v in chosen:
        onnx_path = os.path.join(dest, v.name + ".onnx")
        json_path = os.path.join(dest, v.name + ".onnx.json")
        if not force and os.path.isfile(onnx_path) and os.path.isfile(json_path):
            skip += 1
            print(f"  skip (already present): {v.name}")
            continue
        try:
            if not os.path.isfile(onnx_path) or force:
                size = fetch_to(HF_RAW + v.path, onnx_path, v.size)
                print(f"  {v.name}.onnx  ({fmt_size(size)})")
            if not os.path.isfile(json_path) or force:
                fetch_to(HF_RAW + v.path + ".json", json_path, None)
                with open(json_path, encoding="utf-8") as f:
                    json.load(f)  # sanity-check the config pair
                print(f"  {v.name}.onnx.json  ok")
            ok += 1
        except Exception as exc:
            fail += 1
            print(f"  FAIL {v.name}: {exc}")
    print(f"Done: {ok} downloaded, {skip} skipped, {fail} failed.")
    pairs = sum(1 for n in os.listdir(dest)
                if n.endswith(".onnx") and os.path.isfile(os.path.join(dest, n + ".json")))
    print(f"{dest} now holds {pairs} complete voice pair(s); the TTS reader picks them up "
          f"on its next start.")
    return 1 if fail else 0


def interactive_menu(piper_ok):
    if not sys.stdin.isatty():
        print("\n(no console input detected - re-run with --download to fetch voices)")
        return
    if not piper_ok:
        try:
            ans = input("\nPiper TTS is not installed. Install it now? [Y/n]: ").strip().lower()
        except EOFError:
            ans = "n"
        if ans in ("", "y", "yes"):
            piper_ok = install_piper() is not None
        if not piper_ok:
            print("Skipping the voice download (Piper is not installed). The reader "
                  "will use the SAPI fallback if pyttsx3 is available.")
            return
    try:
        voices = fetch_voice_list()
    except Exception as exc:
        print(f"\nCould not reach Hugging Face ({exc}); skipping the voice download option.")
        return
    total = sum(v.size for v in voices)
    en = [v for v in voices if v.lang == "en"]
    print(f"\nHugging Face (rhasspy/piper-voices): {len(voices)} voices, {fmt_size(total)} total.")
    print("  [1] all voices")
    print(f"  [2] english voices ({len(en)}, {fmt_size(sum(v.size for v in en))})")
    print("  [3] choose specific voices")
    print("  [4] skip")
    try:
        choice = input("Choice [1-4]: ").strip()
    except EOFError:
        print("No input; skipping the voice download.")
        return
    if choice == "1":
        do_download("all", VOICES_DIR)
    elif choice == "2":
        do_download("english", VOICES_DIR)
    elif choice == "3":
        do_list()
        try:
            sel = input("Voice numbers or names (comma-separated): ").strip()
        except EOFError:
            sel = ""
        if sel:
            do_download(sel, VOICES_DIR)
    else:
        print("Skipped.")


# -------------------------------------------------------------------- main ----

def main():
    ap = argparse.ArgumentParser(description="Atomic TTS Reader setup check.")
    ap.add_argument("--check", action="store_true", help="run checks only, no prompts")
    ap.add_argument("--list", nargs="?", const="", default=None, metavar="LANG",
                    help="list available HF voices (optionally filtered by language)")
    ap.add_argument("--download", metavar="SEL",
                    help="download voices: all | english | LANG | numbers or names")
    ap.add_argument("--dest", default=VOICES_DIR, help="download destination (default: voices\\)")
    ap.add_argument("--force", action="store_true", help="re-download existing voices too")
    ap.add_argument("--install-piper", action="store_true",
                    help="install piper-tts if missing, then exit")
    args = ap.parse_args()

    if args.list is not None:
        sys.exit(do_list(args.list or None))
    if args.download:
        sys.exit(do_download(args.download, args.dest, args.force))

    ok, piper_ok = run_checks()
    if args.install_piper:
        if piper_ok:
            print("\nPiper is already installed - nothing to do.")
            sys.exit(0 if ok else 1)
        exe = install_piper()
        if not exe:
            sys.exit(1)
        ok, _ = run_checks(quiet=True)
        sys.exit(0 if ok else 1)
    if args.check:
        sys.exit(0 if ok else 1)
    interactive_menu(piper_ok)
    if not piper_ok:
        ok, _ = run_checks(quiet=True)  # re-evaluate after a possible install
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()