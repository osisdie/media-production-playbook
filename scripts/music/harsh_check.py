#!/usr/bin/env python3
"""Find sounds that could startle someone who is working, studying or sleeping to background music.

  python3 scripts/music/harsh_check.py music/*.wav                      # report
  python3 scripts/music/harsh_check.py music/*.wav --deharsh            # measure as build_playlist.py --deharsh delivers
  python3 scripts/music/harsh_check.py soundtrack.wav --strict          # exit 1 if a gate fails
  python3 scripts/music/harsh_check.py music/*.wav --json report.json   # machine-readable (pick_tracks.py uses the API)

Measured on a mono mix, level-normalised so that floors compare across files (active RMS -> -20 dBFS):

  GATES (a calm playlist should have none of these)
  jump   400 ms level more than JUMP_DB above the loudest moment of the previous ~3 s (a sudden loud entry),
         counted only when it reaches near-normal loudness (JUMP_FLOOR)
  hit    a 10 ms peak more than HIT_DB above every peak of the previous ~3 s (a short broadband thump / slap
         that the 400 ms level smooths away)
  high   % of active time with a tonal peak in 2-6 kHz (top piano octave, celesta, bells, music box) that stands
         HIGH_TONAL_DB above its local spectral floor and within HIGH_REL_DB of the music body below 2 kHz.
         These read as 'metallic' on long listening even when nothing is loud.
  stop   stop-and-snap: the music drops > STOP_DB under its own recent median for >= 0.35 s and is back at the
         same level within 1 s (or a bare sibilant follows the gap). Passes the jump check, still startles.

  RANK ONLY (in a dark mix these mostly count brushes, strums and sung consonants)
  spike  an isolated burst in 4-16 kHz more than SPIKE_DB above that band's 2 s median and SPIKE_OVER_MID_DB
         more than the 1-4 kHz band rose at the same moment (clicks, crackle, bell pops; not drums or consonants)
  ting   the 4-16 kHz band louder than usual *relative to the music under it*: catches metallic ringing in
         quiet passages that a spike (relative to the band's own median) misses

Rhythmic texture habituates, so spikes / tings with 3+ of their kind within +-4 s are dropped. The first 4 s of a
file are skipped for jumps / hits / stops (no history; a playlist fade-in). Needs numpy and ffmpeg.
"""
import argparse
import json
import os
import subprocess
import sys

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from deharsh import CHAIN as DEHARSH  # noqa: E402
import soften as SOFT  # noqa: E402

SR, HOP, WIN = 48000, 480, 2048           # 10 ms hop
SPIKE_DB, SPIKE_FLOOR, SPIKE_OVER_MID_DB = 28.0, -50.0, 15.0
HIT_DB, HIT_FLOOR = 12.0, -20.0
TING_DB = 15.0
HIGH_TONAL_DB, HIGH_REL_DB = 20.0, 25.0
HIGH_MAX_PCT = 3.0      # gate: more than this share of high tonal notes fails (solo piano tracks measured 2-16 %)
JUMP_DB, JUMP_FLOOR = 10.0, -26.0   # program RMS sits at -20, so -26 = a jump up to near-normal loudness
STOP_DB = 15.0
STOPS_MAX = 2           # per 150 s of audio: more than this and the song keeps stopping and starting
SKIP_START = 4.0        # s


def load(path, deharsh=False):
    """Mono at a common loudness. With deharsh=True the file is measured as build_playlist.py --deharsh delivers it."""
    fx = ["-filter_complex", DEHARSH] if deharsh else []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, *fx, "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)
    x = x * level_gain(x.mean(axis=1))
    if deharsh:
        x = SOFT.soften(x)[0]
    return x.mean(axis=1).astype(np.float32)


def level_gain(m):
    n = len(m) // 4800
    if n == 0:
        return 1.0
    ms = (m[: n * 4800].reshape(n, 4800) ** 2).mean(axis=1)
    act = ms[ms > 1e-6]
    rms_db = 10 * np.log10(act.mean()) if len(act) else -20.0
    return 10 ** ((-20.0 - rms_db) / 20)


def block_median(x, block):
    """Median over `block`-frame blocks, interpolated back to frame rate (cheap stand-in for a rolling median)."""
    n = len(x) // block
    if n < 2:
        return np.full_like(x, np.median(x))
    m = np.median(x[: n * block].reshape(n, block), axis=1)
    return np.interp(np.arange(len(x)), np.arange(n) * block + block / 2, m)


def _merge(idx, val, gap):
    """Frame indices -> [[time, value]] events; frames within `gap` s of an event's start join it (keep the max)."""
    ev = []
    for i in idx:
        t = i * HOP / SR
        if ev and t - ev[-1][0] < gap:
            ev[-1][1] = max(ev[-1][1], float(val[i]))
        else:
            ev.append([t, float(val[i])])
    return ev


