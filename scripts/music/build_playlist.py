#!/usr/bin/env python3
"""Build a long, calm soundtrack (e.g. 1 hour) from a handful of generated tracks.

  python3 scripts/music/build_playlist.py --tracks $(sed 's#^#music/#' music/picks.txt) \
      --seconds 3600 --out build/rainy-cafe/soundtrack.wav --deharsh

0. each track is cut to its window (song_end.track_window: where the song really ends, cuts.json overrides,
   vocal tracks start just before the first sung word), with 1 s fades
1. per track: [--deharsh: static de-harsh chain], high-pass 30 Hz, 4x oversampled peak limit, 2-pass loudnorm to
   -16 LUFS (even level between tracks), [--deharsh: startle limiter (soften.py)]
2. the list is repeated until it covers --seconds, joined with --xfade s equal-power crossfades (4 s: 8 s overlaps
   one song's last line with the next song's first)
3. [--deharsh: the startle limiter once more on the joined audio: joins can create jumps a per-track pass can't see]
4. trim to --seconds with a 3 s fade-in and 6 s fade-out, 2-pass loudnorm to --lufs (default -14) with a true-peak
   target of --tp (default -3 dBTP: AAC encoding adds about 1 dB on vocals / brushes; leave headroom)

Vocal tracks without an ASR cache get one first if MUSIC_ASR_PYTHON (or this interpreter) has faster-whisper;
otherwise they simply start at 0 s. Needs numpy and ffmpeg. WAV in, WAV out.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asr  # noqa: E402
from deharsh import CHAIN as DEHARSH  # noqa: E402
from song_end import is_song, track_window, vocal_onset  # noqa: E402

LRA = 20
FADE_IN = 1.0   # at a trimmed start; must stay <= song_end.VOCAL_LEAD and below any cuts.json start lead
PRE = "highpass=f=30,aresample=192000,alimiter=limit=0.79:attack=1:release=60:level=false,aresample=48000"  # ~-2 dBTP


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True)


def dur(p):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p]).stdout)


def loudnorm_2pass(src, dst, i, tp, pre=""):
    af = (pre + "," if pre else "") + f"loudnorm=I={i}:TP={tp}:LRA={LRA}:print_format=json"
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", src, "-af", af, "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    j = json.loads(err[err.rindex("{"):err.rindex("}") + 1])
    m = (f"measured_I={j['input_i']}:measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}:"
         f"measured_thresh={j['input_thresh']}:offset={j['target_offset']}")
    af2 = (pre + "," if pre else "") + f"loudnorm=I={i}:TP={tp}:LRA={LRA}:{m}:linear=true,aresample=48000"
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-af", af2, "-ar", "48000", "-ac", "2",
         "-c:a", "pcm_s24le", dst])
    return j


def sequence(durations, seconds, xfade):
    """Indices into the track list, repeated in order until the joined length covers seconds + xfade."""
    if not durations:
        raise ValueError("no tracks")
    if min(durations) <= xfade:
        raise ValueError("every track must be longer than the crossfade")
    seq, total = [], 0.0
    while total < seconds + xfade:
        for k, d in enumerate(durations):
            seq.append(k)
            total += d - xfade
            if total >= seconds + xfade:
                break
    return seq


def ensure_onset(track):
    py = asr.python_for_asr()
    if py and is_song(track) and vocal_onset(track) is None:
        subprocess.run([py, os.path.join(HERE, "vocal_onset.py"), track], check=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tracks", nargs="+", required=True, help="in playlist order")
    ap.add_argument("--seconds", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xfade", type=float, default=4.0)
    ap.add_argument("--lufs", type=float, default=-14.0)
    ap.add_argument("--tp", type=float, default=-3.0, help="true-peak target of the WAV (leave room for AAC)")
    ap.add_argument("--deharsh", action="store_true", help="static de-harsh chain + startle limiter (per track and joined)")
    a = ap.parse_args()
    if a.deharsh:
        import numpy as np
        import soften as SOFT
    tmp = tempfile.mkdtemp(prefix="playlist-")
    try:
        normed = []
        for k, t in enumerate(a.tracks):
            ensure_onset(t)
            start, cut, full = track_window(t)
            name = os.path.basename(t)
            if start > 0 or cut < full - 0.5:
                cut_wav = os.path.join(tmp, f"c{k}.wav")
                fades = f"afade=t=out:st={cut - start - 1:.2f}:d=1" + (f",afade=t=in:d={FADE_IN}" if start > 0 else "")
                run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.2f}", "-i", t,
                     "-t", f"{cut - start:.2f}", "-af", fades, "-c:a", "pcm_s24le", cut_wav])
                print(f"  {name}: {start:.1f}-{cut:.1f} s of {full:.1f} s")
                t = cut_wav
            if a.deharsh:
                soft = os.path.join(tmp, f"d{k}.wav")
                run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", t, "-filter_complex", DEHARSH,
                     "-c:a", "pcm_s24le", soft])
                t = soft
            dst = os.path.join(tmp, f"n{k}.wav")
            j = loudnorm_2pass(t, dst, -16, -2.5, PRE)
            if a.deharsh:  # the startle limiter needs normalised input; the final pass rescales linearly
                y, g, _ = SOFT.soften(SOFT.read(dst))
                SOFT.write(dst, y)
                print(f"  soften: max cut {-g.min():.1f} dB")
            normed.append(dst)
            print(f"{name}: in {j['input_i']} LUFS / {j['input_tp']} dBTP")
        seq = sequence([dur(n) for n in normed], a.seconds, a.xfade)
        print(f"{len(seq)} segments")
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for k in seq:
            cmd += ["-i", normed[k]]
        parts, prev = [], "[0:a]"
        for k in range(1, len(seq)):
            parts.append(f"{prev}[{k}:a]acrossfade=d={a.xfade}:c1=qsin:c2=qsin[x{k}]")
            prev = f"[x{k}]"
        parts.append(f"{prev}atrim=0:{a.seconds},afade=t=in:d=3,afade=t=out:st={a.seconds - 6}:d=6[out]")
        joined = os.path.join(tmp, "joined.wav")
        run(cmd + ["-filter_complex", ";".join(parts), "-map", "[out]", "-c:a", "pcm_s24le", joined])
        if a.deharsh:
            y, g, _ = SOFT.soften(SOFT.read(joined))
            SOFT.write(joined, y)
            print(f"  joined soften: max cut {-g.min():.1f} dB, {np.mean(g < -3) * 100:.2f}% of time > 3 dB")
            del y
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        j = loudnorm_2pass(joined, a.out, a.lufs, a.tp)
        print(f"-> {a.out} ({dur(a.out) / 60:.2f} min), joined measured {j['input_i']} LUFS / {j['input_tp']} dBTP")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
