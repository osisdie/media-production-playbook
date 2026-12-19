#!/usr/bin/env python3
"""Procedural nature bed: stream / wind / hush, made from filtered noise. No samples, no licences, no transients.

  python3 scripts/music/nature_bed.py stream 3600 build/rainy-cafe/nature.wav [--seed 1] [--lufs -24]

Optional bed to mix under (or instead of) music. Everything stays below ~2.8 kHz and only moves slowly (swells
over seconds), so it can play all night without a single click, splash or gust that could startle a sleeper.
Recorded nature sounds usually fail harsh_check.py (bird chirps, water splashes, wind gusts). Kinds:
  stream  brown + pink noise, 120 Hz - 2.5 kHz, with a slow 'babble' (smoothed random level in the 500-1500 Hz band)
  wind    brown noise whose low-pass cutoff and level drift between gusts over 8-20 s (no whistle: no narrow band)
  hush    very soft, steady pink noise below 1.5 kHz (snowfall / room tone), with a tiny slow swell
Writes 48 kHz stereo 24-bit, decorrelated left/right, loudness-normalised with ffmpeg loudnorm (linear).
Needs numpy and ffmpeg. Holds the whole file in memory (about 1.4 GB of float64 for an hour of stereo).
"""
import argparse, os, subprocess, tempfile
import numpy as np

SR = 48000


def smooth_random(n, rate_hz, rng, lo=0.0, hi=1.0):
    """Random curve with about `rate_hz` independent points per second, cosine-interpolated (no corners)."""
    k = max(2, int(n / SR * rate_hz) + 2)
    pts = rng.uniform(lo, hi, k)
    x = np.linspace(0, k - 1, n)
    i = np.floor(x).astype(int).clip(0, k - 2)
    f = x - i
    w = (1 - np.cos(np.pi * f)) / 2
    return pts[i] * (1 - w) + pts[i + 1] * w


def coloured(n, rng, kind):
    """White -> pink (1/f) or brown (1/f^2) via FFT shaping."""
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    f[0] = f[1]
    spec *= f ** (-0.5 if kind == "pink" else -1.0)
    y = np.fft.irfft(spec, n)
    return y / (np.abs(y).max() + 1e-9)


def band(y, lo, hi):
    spec = np.fft.rfft(y)
    f = np.fft.rfftfreq(len(y), 1 / SR)
    # smooth (raised-cosine) skirts, one octave wide, so the band has no ringing edges
    g = np.ones_like(f)
    if lo:
        g *= np.clip(np.log2(np.maximum(f, 1) / (lo / 2)), 0, 1)
    if hi:
        g *= np.clip(np.log2((hi * 2) / np.maximum(f, 1)), 0, 1)
    g = (1 - np.cos(np.pi * g)) / 2
    return np.fft.irfft(spec * g, len(y))


def channel(n, kind, rng):
    if kind == "stream":
        body = band(0.7 * coloured(n, rng, "brown") + 0.3 * coloured(n, rng, "pink"), 120, 2500)
        babble = band(coloured(n, rng, "pink"), 500, 1500) * smooth_random(n, 4.0, rng, 0.2, 1.0)
        y = body + 0.35 * babble / (np.abs(babble).max() + 1e-9) * np.abs(body).max()
        y *= smooth_random(n, 0.08, rng, 0.85, 1.0)
    elif kind == "wind":
        dark = band(coloured(n, rng, "brown"), 60, 400)
        light = band(coloured(n, rng, "brown"), 60, 1200)
        m = smooth_random(n, 0.07, rng, 0.0, 1.0)          # gusts: 8-20 s
        y = (1 - m) * dark + m * light
        y *= 0.45 + 0.55 * smooth_random(n, 0.07, rng, 0.0, 1.0)
    elif kind == "hush":
        y = band(coloured(n, rng, "pink"), 80, 1500) * smooth_random(n, 0.05, rng, 0.9, 1.0)
    else:
        raise SystemExit(f"unknown kind {kind}")
    return y


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["stream", "wind", "hush"])
    ap.add_argument("seconds", type=float)
    ap.add_argument("out")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--lufs", type=float, default=-24.0)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    n = int(a.seconds * SR)
    x = np.stack([channel(n, a.kind, rng), channel(n, a.kind, rng)], axis=1)
    fade = int(3 * SR)
    x[:fade] *= np.linspace(0, 1, fade)[:, None]
    x[-fade:] *= np.linspace(1, 0, fade)[:, None]
    x /= np.abs(x).max() + 1e-9
    d = tempfile.mkdtemp(prefix="nature-")
    raw = os.path.join(d, "raw.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-", "-c:a", "pcm_f32le", raw],
                   input=(0.5 * x).astype(np.float32).tobytes(), check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-af", f"loudnorm=I={a.lufs}:TP=-6:LRA=20:linear=true",
                    "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s24le", a.out], check=True)
    os.remove(raw)
    os.rmdir(d)
    print(f"{a.kind} {a.seconds:.0f}s -> {a.out}")


if __name__ == "__main__":
    main()