def _trailing_max(x, B, blocks=7):
    """For every frame: max of x over the previous ~(blocks-1) blocks of B frames, excluding the current block."""
    nb = len(x) // B
    bm = x[: nb * B].reshape(nb, B).max(axis=1)
    prev = np.full(len(x), np.inf)
    for b in range(1, nb + 1):
        lo = max(0, b - blocks)
        if b - 1 > lo:
            prev[b * B:(b + 1) * B] = bm[lo:b - 1].max()
    return prev


def _isolated(ev, around=4.0, max_neighbours=3):
    ts = np.array([e[0] for e in ev])
    return [e for e in ev if np.sum(np.abs(ts - e[0]) <= around) - 1 < max_neighbours]


def analyse_signal(y):
    """y: mono float32 at SR, already level-normalised. Returns a dict of events and measures."""
    if len(y) < WIN + 10 * HOP:
        raise ValueError("audio too short to analyse")
    nfr = 1 + (len(y) - WIN) // HOP
    win = np.hanning(WIN).astype(np.float32)
    freqs = np.fft.rfftfreq(WIN, 1 / SR)
    band, body_band = (freqs >= 4000) & (freqs <= 16000), freqs < 4000
    hiband, midband = (freqs >= 2000) & (freqs < 6000), (freqs >= 1000) & (freqs < 4000)
    hb, lb, mb, hpk, hmed, bdy2 = (np.empty(nfr, dtype=np.float32) for _ in range(6))
    for s in range(0, nfr, 4096):  # chunked STFT keeps memory flat on a 1 h file
        e = min(nfr, s + 4096)
        idx = np.arange(s, e)[:, None] * HOP + np.arange(WIN)[None, :]
        spec = np.abs(np.fft.rfft(y[idx] * win, axis=1)) ** 2
        hb[s:e] = spec[:, band].sum(axis=1)
        lb[s:e] = spec[:, body_band].sum(axis=1)
        mb[s:e] = spec[:, midband].sum(axis=1)
        hs = spec[:, hiband]
        am = hs.argmax(axis=1)
        hpk[s:e] = hs[np.arange(len(am)), am]
        # local floor: median of +-~470 Hz around the peak, so a sloped noise spectrum does not look tonal
        idx2 = np.clip(am[:, None] + np.arange(-20, 21)[None, :], 0, hs.shape[1] - 1)
        hmed[s:e] = np.median(np.take_along_axis(hs, idx2, axis=1), axis=1)
        bdy2[s:e] = spec[:, freqs < 2000].sum(axis=1)
    norm = WIN * win.sum()
    hb_db = 10 * np.log10(hb / norm + 1e-12)
    mb_db = 10 * np.log10(mb / norm + 1e-12)
    lb_db = 10 * np.log10(lb / norm + 1e-12)
    rise = hb_db - block_median(hb_db, 200)
    rise_mid = mb_db - block_median(mb_db, 200)
    # a click / crackle / pop lifts the top band on its own; a drum, strum or sung consonant lifts the mids too
    spikes = _merge(np.flatnonzero((rise > SPIKE_DB) & (hb_db > SPIKE_FLOOR) & (rise - rise_mid > SPIKE_OVER_MID_DB)),
                    rise, 0.15)
    kb = 10  # +-100 ms
    body = sliding_window_view(np.pad(lb_db, (kb, kb), constant_values=-120), 2 * kb + 1).max(axis=1)[:nfr]
    act = body > np.percentile(body, 90) - 40
    relb = hb_db - body
    med_rel = float(np.median(relb[act])) if act.any() else 0.0
    tings = _merge(np.flatnonzero(act & (relb > med_rel + TING_DB)), relb - med_rel, 0.6)
    tonal = 10 * np.log10((hpk + 1e-20) / (hmed + 1e-20))
    relhi = 10 * np.log10((hpk + 1e-20) / (bdy2 + 1e-20))
    high_pct = float((act & (tonal > HIGH_TONAL_DB) & (relhi > -HIGH_REL_DB)).mean() * 100)
    # jump: louder than anything heard in the previous ~3 s (ignoring the last 0.5 s), not just louder than half a
    # second ago: in sparse music every note after a rest would otherwise count
    B = int(0.5 * SR / HOP)
    k = int(0.4 * SR / HOP)
    rms = np.convolve((y[: nfr * HOP].reshape(nfr, HOP) ** 2).mean(axis=1), np.ones(k) / k, mode="same")
    st = 10 * np.log10(rms + 1e-10)
    d = st - _trailing_max(st, B)
    jumps = _merge(np.flatnonzero((d > JUMP_DB) & (st > JUMP_FLOOR)), d, 1.0)
    nf = len(y) // HOP
    pk = 20 * np.log10(np.abs(y[: nf * HOP]).reshape(nf, HOP).max(axis=1) + 1e-9)
    dp = pk - _trailing_max(pk, B)
    hits = _merge(np.flatnonzero((dp > HIT_DB) & (pk > HIT_FLOOR)), dp, 1.0)
    return {"dur": len(y) / SR,
            "spikes": _isolated(spikes), "tings": _isolated(tings),
            "jumps": [j for j in jumps if j[0] >= SKIP_START], "hits": [h for h in hits if h[0] >= SKIP_START],
            "stops": find_stops(y), "high_pct": high_pct,
            "worst": max([s[1] for s in spikes], default=0.0), "hf_p99": float(np.percentile(hb_db, 99))}


