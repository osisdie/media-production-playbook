#!/usr/bin/env python3
"""Lyric captions (SRT + WebVTT) for a long playlist soundtrack built by build_playlist.py.

  python3 scripts/music/lyrics_captions.py --music-dir music/ --soundtrack build/rainy-cafe/soundtrack.wav \
      --out out/rainy-cafe-1h.en [--picks music/picks.txt] [--xfade 4] [--check 3]

1. Rebuilds the playlist timeline with the same rules as build_playlist.py (picks order, per-track window from
   song_end.track_window, list repeated, crossfades, trimmed to the soundtrack length) and checks three segment
   starts against the built soundtrack by cross-correlation, so stale picks / cuts fail loudly.
2. Per vocal track: word-level ASR on the *source* track (asr.py: one full pass + 30 s windows, cached).
3. ASR words are aligned to the known lyric lines (dynamic programming that prefers lines in order and allows
   repeats; Chinese is compared as toneless pinyin when pypinyin is installed, so homophone errors still match).
   The caption text is always the written lyric, never the ASR text. Lines the ASR passes disagree on
   (start spread > MAX_SPREAD) or that cannot be placed confidently are dropped: a missing line is better than
   a wrong one. Lines last until the next line, at most MAX_CUE s.
4. Writes <out>.srt and <out>.vtt. The VTT cues carry `line:8%` (near the top) so they stay clear of text burned
   into the bottom of the picture; SRT has no position (players put it at the bottom).

Lyrics: <music-dir>/lyrics.json = {"song-a": {"lyrics": "[verse]\\nfirst line\\n...", "language": "en"}, ...}
keyed by track name without extension, or without a trailing -sN seed suffix (song-a-s1.wav -> "song-a").
Section tags like [verse] mark where a repeat may restart. Tracks with no lyrics or only hums get no cues.
Needs ffmpeg, numpy and faster-whisper (see asr.py: MUSIC_ASR_PYTHON); pypinyin is optional (Chinese only).
"""
import argparse
import functools
import json
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asr  # noqa: E402

try:
    from pypinyin import lazy_pinyin
except ImportError:  # optional: without it CJK characters are compared as written
    def lazy_pinyin(s):
        return list(s)

MAX_CUE = 6.0          # a line stays at most this long ...
HOLD = 2.0             # ... and at most this long after its last sung word
MIN_CUE = 1.5
MAX_SPREAD = 0.8       # drop a line when ASR passes put its start further apart than this
SIM_OK, SIM_SEQ = 0.60, 0.45   # accept a line at this similarity, or at SIM_SEQ when it follows the line before it
FILLER = {"mm", "mmm", "hmm", "ooh", "oh", "ah", "aah", "la", "na", "da", "hm", "uh"}
CJK = re.compile(r"[\u3400-\u9fff]")


# ---------------------------------------------------------------- timeline (mirrors build_playlist.py)

def timeline(cuts, seconds, xfade):
    """cuts: [(track, start, end)] in playlist order -> [(track, start, end, t0 in soundtrack)], same loop as
    build_playlist.sequence()."""
    if not cuts or min(c[2] - c[1] for c in cuts) <= xfade:
        raise ValueError("need tracks longer than the crossfade")
    seq, total = [], 0.0
    while total < seconds + xfade:
        for c in cuts:
            seq.append(c)
            total += (c[2] - c[1]) - xfade
            if total >= seconds + xfade:
                break
    out, t0 = [], 0.0
    for t, a, b in seq:
        out.append((t, a, b, t0))
        t0 += (b - a) - xfade
    return out


def xcorr_offset(src, snd, guess, src_at, n=4.0, search=1.5):
    """Find src[src_at : src_at+n] in the soundtrack near `guess`: (offset s, normalised peak)."""
    import numpy as np
    a = asr.load(src, src_at, n)
    b = asr.load(snd, max(0, guess - search), n + 2 * search)
    a = (a - a.mean()) / (a.std() + 1e-9)
    m = len(b) - len(a) + 1
    if m <= 0:
        return None, 0.0
    L = 1 << int(np.ceil(np.log2(len(b) + len(a))))
    c = np.fft.irfft(np.fft.rfft(b, L) * np.conj(np.fft.rfft(a, L)), L)[:m]
    cs = np.concatenate([[0], np.cumsum(b.astype(np.float64) ** 2)])
    c = c / (np.sqrt(np.maximum(cs[len(a):len(a) + m] - cs[:m], 1e-9)) * np.sqrt(len(a)))
    k = int(np.argmax(c))
    return max(0, guess - search) + k / asr.SR - guess, float(c[k])


# ---------------------------------------------------------------- lyrics

