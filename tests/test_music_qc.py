"""Tests for scripts/music (calm background music QC). Audio is synthesised in the test: no music files.

The ordering / timeline / caption logic is pure Python and always runs. The signal checks need numpy and ffmpeg
and are skipped when either is missing (CI installs neither).
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "music"))
import lyrics_captions as LC  # noqa: E402
from asr import first_sung_word  # noqa: E402
from pick_tracks import alternate, separate_takes, take_family  # noqa: E402

try:
    import numpy as np
except ImportError:
    np = None
HAVE_AUDIO = np is not None and shutil.which("ffmpeg") is not None
SR = 48000


class Ordering(unittest.TestCase):
    def test_alternates_and_opens_on_a_song(self):
        ranked = ["bossa-s1.wav", "song-a-s1.wav", "guitar-s2.wav", "song-b-s1.wav", "lofi-s1.wav"]
        self.assertEqual(alternate(ranked), ["song-a-s1.wav", "bossa-s1.wav", "song-b-s1.wav", "guitar-s2.wav"])

    def test_instrumentals_capped_at_songs(self):
        self.assertEqual(alternate(["a.wav", "b.wav", "c.wav", "song-x.wav"]), ["song-x.wav", "a.wav"])
        self.assertEqual(alternate(["a.wav", "b.wav"]), ["a.wav", "b.wav"])  # no songs: keep rank order

    def test_more_songs_than_instrumentals(self):
        self.assertEqual(alternate(["song-1.wav", "song-2.wav", "song-3.wav", "pad.wav"]),
                         ["song-1.wav", "pad.wav", "song-2.wav", "song-3.wav"])


    def test_takes_of_the_same_song_never_adjacent(self):
        self.assertEqual(take_family("music/song-b-s2.wav"), "song-b")
        songs = separate_takes(["song-b-s2.wav", "song-b-s3.wav", "song-a-s1.wav", "song-c-s1.wav"])
        fam = [take_family(s) for s in songs]
        self.assertTrue(all(fam[i] != fam[(i + 1) % len(fam)] for i in range(len(fam))), songs)  # wrap-around too
        self.assertEqual(separate_takes(["song-b-s1.wav", "song-b-s2.wav"]), ["song-b-s1.wav", "song-b-s2.wav"])  # impossible
        order = alternate(["song-b-s2.wav", "song-b-s3.wav", "song-a-s1.wav", "bossa-s1.wav"])
        self.assertEqual(order[0], "song-b-s2.wav")
        self.assertNotIn("song-b-s3.wav", (order[1], order[-1]))


class Onset(unittest.TestCase):
    def test_skips_words_invented_over_an_intro(self):
        words = [[" Subtitles by the community", 0.0, 2.0, 0.4], [" Music", 12.0, 12.5, 0.85],
                 [" Thank", 20.0, 20.3, 0.7], [" you", 20.3, 20.5, 0.7],
                 [" rain", 31.0, 31.4, 0.8], [" on", 31.4, 31.6, 0.9], [" the", 31.6, 31.8, 0.9], [" window", 31.8, 32.5, 0.7]]
        self.assertEqual(first_sung_word(words), 31.0)

    def test_isolated_low_confidence_word_is_not_an_onset(self):
        words = [[" la", 5.0, 5.2, 0.2], [" hey", 15.0, 15.2, 0.3], [" rain", 30.0, 30.4, 0.8], [" falls", 30.4, 30.8, 0.8],
                 [" soft", 30.8, 31.2, 0.8]]
        self.assertEqual(first_sung_word(words), 30.0)
        self.assertIsNone(first_sung_word([[" Music", 0.0, 1.0, 0.9]]))


class Captions(unittest.TestCase):
    def test_timeline_repeats_with_crossfades(self):
        tl = LC.timeline([("a", 0.0, 100.0), ("b", 10.0, 90.0)], seconds=300, xfade=4)
        self.assertEqual([t for t, *_ in tl], ["a", "b", "a", "b"])
        self.assertEqual([t0 for *_, t0 in tl], [0.0, 96.0, 172.0, 268.0])

    def test_parse_lyrics_sections_and_hums(self):
        lines, starts = LC.parse_lyrics("[verse]\nRain on the window\nSteam from the cup\n[chorus]\nStay a while\n")
        self.assertEqual(lines, ["Rain on the window", "Steam from the cup", "Stay a while"])
        self.assertEqual(starts, [0, 2])
        self.assertEqual(LC.parse_lyrics("[verse]\nmm mm\nooh ooh\n"), ([], []))

    def test_align_uses_written_lyrics_not_asr_text(self):
        lines = ["rain on the window", "steam from the cup"]
        words = [[" Rain", 10.0, 10.4, 0.9], [" on", 10.4, 10.6, 0.9], [" the", 10.6, 10.8, 0.9], [" widow", 10.8, 11.5, 0.6],
                 [" steam", 13.0, 13.4, 0.9], [" from", 13.4, 13.6, 0.9], [" a", 13.6, 13.7, 0.5], [" cup", 13.7, 14.2, 0.9]]
        passes = [{"name": "full", "a": 0.0, "b": 30.0, "words": words}]
        placed = LC.place_lines(passes, lines, [0], log=lambda *_: None)
        self.assertEqual([p[2] for p in placed], [0, 1])
        self.assertAlmostEqual(placed[0][0], 10.0, delta=0.5)
        tl = LC.timeline([("song-a.wav", 5.0, 60.0)], seconds=50, xfade=4)
        cues = LC.build_cues(tl, {"song-a.wav": (lines, placed)}, 50)
        self.assertEqual([c[2] for c in cues], lines)            # printed text = lyric, not "widow" / "a cup"
        self.assertAlmostEqual(cues[0][0], placed[0][0] - 5.0)   # shifted by the trimmed start

    def test_vtt_line_position(self):
        d = tempfile.mkdtemp()
        try:
            srt, vtt = os.path.join(d, "x.srt"), os.path.join(d, "x.vtt")
            LC.write_caps([[61.5, 64.0, "Stay a while", "t"]], srt, vtt)
            with open(srt, encoding="utf-8") as a, open(vtt, encoding="utf-8") as b:
                self.assertIn("00:01:01,500 --> 00:01:04,000\nStay a while", a.read())
                self.assertIn("00:01:01.500 --> 00:01:04.000 line:8%", b.read())
        finally:
            shutil.rmtree(d)


def tone(sec, freqs=(220.0, 330.0), amp=0.1):
    t = np.arange(int(sec * SR)) / SR
    y = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)
    return (amp * y * (0.8 + 0.2 * np.sin(2 * np.pi * 0.25 * t))).astype(np.float32)


@unittest.skipUnless(HAVE_AUDIO, "needs numpy and ffmpeg")
class Signal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import harsh_check
        import soften
        import song_end
        cls.H, cls.S, cls.E = harsh_check, soften, song_end
        cls.dir = tempfile.mkdtemp(prefix="music-qc-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def wav(self, name, mono):
        p = os.path.join(self.dir, name)
        self.S.write(p, np.stack([mono, mono], axis=1))
        return p

    def test_calm_track_passes_gates(self):
        r = self.H.analyse(self.wav("calm.wav", tone(20)))
        self.assertEqual(self.H.gate_failures(r), [])

    def test_sudden_loud_entry_is_a_jump_and_soften_tames_it(self):
        y = tone(20, amp=0.02)
        rng = np.random.default_rng(0)
        y[int(12 * SR):] = 0.6 * rng.standard_normal(len(y) - int(12 * SR)).astype(np.float32)
        p = self.wav("jump.wav", y)
        r = self.H.analyse(p)
        self.assertTrue(r["jumps"] or r["hits"], self.H.summary(r))
        out, g, _ = self.S.soften(self.S.read(p))
        seg = slice(int(12 * SR), int(12.3 * SR))
        self.assertLess(np.abs(out[seg]).max(), 0.5 * np.abs(self.S.read(p)[seg]).max())

    def test_high_register_tone_counts_as_high(self):
        r = self.H.analyse(self.wav("high.wav", tone(20, freqs=(220.0, 3200.0))))
        self.assertGreater(r["high_pct"], self.H.HIGH_MAX_PCT)

    def test_stop_and_snap(self):
        y = tone(30)
        for t in range(6, 28, 3):          # 0.5 s gaps, back at full level
            y[int(t * SR):int((t + 0.5) * SR)] = 0
        r = self.H.analyse(self.wav("stops.wav", y))
        self.assertGreaterEqual(len(r["stops"]), 5)
        self.assertEqual(r["jumps"], [])   # the level never exceeds the last 3 s: a jump check alone misses it

    def test_song_end_before_restart(self):
        y = np.concatenate([tone(24), np.zeros(SR, np.float32), tone(5, amp=0.4)])
        cut, total = self.E.song_end(self.wav("restart.wav", y), min_t=20)
        self.assertAlmostEqual(total, 30.0, delta=0.05)
        self.assertAlmostEqual(cut, 24.6, delta=0.3)

    def test_playlist_sequence(self):
        from build_playlist import sequence
        self.assertEqual(sequence([100, 80], 300, 4), [0, 1, 0, 1])
        with self.assertRaises(ValueError):
            sequence([3], 60, 4)


if __name__ == "__main__":
    unittest.main()
