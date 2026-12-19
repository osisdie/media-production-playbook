#!/usr/bin/env python3
"""Startle limiter: nothing may jump far above what the listener has been hearing for the last few seconds.

  python3 scripts/music/soften.py in.wav out.wav [--rise 8] [--ref-sec 3] [--release-ms 400]

Feed it audio that is already loudness-normalised (about -16 LUFS); build_playlist.py does that, so the absolute
floors below mean something. A global limiter cannot catch a hit that is loud only *relative to the quiet passage
before it* (e.g. a -27 dBFS piano bed followed by a broadband hit at -3 dBFS). This one does:

  block peaks (5 ms) -> reference = 90th percentile of the trailing `ref_sec` seconds (floor -45 dBFS)
  the reference may climb at most `climb` dB per second
  allowed = reference + `rise` dB (never below -30 dBFS)
  gain = min(1, allowed / peak), 10 ms look-ahead (instant attack), smooth `release_ms` recovery
Loud passages still come in, but they swell in over a second or two instead of hitting at once.

Full band only by default. A split mode (--split-hz 4000) also limits the >4 kHz band against its own recent level
and against the music body under it; it is kept for experiments, but a gain that moves the high band on its own,
in time with note onsets, makes high-frequency grain pump and sound metallic (see deharsh.py). Prefer static EQ.

Run it per track *and* once more on the joined playlist: per-track passes cannot see the previous track, so a
strong opening right after a quiet ending can slip through at a crossfade.
Stereo-linked, 48 kHz float. Needs numpy and ffmpeg.
"""
import argparse
import os
import subprocess
import tempfile

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

SR, BLK = 48000, 240  # 5 ms blocks


def read(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def write(path, x):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-c:a", "pcm_s24le", path], input=np.asarray(x, dtype=np.float32).tobytes(), check=True)


def _release(g_db, release_ms):
    """Look-ahead (10 ms, instant attack) then a linear-in-dB release of ~6 dB per release time constant."""
    la = max(1, int(0.010 * SR / BLK))
    g_la = g_db.copy()
    for k in range(1, la + 1):
        g_la[:-k] = np.minimum(g_la[:-k], g_db[k:])
    step = 20 * np.log10(np.e) * (BLK / SR) / (release_ms / 1000) * 6
    out = np.empty(len(g_db))
    cur = 0.0
    for i in range(len(g_db)):
        cur = min(g_la[i], cur + step, 0.0)
        out[i] = cur
    return out


def gain_curve(x, rise=8.0, ref_sec=3.0, release_ms=400.0, floor=-30.0, climb=8.0):
    """Gain in dB per 5 ms block."""
    n = len(x) // BLK
    if n == 0:
        return np.zeros(0)
    pk_db = 20 * np.log10(np.abs(x[: n * BLK]).reshape(n, BLK, -1).max(axis=(1, 2)) + 1e-9)
    w = int(ref_sec * SR / BLK)
    ref = np.full(n, -45.0)
    if n > w:  # trailing window, excludes the current block: win[i] covers blocks i .. i+w-1 -> ref for block i+w
        ref[w:] = np.percentile(sliding_window_view(pk_db, w)[:-1], 90, axis=1)
        ref[:w] = ref[w]  # no history yet: use the first full window
    ref = np.maximum(ref, -45.0)
    up = climb * BLK / SR  # a loud section swells in over seconds even if the percentile would let it through sooner
    for i in range(1, n):
        if ref[i] > ref[i - 1] + up:
            ref[i] = ref[i - 1] + up
    allowed = np.maximum(ref + rise, floor)
    return _release(np.minimum(0.0, allowed - pk_db), release_ms)


def apply(x, g):
    t_blk = (np.arange(len(g)) + 0.5) * BLK
    gs = np.interp(np.arange(len(x)), t_blk, 10 ** (g / 20))
    return x * gs[:, None]


def split(x, hz=4000):
    """Linkwitz-Riley crossover via ffmpeg acrossover; lo + hi sums back flat."""
    d = tempfile.mkdtemp(prefix="soften-")
    src, lo, hi = (os.path.join(d, n) for n in ("in.wav", "lo.wav", "hi.wav"))
    try:
        write(src, x)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-filter_complex", f"acrossover=split={hz}[lo][hi]",
                        "-map", "[lo]", "-c:a", "pcm_f32le", lo, "-map", "[hi]", "-c:a", "pcm_f32le", hi], check=True)
        a, b = read(lo), read(hi)
    finally:
        for f in (src, lo, hi):
            if os.path.exists(f):
                os.remove(f)
        os.rmdir(d)
    n = min(len(a), len(b), len(x))
    return a[:n], b[:n]


def body_cap_gain(lo, hi, margin=8.0, body_ms=100.0, release_ms=150.0):
    """Cap the high band relative to the music body (<4 kHz) at the same moment (split mode only)."""
    n = min(len(lo), len(hi)) // BLK
    hp = 20 * np.log10(np.abs(hi[: n * BLK]).reshape(n, BLK, 2).max(axis=(1, 2)) + 1e-9)
    lr = 10 * np.log10((lo[: n * BLK] ** 2).reshape(n, BLK * 2).mean(axis=1) + 1e-12)
    k = max(1, int(body_ms / 1000 * SR / BLK))
    body = sliding_window_view(np.pad(lr, (k, k), constant_values=-120), 2 * k + 1).max(axis=1)[:n]
    active = body > np.percentile(body, 90) - 40
    rel = hp - body
    allowed = body + np.median(rel[active]) + margin
    return _release(np.where(active, np.minimum(0.0, allowed - hp), 0.0), release_ms)


def soften(x, rise=8.0, hi_rise=4.0, ref_sec=3.0, release_ms=400.0, split_hz=0, body_margin=8.0):
    """Returns (audio, full-band gain dB, high-band gain dB or None)."""
    gh = None
    if split_hz:
        lo, hi = split(x, split_hz)
        gh = gain_curve(hi, rise=hi_rise, ref_sec=ref_sec, release_ms=release_ms, floor=-42.0)
        if body_margin is not None:
            gb = body_cap_gain(lo, hi, margin=body_margin)
            m = min(len(gh), len(gb))
            gh = np.minimum(gh[:m], gb[:m])
        x = lo + apply(hi, gh)
    g = gain_curve(x, rise=rise, ref_sec=ref_sec, release_ms=release_ms, floor=-30.0)
    return apply(x, g), g, gh


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--rise", type=float, default=8.0, help="dB allowed above the trailing reference")
    ap.add_argument("--ref-sec", type=float, default=3.0)
    ap.add_argument("--release-ms", type=float, default=400.0)
    ap.add_argument("--split-hz", type=float, default=0, help="experimental: also limit the band above this (0 = off)")
    ap.add_argument("--hi-rise", type=float, default=4.0)
    a = ap.parse_args()
    y, g, gh = soften(read(a.src), rise=a.rise, hi_rise=a.hi_rise, ref_sec=a.ref_sec, release_ms=a.release_ms,
                      split_hz=a.split_hz)
    write(a.dst, y)
    msg = f"{os.path.basename(a.src)}: full-band max cut {-g.min():.1f} dB ({np.mean(g < -3) * 100:.1f}% of time >3 dB)"
    if gh is not None:
        msg += f", high-band max cut {-gh.min():.1f} dB ({np.mean(gh < -3) * 100:.1f}%)"
    print(msg)


if __name__ == "__main__":
    main()