def units(text):
    """Comparable units: pinyin (or the character) per CJK char, lowercase per latin word."""
    out = []
    for m in re.finditer(r"[\u3400-\u9fff]|[A-Za-z']+", text):
        s = m.group()
        out.append(lazy_pinyin(s)[0] if CJK.match(s) else s.lower().replace("'", ""))
    return out


def parse_lyrics(text):
    """Lyric text -> (lines, section start indices). Lines that are only hums -> ([], [])."""
    lines, starts = [], []
    for raw in text.splitlines():
        raw = raw.strip()
        if raw.startswith("["):
            starts.append(len(lines))
        elif raw:
            lines.append(raw)
    if not lines or all(set(units(ln)) <= FILLER for ln in lines):
        return [], []
    return lines, sorted(set(starts) | {0})


def lyric_entry(lyrics, track):
    name = os.path.splitext(os.path.basename(track))[0]
    e = lyrics.get(name) or lyrics.get(re.sub(r"-s\d+$", "", name))
    if not e or e.get("instrumental") or not e.get("lyrics"):
        return [], [], None
    lines, starts = parse_lyrics(e["lyrics"])
    return lines, starts, e.get("language")


# ---------------------------------------------------------------- alignment (pure Python)

def lev(a, b, sub=None):
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            s = sub(a[i - 1], b[j - 1]) if sub else (a[i - 1] != b[j - 1])
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + s)
        prev = cur
    return prev[-1]


@functools.lru_cache(maxsize=None)
def ucost(a, b):
    return 0.0 if a == b else lev(a, b) / max(len(a), len(b))


def word_units(words):
    """ASR words [[w, s, e, p]] -> [(unit, s, e, word index, word s, word e, units in word)]."""
    out = []
    for wi, (w, s, e, _) in enumerate(words):
        us = units(w)
        for k, u in enumerate(us):
            d = (e - s) / len(us)
            out.append((u, s + k * d, s + (k + 1) * d, wi, s, e, len(us)))
    return out


def first_anchor(L, u):
    """(lyric index, asr index) of the first good match on the edit-distance path between L and u."""
    n, m = len(L), len(u)
    D = [[0.0] * (m + 1) for _ in range(n + 1)]
    for a in range(n + 1):
        for b in range(m + 1):
            D[a][b] = a + b if a == 0 or b == 0 else min(D[a - 1][b] + 1, D[a][b - 1] + 1,
                                                           D[a - 1][b - 1] + ucost(L[a - 1], u[b - 1]))
    a, b, pairs = n, m, []
    while a > 0 and b > 0:
        c = ucost(L[a - 1], u[b - 1])
        if abs(D[a][b] - (D[a - 1][b - 1] + c)) < 1e-9:
            if c <= 0.34:
                pairs.append((a - 1, b - 1))
            a, b = a - 1, b - 1
        elif abs(D[a][b] - (D[a - 1][b] + 1)) < 1e-9:
            a -= 1
        else:
            b -= 1
    return pairs[-1] if pairs else (0, 0)


def line_start(U, i, j, L):
    """Start of a sung line from ASR units U[i:j] matched to lyric units L.

    Whisper glues a line's first word onto the previous word or window start (start too early, end stable) and
    may miss the first words. So: anchor on the first well-recognised unit (lyric index p), take a reliable time
    for it, and go back p syllables (syllable = median unit length in this line, clamped to 0.35-1.0 s)."""
    p, k = first_anchor(L, [x[0] for x in U[i:j]])
    k += i
    rest = [(x[5] - x[4]) / x[6] for x in U[i:j] if x[3] != U[i][3]]
    d = min(1.0, max(0.35, statistics.median(rest) if rest else 0.6))
    u0 = U[k]
    if k > i or (i > 0 and U[i - 1][3] == u0[3]):
        t = u0[1]   # start of a later unit = end of the word before it: reliable
    else:
        t = max(u0[4], u0[5] - u0[6] * d) + (u0[1] - u0[4])
    return t - p * d


