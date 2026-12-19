#!/usr/bin/env python3
"""Cache ASR for vocal tracks so song_end.track_window() can start each song just before its first sung word.

  python3 scripts/music/vocal_onset.py music/song-a-s1.wav [...] [--lang en]

Optional step; needs faster-whisper (or MUSIC_ASR_PYTHON pointing at a venv that has it, see asr.py).
Writes the same cache lyrics_captions.py uses (<track dir>/asr/<name>.json), so captions reuse it.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asr  # noqa: E402
from song_end import vocal_onset  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tracks", nargs="+")
    ap.add_argument("--lang", help="ASR language code (default: auto-detect)")
    a = ap.parse_args()
    asr.reexec_with_asr_python()
    for path in a.tracks:
        asr.asr_cached(path, a.lang)
        print(f"{os.path.basename(path)}: first sung word at {vocal_onset(path)} s", flush=True)


if __name__ == "__main__":
    main()
