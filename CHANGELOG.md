# Changelog

All notable changes to this project are documented here.
This project adheres to semantic versioning.

## v1.0.0 - 2026-12-15

Initial release.

- Multi-engine TTS reader (`atomic_tts.py`): watches Atomic Chat threads,
  Strata chats, and Hermes sessions simultaneously and speaks each new
  assistant response aloud. Piper TTS (ONNX) preferred; pyttsx3/SAPI as an
  optional fallback. Each engine keeps a unique voice, and Hermes sessions
  additionally get a unique voice per session when the installed voice
  pool allows.
- `setup_check.py` / `setup_check.bat`: verifies system requirements,
  optionally installs Piper TTS and records it in `atomic_tts.json`, and
  downloads voices from Hugging Face (all, English only, or by name).
- `tts_start_stop.bat`: double-click to start/stop the reader.
- `atomic_tts.json.example`: template configuration (the live config is
  machine-local and gitignored).
- `test_smoke.py`: stdlib-only smoke test for a fresh install.
- Licensing: MIT (`LICENSE`); third-party declarations in `LICENSES.txt`.