def align(U, lines, sec_starts):
    """DP over ASR units: each span is skipped or one lyric line. Returns [(line, i, j, sim, previous line)]."""
    L = [units(ln) for ln in lines]
    N, K = len(U), len(lines)
    u = [x[0] for x in U]
    NEG = -1e9
    best = [[NEG] * (K + 1) for _ in range(N + 1)]   # state K = nothing placed yet
    back = [[None] * (K + 1) for _ in range(N + 1)]
    best[0][K] = 0.0
    cache = {}

    def sim(ln, i, j):
        if (ln, i, j) not in cache:
            cache[(ln, i, j)] = 1 - lev(L[ln], u[i:j], ucost) / max(len(L[ln]), j - i)
        return cache[(ln, i, j)]

    def order(s, ln):
        if s == K:
            return 0.0
        if ln == s + 1:
            return 1.0
        if ln == s or ln in sec_starts:
            return 0.5
        return -1.5

    for i in range(N + 1):
        for s in range(K + 1):
            v = best[i][s]
            if v <= NEG / 2:
                continue
            if i < N and v > best[i + 1][s]:
                best[i + 1][s], back[i + 1][s] = v, (i, s, None)
            for ln in range(K):
                m = len(L[ln])
                for n in range(max(1, int(0.5 * m)), int(1.6 * m) + 2):
                    j = i + n
                    if j > N:
                        break
                    sc = sim(ln, i, j)
                    if sc < 0.35:
                        continue
                    g = v + m * (sc - 0.45) + order(s, ln)
                    if g > best[j][ln]:
                        best[j][ln], back[j][ln] = g, (i, s, (ln, sc))
    s = max(range(K + 1), key=lambda k: best[N][k])
    j, out = N, []
    while j > 0:
        i, ps, m = back[j][s]
        if m:
            out.append((m[0], i, j, m[1], ps if ps != K else None))
        j, s = i, ps
    return out[::-1]


def place_lines(passes, lines, sec_starts, log=print):
    """Candidates from every ASR pass -> [[start, last word end, line index, similarity, pass name]]."""
    cand = []
    for p in passes:
        U = word_units(p["words"])
        if not U:
            continue
        for ln, i, j, sc, prev in align(U, lines, sec_starts):
            s, e = line_start(U, i, j, units(lines[ln])), U[j - 1][2]
            if p["name"] != "full" and ((p["a"] > 0 and U[i][1] < p["a"] + 0.5) or e > p["b"] - 0.5):
                continue  # cut by the window edge: its start / end can't be trusted
            seq = prev is not None and (ln == prev + 1 or ln == prev)
            if sc >= SIM_OK or (sc >= SIM_SEQ and seq):
                cand.append([s, e, ln, sc, p["name"]])
    cand.sort(key=lambda c: (-c[3], c[4] != "full"))   # best first; the full pass wins ties
    kept = []
    for c in cand:
        if any(k[2] == c[2] and abs(k[0] - c[0]) < 4 for k in kept):
            continue
        others = [o[0] for o in cand if o is not c and o[2] == c[2] and abs(o[0] - c[0]) < 4]
        if others and max(abs(o - c[0]) for o in others) > MAX_SPREAD:
            log(f"    drop {lines[c[2]]!r} at {c[0]:.1f} s: ASR passes disagree ({', '.join(f'{o:.1f}' for o in others)})")
            continue
        if any(c[0] < k[1] - 0.5 and k[0] < c[1] - 0.5 for k in kept):
            continue  # overlaps a better-placed different line
        kept.append(c)
    return sorted(kept)


def build_cues(tl, per_track, seconds):
    """tl: timeline(); per_track: {track: (lines, kept placements)} -> [[start, end, text, track]] on the soundtrack."""
    cues = []
    for t, s0, e0, t0 in tl:
        if t not in per_track:
            continue
        lines, kept = per_track[t]
        kept = [p for p in kept if s0 <= p[0] < e0 - 1.0]
        for k, (s, e, ln, _sc, _n) in enumerate(kept):
            nxt = kept[k + 1][0] if k + 1 < len(kept) else e0
            end = min(nxt, s + MAX_CUE, max(e + HOLD, s + MIN_CUE), e0)
            cues.append([t0 + s - s0, t0 + end - s0, lines[ln], t])
    cues = sorted(c for c in cues if c[0] < seconds - 1.0)
    for k in range(len(cues)):  # at a crossfade a line from the next track cuts the previous one short
        if k + 1 < len(cues):
            cues[k][1] = min(cues[k][1], cues[k + 1][0] - 0.05)
        cues[k][1] = min(cues[k][1], seconds)
    return cues


# ---------------------------------------------------------------- output

def ts(t, sep):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


