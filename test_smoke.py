#!/usr/bin/env python
"""Smoke test for the Atomic TTS scripts - verifies a fresh install.

Run from this folder:
    python test_smoke.py        (or: py -3 test_smoke.py)

Exit code 0 when every check passes, 1 otherwise. Standard library only;
works with or without Piper / pyttsx3 installed.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

RESULTS = []


def check(name, fn):
    try:
        detail = fn() or ""
        RESULTS.append((True, name, detail))
        print(f"  ok    {name}" + (f"  ({detail})" if detail else ""))
    except Exception as e:
        RESULTS.append((False, name, str(e)))
        print(f"  FAIL  {name}: {type(e).__name__}: {e}")


def t_import():
    import atomic_tts
    assert hasattr(atomic_tts, "main"), "atomic_tts.main missing"
    return "module imports cleanly"


def t_strip_markdown():
    import atomic_tts as a
    sm = a.strip_markdown
    out = sm("Use ```py\nprint(1)\n``` now")
    assert "Code block." in out and "print(1)" not in out, out
    assert sm("`inline`") == "inline"
    assert sm("**bold** text") == "bold text"
    assert sm("## Title") == "Title"
    assert sm("- item") == "item"
    assert "|" not in sm("| a | b |")
    img = sm("![alt](http://x.png)")
    assert "http://x.png" not in img, img
    link = sm("[text](http://y)")
    assert "text" in link and "http://y" not in link, link
    dash = sm("a\u2014b")
    assert "\u2014" not in dash and "," in dash, dash
    ell = sm("wait...done")
    assert "..." not in ell, ell
    return "code blocks, bold, headers, bullets, tables, images, links, dashes, ellipses"


def t_chunk():
    import atomic_tts as a
    assert a.chunk("") == []
    short = a.chunk("First sentence. Second sentence.")
    assert len(short) == 1 and "First" in short[0] and "Second" in short[0], short
    long_text = ". ".join(f"Sentence number {i}" for i in range(60)) + "."
    parts = a.chunk(long_text, size=200)
    assert len(parts) > 1, f"expected multiple chunks, got {len(parts)}"
    assert all(len(c) <= 200 for c in parts), max(len(c) for c in parts)
    assert "Sentence number 0" in parts[0] and "Sentence number 59" in parts[-1]
    return f"{len(parts)} chunks, all <= 200 chars"


def t_setting_precedence():
    import atomic_tts as a
    os.environ["ATOMIC_TTS_SMOKE_KEY"] = "from-env"
    a._cfg["smoke_key"] = "from-cfg"
    try:
        assert a._setting("smoke_key", "ATOMIC_TTS_SMOKE_KEY", "default") == "from-env"
        del os.environ["ATOMIC_TTS_SMOKE_KEY"]
        assert a._setting("smoke_key", "ATOMIC_TTS_SMOKE_KEY", "default") == "from-cfg"
        del a._cfg["smoke_key"]
        assert a._setting("smoke_key", "ATOMIC_TTS_SMOKE_KEY", "default") == "default"
    finally:
        os.environ.pop("ATOMIC_TTS_SMOKE_KEY", None)
        a._cfg.pop("smoke_key", None)
    return "env > config > default"


def t_find_voices():
    import atomic_tts as a
    voices, incomplete = a.find_voices()
    assert isinstance(voices, dict) and isinstance(incomplete, list)
    for name, path in voices.items():
        assert not name.endswith(".onnx"), name      # keys are bare selectors
        assert path.endswith(".onnx"), path
        assert os.path.isfile(path + ".json"), f"pair missing: {path}"
    assert not (set(voices) & set(incomplete)), "a name cannot be both complete and incomplete"
    return f"{len(voices)} complete voice(s), {len(incomplete)} incomplete"


def t_resolve_piper_model():
    import atomic_tts as a
    voices, _ = a.find_voices()
    missing, names = a.resolve_piper_model("definitely-no-such-voice-xyz")
    if voices:
        assert missing is None and names, "missing voice should resolve to None with names"
        first = sorted(voices)[0]
        weird = first.upper().replace("_", "-")      # case + separator tolerance
        path, _ = a.resolve_piper_model(weird)
        assert path == voices[first], f"{weird!r} -> {path!r} != {voices[first]!r}"
        return f"tolerant matching on {len(voices)} voice(s)"
    assert missing is None
    return "no voices installed; resolve returns (None, [])"


def t_assign_unique_voice():
    import atomic_tts as a
    gav = a._assign_unique_voice
    names = ["alpha", "beta", "gamma"]
    assert gav(names, "alpha", set(), 0) == "alpha"           # newest session keeps default
    older = {gav(names, "alpha", set(), r) for r in (1, 2, 3)}
    assert older <= {"beta", "gamma"} and len(older) == 2, older   # older sessions cycle
    assert gav(names, "alpha", {"alpha"}, 0) == "beta"        # default taken -> next
    assert gav(names, "alpha", {"ALPHA"}, 0) == "beta"        # case-insensitive reserve
    assert gav(names, "", set(), 0) in names                  # no default -> pool pick
    return "unique per session, case-insensitive reservation"


def t_voices_cli():
    r = subprocess.run([sys.executable, os.path.join(HERE, "atomic_tts.py"), "--voices"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"exit {r.returncode}: {r.stderr.strip()[:200]}"
    assert r.stdout.strip(), "no output"
    return "--voices exits 0 and prints a report"


def main():
    print("Atomic TTS smoke test")
    check("import atomic_tts", t_import)
    check("strip_markdown", t_strip_markdown)
    check("chunk", t_chunk)
    check("setting precedence", t_setting_precedence)
    check("find_voices", t_find_voices)
    check("resolve_piper_model", t_resolve_piper_model)
    check("unique voice assignment", t_assign_unique_voice)
    check("voices CLI mode", t_voices_cli)
    failed = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed"
          + (f" - FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())