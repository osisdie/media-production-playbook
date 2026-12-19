#!/usr/bin/env python3
"""Find where a generated track's song really ends, and which part of each track a playlist should use.

  python3 scripts/music/song_end.py music/*.wav            # prints the window (start-end) used per file

Music generators often finish the song well before the requested length, leave a short dip, then start a new loud
phrase. Crossfading at the file end puts that restart right at every join (+20..+30 dB after near-silence). So:
cut at the start of the last clear dip after `min_t` (default 75 % of the file), keeping a little of the decay.

Overrides live next to the tracks, in the same directory:
  cuts.json     {"bossa-s1.wav": 130, "song-a-s1.wav": {"start": 12.5, "end": 141}}   (number = end only)
Vocal tracks (file name starts with "song" by default) start VOCAL_LEAD s before the first sung word, taken from
the ASR cache written by vocal_onset.py, so listeners hear a voice within seconds instead of a long intro.
Needs numpy and ffmpeg.
"""
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asr  # noqa: E402

SR, WIN, HOP = 16000, 0.4, 0.1
MIN_FRAC = 0.75     # never cut before this share of the file
DIP_DB = 20.0       # dip = this far under the track's median short-term level ...
DIP_LEN = 0.4       # ... for at least this long
KEEP = 0.6          # keep this much of the dip (the song's last decay); the playlist fades over it
VOCAL_LEAD = 3.0    # a vocal track starts this long before its first sung word; keep it >= the fade-in at a
                    # trimmed start (build_playlist.FADE_IN), or the fade swallows the first word
SONG_PREFIX = os.environ.get("MUSIC_SONG_PREFIX", "song")


def level(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    y = np.frombuffer(raw, np.float32)
    w, h = int(WIN * SR), int(HOP * SR)
    n = max(1, (len(y) - w) // h)
    idx = np.arange(w)[None, :] + h * np.arange(n)[:, None]
    idx = np.minimum(idx, max(0, len(y) - 1))
    return 10 * np.log10(np.mean(y[idx] ** 2, axis=1) + 1e-10), len(y) / SR


def song_end(path, min_t=None):
    """Return (cut_seconds or None, file_seconds)."""
    db, total = level(path)
    min_t = MIN_FRAC * total if min_t is None else min_t
    med = np.median(db[db > db.max() - 40])
    low = db < med - DIP_DB
    need = int(round(DIP_LEN / HOP))
    run = 0
    for i in range(len(db)):
        run = run + 1 if low[i] else 0
        if run == need:
            start = (i - need + 1) * HOP
            if start >= min_t:
                return min(total, start + KEEP), total
    return None, total


def is_song(path):
    return os.path.basename(path).startswith(SONG_PREFIX)


def vocal_onset(path):
    """First sung word (s) from the ASR cache (full-file pass), or None. Ignores words Whisper invents over
    instrumental intros (see asr.first_sung_word)."""
    passes = asr.read_cache(path)
    return asr.first_sung_word(passes[0]["words"]) if passes else None


def read_cuts(path):
    cuts_file = os.path.join(os.path.dirname(os.path.abspath(path)), "cuts.json")
    if not os.path.exists(cuts_file):
        return {}
    with open(cuts_file, encoding="utf-8") as fh:
        return json.load(fh)


def track_window(path):
    """(start, end, full): the part of a track the playlist uses. Shared by build_playlist.py and lyrics_captions.py.

    end: cuts.json, else where the song really ends. start: cuts.json, else (vocal tracks) VOCAL_LEAD s before
    the first sung word when that is more than 1 s in.
    """
    cut, full = song_end(path)
    c = read_cuts(path).get(os.path.basename(path))
    start, end = None, cut
    if isinstance(c, dict):
        start = float(c["start"]) if "start" in c else None
        end = float(c.get("end", cut or full))
    elif c is not None:
        end = float(c)
    if start is None:
        start = 0.0
        if is_song(path):
            on = vocal_onset(path)
            if on is not None and on - VOCAL_LEAD > 1.0:
                start = round(on - VOCAL_LEAD, 2)
    end = min(end or full, full)
    if start <= 0 and end >= full - 0.5:
        return 0.0, full, full
    return start, end, full


if __name__ == "__main__":
    for p in sys.argv[1:]:
        s, e, full = track_window(p)
        print(f"{os.path.basename(p):24s} {full:6.1f} s  use {s:.1f}-{e:.1f} s")