def write_caps(cues, srt, vtt, vtt_line="8%"):
    with open(srt, "w", encoding="utf-8") as f:
        for k, (a, b, text, _) in enumerate(cues, 1):
            f.write(f"{k}\n{ts(a, ',')} --> {ts(b, ',')}\n{text}\n\n")
    with open(vtt, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        pos = f" line:{vtt_line}" if vtt_line else ""
        for k, (a, b, text, _) in enumerate(cues, 1):
            f.write(f"{k}\n{ts(a, '.')} --> {ts(b, '.')}{pos}\n{text}\n\n")


def check_timeline(tl, snd):
    """Three segment starts (early / middle / late, different tracks) must be where the timeline says."""
    seen, ks = set(), []
    for k0 in (1, len(tl) // 2, len(tl) - 2):
        if not 0 <= k0 < len(tl):
            continue
        k = next((k for k in list(range(k0, len(tl) - 1)) + list(range(k0 - 1, 0, -1)) if tl[k][0] not in seen), k0)
        seen.add(tl[k][0])
        if k not in ks:
            ks.append(k)
    for k in ks:
        t, s0, _e0, t0 = tl[k]
        off, pk = xcorr_offset(t, snd, t0 + 20, s0 + 20)
        print(f"  check seg {k:2d} {os.path.basename(t):16s} at {t0 + 20:7.1f} s: offset {(off or 0) * 1000:+6.0f} ms, corr {pk:.2f}")
        if off is None or pk < 0.5 or abs(off) > 0.1:
            sys.exit("timeline does not match the soundtrack: picks / cuts / xfade changed since it was built?")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--music-dir", required=True)
    ap.add_argument("--soundtrack", required=True, help="the built soundtrack (length + timeline check)")
    ap.add_argument("--out", required=True, help="output stem: writes <out>.srt and <out>.vtt")
    ap.add_argument("--picks", help="default <music-dir>/picks.txt")
    ap.add_argument("--lyrics", help="default <music-dir>/lyrics.json")
    ap.add_argument("--seconds", type=float, help="soundtrack length (default: measured)")
    ap.add_argument("--xfade", type=float, default=4.0)
    ap.add_argument("--vtt-line", default="8%", help="WebVTT line setting ('' = player default, bottom)")
    ap.add_argument("--check", type=int, default=0, help="spot-check N cues by ASR on the soundtrack itself")
    a = ap.parse_args()
    asr.reexec_with_asr_python()
    from build_playlist import dur
    from song_end import track_window
    md = a.music_dir
    with open(a.picks or os.path.join(md, "picks.txt"), encoding="utf-8") as fh:
        tracks = [os.path.join(md, n.strip()) for n in fh if n.strip()]
    with open(a.lyrics or os.path.join(md, "lyrics.json"), encoding="utf-8") as fh:
        lyrics = json.load(fh)
    seconds = a.seconds or dur(a.soundtrack)
    cuts = [(t,) + track_window(t)[:2] for t in tracks]
    tl = timeline(cuts, seconds, a.xfade)
    print(f"{len(tracks)} tracks, {seconds:.1f} s, xfade {a.xfade}: {len(tl)} segments")
    check_timeline(tl, a.soundtrack)

    per_track, langs = {}, {}
    for t, s0, e0 in cuts:
        if t in per_track:
            continue
        lines, secs, lang = lyric_entry(lyrics, t)
        if not lines:
            continue
        placed = place_lines(asr.asr_cached(t, lang), lines, secs)
        per_track[t] = (lines, placed)
        langs[t] = lang
        inside = sum(1 for p in placed if s0 <= p[0] < e0 - 1.0)
        print(f"  {os.path.basename(t)}: {len(placed)} placements ({len({p[2] for p in placed})}/{len(lines)} lines), "
              f"{inside} inside the used {s0:.1f}-{e0:.1f} s")
    cues = build_cues(tl, per_track, seconds)
    write_caps(cues, a.out + ".srt", a.out + ".vtt", a.vtt_line)
    print(f"-> {a.out}.srt / .vtt: {len(cues)} cues, overlaps {sum(1 for x, y in zip(cues, cues[1:]) if y[0] < x[1])}")

    if a.check and cues:
        step = max(1, len(cues) // a.check)
        for c in cues[step // 2::step][: a.check]:
            a0 = max(0.0, c[0] - 4)
            U = word_units(asr.transcribe(asr.load(a.soundtrack, a0, 12.0), langs[c[3]], a0))
            L = units(c[2])
            spans = [(1 - lev(L, [x[0] for x in U[i:j]], ucost) / max(len(L), j - i), -abs(U[i][1] - c[0]), i, j)
                     for i in range(len(U)) for j in range(i + 1, min(len(U), i + 2 * len(L)) + 1)]
            if not spans or max(spans)[0] < SIM_SEQ:
                print(f"  spot {ts(c[0], '.')} {c[2]}: not recognised in the soundtrack")
                continue
            sc, _, i, j = max(spans)
            st = line_start(U, i, j, L)
            print(f"  spot {ts(c[0], '.')} {c[2]}: soundtrack ASR start {ts(st, '.')} (sim {sc:.2f}) -> cue {c[0] - st:+.2f} s")


if __name__ == "__main__":
    main()
