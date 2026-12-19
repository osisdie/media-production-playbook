"""Cached word-level ASR for music tracks (optional; needs faster-whisper).

Shared by vocal_onset.py, song_end.py (reads the cache only) and lyrics_captions.py.
Cache: <track dir>/asr/<track name>.json = {"key": {...}, "passes": [{"name", "a", "b", "words": [[w, s, e, p], ...]}]}
Pass 0 is the full file; the others are 30 s windows every 20 s (Whisper skips sung lines on long-form music,
short windows catch them).

faster-whisper often lives in a separate virtualenv. Point MUSIC_ASR_PYTHON at that interpreter and the scripts
that need ASR re-exec themselves with it (see python_for_asr()). Model: MUSIC_ASR_MODEL (default "small"),
CPU int8; MUSIC_ASR_OFFLINE=1 to forbid model downloads.
"""
import json
import os
import subprocess
import sys

SR = 16000
MODEL = os.environ.get("MUSIC_ASR_MODEL", "small")
WIN, HOP = 30.0, 20.0
_model = None


def have_asr():
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def python_for_asr():
    """Interpreter that has faster-whisper: this one, else $MUSIC_ASR_PYTHON, else None."""
    if have_asr():
        return sys.executable
    alt = os.environ.get("MUSIC_ASR_PYTHON")
    return alt if alt and os.path.exists(alt) else None


def reexec_with_asr_python():
    """Re-run the current script under $MUSIC_ASR_PYTHON when faster-whisper is missing here."""
    alt = python_for_asr()
    if alt and os.path.realpath(alt) != os.path.realpath(sys.executable):
        os.execv(alt, [alt] + sys.argv)
    if alt is None:
        sys.exit("faster-whisper not found: pip install faster-whisper, or set MUSIC_ASR_PYTHON to a venv python that has it")


def load(path, ss=None, t=None):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{ss:.3f}"] if ss is not None else []) + ["-i", path]
    cmd += (["-t", f"{t:.3f}"] if t is not None else []) + ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.float32)


def model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=min(4, os.cpu_count() or 1),
                              local_files_only=os.environ.get("MUSIC_ASR_OFFLINE") == "1")
    return _model


def transcribe(audio, lang=None, offset=0.0):
    segs, _ = model().transcribe(audio, language=lang, word_timestamps=True, condition_on_previous_text=False, beam_size=5)
    return [[w.word, round(w.start + offset, 3), round(w.end + offset, 3), round(w.probability, 3)]
            for s in segs for w in (s.words or [])]


def cache_file(path):
    return os.path.join(os.path.dirname(os.path.abspath(path)), "asr", os.path.splitext(os.path.basename(path))[0] + ".json")


def read_cache(path):
    cf = cache_file(path)
    if not os.path.exists(cf):
        return None
    with open(cf, encoding="utf-8") as fh:
        return json.load(fh)["passes"]


def asr_cached(path, lang=None):
    st = os.stat(path)
    key = {"model": MODEL, "lang": lang, "size": st.st_size, "mtime": int(st.st_mtime), "win": WIN, "hop": HOP}
    cf = cache_file(path)
    if os.path.exists(cf):
        with open(cf, encoding="utf-8") as fh:
            c = json.load(fh)
        if c.get("key") == key:
            return c["passes"]
    print(f"  ASR {os.path.basename(path)} ({lang or 'auto'}) ...", flush=True)
    y = load(path)
    total = len(y) / SR
    passes = [{"name": "full", "a": 0.0, "b": total, "words": transcribe(y, lang)}]
    a = 0.0
    while a < total - 5:
        b = min(total, a + WIN)
        passes.append({"name": f"win{a:g}", "a": a, "b": b, "words": transcribe(y[int(a * SR):int(b * SR)], lang, a)})
        a += HOP
    os.makedirs(os.path.dirname(cf), exist_ok=True)
    with open(cf, "w", encoding="utf-8") as fh:
        json.dump({"key": key, "passes": passes}, fh, ensure_ascii=False, indent=0)
    return passes