def analyse(path, deharsh=False):
    r = analyse_signal(load(path, deharsh))
    r["path"] = path
    return r


def find_stops(y, sr=SR):
    """Stop-and-snap events [(time, depth dB)]: a drop > STOP_DB under the recent (3 s) median for >= 0.35 s,
    then back within 3 dB of that median within 1 s. A 'louder than the last 3 s' jump check never sees these."""
    mono = y.mean(axis=1) if y.ndim == 2 else y
    w, h = int(0.1 * sr), int(0.05 * sr)   # short windows: the gaps are only 0.4-0.8 s
    n = max(0, (len(mono) - w) // h)
    if n < 80:
        return []
    fr = sliding_window_view(mono[: (n - 1) * h + w], w)[::h][:n]
    db = 10 * np.log10(np.mean(fr.astype(np.float64) ** 2, axis=1) + 1e-10)
    ev, i = [], 60
    while i < n - 20:
        med = np.median(db[i - 60:i])
        if med > -45 and db[i] < med - STOP_DB:
            j = i
            while j < n and db[j] < med - STOP_DB:
                j += 1
            if (j - i) * 0.05 >= 0.35 and j < n and db[j:j + 20].max() > med - 3:
                ev.append((i * 0.05, float(db[j:j + 20].max() - db[i:j].min())))
            i = j + 20
        else:
            i += 1
    return [e for e in ev if e[0] >= SKIP_START]


def gate_failures(r, high_max=HIGH_MAX_PCT, stops_max=STOPS_MAX):
    """Reasons this result fails the calm-music gates (empty list = passes)."""
    why = []
    if r["jumps"]:
        why.append(f"jumps {len(r['jumps'])}")
    if r["hits"]:
        why.append(f"hits {len(r['hits'])}")
    if r["high_pct"] > high_max:
        why.append(f"high {r['high_pct']:.1f}%")
    if len(r["stops"]) > stops_max * max(1.0, r["dur"] / 150.0):
        why.append(f"stops {len(r['stops'])}")
    return why


def rank_key(r):
    """Lower is cleaner. Spikes and tings only rank: in brushed / strummed / vocal mixes they count normal onsets."""
    return (len(r["spikes"]) + len(r["tings"]), r["high_pct"], r["hf_p99"])


def summary(r):
    ev = lambda k, n: ", ".join(f"{t:.1f}s(+{v:.0f})" for t, v in r[k][:n])  # noqa: E731
    s = (f"{os.path.basename(r.get('path', '-')):28s} {r['dur'] / 60:5.1f} min  spikes {len(r['spikes']):3d}  "
         f"jumps {len(r['jumps']):2d}  hits {len(r['hits']):2d}  tings {len(r['tings']):2d}  high {r['high_pct']:4.1f}%  "
         f"stops {len(r['stops']):2d}  hf_p99 {r['hf_p99']:6.1f} dB")
    for k, n in (("spikes", 6), ("jumps", 4), ("hits", 4), ("tings", 4), ("stops", 5)):
        if r[k]:
            s += f"  | {k} {ev(k, n)}"
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--deharsh", action="store_true", help="measure each file after the de-harsh chain + soften")
    ap.add_argument("--strict", action="store_true", help="exit 1 if any file fails a gate (jumps, hits, high, stops)")
    ap.add_argument("--json", help="write all results to this JSON file")
    ap.add_argument("--high-max", type=float, default=HIGH_MAX_PCT)
    ap.add_argument("--stops-max", type=int, default=STOPS_MAX)
    a = ap.parse_args()
    res, failed = [], False
    for f in a.files:
        r = analyse(f, a.deharsh)
        res.append(r)
        why = gate_failures(r, a.high_max, a.stops_max)
        failed |= bool(why)
        print(summary(r) + (f"  GATE-FAIL: {', '.join(why)}" if why else ""), flush=True)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(res, fh, indent=1)
    if a.strict and failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
