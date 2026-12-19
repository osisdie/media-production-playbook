#!/usr/bin/env python3
"""Pick and order the cleanest tracks for a calm playlist: gate, rank, then alternate songs and instrumentals.

  python3 scripts/music/pick_tracks.py music/ --keep 8 --deharsh          # writes music/picks.txt + music/check.txt

1. measure every *.wav in the directory with harsh_check (use --deharsh if build_playlist.py will use it)
2. drop files listed in <dir>/exclude.txt (one name per line; for tracks a human listen rejected)
3. GATES: any jump or hit, high-register notes above --high-max %, or more than --stops-max stop-and-snaps
   per 150 s fails the track. These are what startle a listener.
4. RANK the rest by spikes + tings (then high %): in brushed / strummed / vocal mixes those count ordinary onsets,
   so they only decide which of the passing tracks are cleanest. Keep the best --keep.
5. ORDER: songs (name starts with "song") and instrumentals alternate, the playlist opens on a song, and there are
   never more instrumentals than songs (--no-alternate keeps rank order, e.g. for instrumental-only playlists).
   Two takes of the same song (song-b-s2 / song-b-s3: same lyrics) are never adjacent, wrap-around included.
Writes the ordered names to <dir>/picks.txt (or --out) and the measurement table to <dir>/check.txt.
Needs numpy and ffmpeg (the ordering logic itself is pure Python).
"""
import argparse
import glob
import itertools
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def read_exclude(music_dir):
    p = os.path.join(music_dir, "exclude.txt")
    if not os.path.exists(p):
        return set()
    with open(p, encoding="utf-8") as fh:
        return {ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")}


def is_song(name, prefix="song"):
    return os.path.basename(name).startswith(prefix)


def take_family(name):
    """song-b-s2.wav -> song-b: takes (seeds) of the same song share lyrics."""
    return re.sub(r"-s\d+$", "", os.path.splitext(os.path.basename(name))[0])


def separate_takes(songs, max_search=7):
    """Reorder so two takes of the same song are never adjacent, wrap-around included (the playlist repeats).
    Brute force over permutations (first valid one = closest to rank order); unchanged if none exists or the
    list is longer than max_search."""
    if len(songs) < 2 or len(songs) > max_search:
        return list(songs)
    for perm in itertools.permutations(songs):
        if all(take_family(perm[i]) != take_family(perm[(i + 1) % len(perm)]) for i in range(len(perm))):
            return list(perm)
    return list(songs)


def alternate(names, prefix="song", songs_first=True):
    """Songs and instrumentals alternate, opening on a song; instrumentals are capped at the number of songs
    (at least one), so two instrumentals never play back to back. Takes of the same song are kept apart."""
    songs = separate_takes([n for n in names if is_song(n, prefix)])
    others = [n for n in names if not is_song(n, prefix)]
    if not songs:
        return others
    others = others[: max(1, len(songs))]
    first, second = (songs, others) if songs_first else (others, songs)
    order = []
    for k in range(max(len(songs), len(others))):
        if k < len(first):
            order.append(first[k])
        if k < len(second):
            order.append(second[k])
    return order


def choose(results, keep, high_max, stops_max, exclude=(), log=print):
    """results: harsh_check result dicts (with "path"). Returns names of the best `keep` passing tracks, cleanest first."""
    from harsh_check import gate_failures, rank_key
    ok = []
    for r in results:
        n = os.path.basename(r["path"])
        if n in exclude:
            log(f"excluded {n} (exclude.txt)")
            continue
        why = gate_failures(r, high_max, stops_max)
        if why:
            log(f"gate-fail {n}: {', '.join(why)}")
            continue
        ok.append(r)
    ok.sort(key=rank_key)
    return [os.path.basename(r["path"]) for r in ok[:keep]]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("music_dir")
    ap.add_argument("--keep", type=int, default=8)
    ap.add_argument("--deharsh", action="store_true")
    ap.add_argument("--high-max", type=float, default=3.0)
    ap.add_argument("--stops-max", type=int, default=2)
    ap.add_argument("--song-prefix", default=os.environ.get("MUSIC_SONG_PREFIX", "song"))
    ap.add_argument("--no-alternate", action="store_true", help="keep rank order (instrumental-only playlists)")
    ap.add_argument("--out", help="default <music_dir>/picks.txt")
    a = ap.parse_args()
    import harsh_check as H
    files = sorted(glob.glob(os.path.join(a.music_dir, "*.wav")))
    if not files:
        sys.exit(f"no .wav files in {a.music_dir}")
    results, table = [], []
    for f in files:
        r = H.analyse(f, a.deharsh)
        results.append(r)
        table.append(H.summary(r))
        print(table[-1], flush=True)
    with open(os.path.join(a.music_dir, "check.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(table) + "\n")
    best = choose(results, a.keep, a.high_max, a.stops_max, read_exclude(a.music_dir))
    order = best if a.no_alternate else alternate(best, a.song_prefix)
    if not order:
        sys.exit("no track passed the gates")
    out = a.out or os.path.join(a.music_dir, "picks.txt")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(order) + "\n")
    print("picked (ordered):", " ".join(order))
    print("passed but dropped:", " ".join(n for n in best if n not in order) or "-")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
