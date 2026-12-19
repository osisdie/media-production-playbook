#!/usr/bin/env python3
"""Put a soundtrack under an existing video (video stream copied) and check the *encoded* audio.

  python3 scripts/music/remux_audio.py --video in.mp4 --audio soundtrack.wav --out out/rainy-cafe-1h.mp4

AAC encoding raises true peak by about 1 dB on vocal / brush material, so a WAV that measures -2.5 dBTP can come
out at -1.5 or higher. This script:
  1. limits at 4x oversampling (192 kHz) to --limit dBFS before the encoder (default -4),
  2. encodes AAC (--bitrate, default 192k, 48 kHz stereo), strips metadata, +faststart,
  3. measures the encoded file (ebur128 true peak + integrated loudness) and exits 1 if true peak > --max-tp
     (default -1.5 dBTP). Check the file you ship, not the WAV you fed in.
Needs ffmpeg only.
"""
import argparse
import re
import subprocess
import sys


def measure(path):
    """(integrated LUFS, true peak dBTP) of the first audio stream."""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-map", "0:a:0",
                          "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True).stderr
    summ = err[err.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+|-inf) LUFS", summ)
    tp = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS", summ)
    if not (i and tp):
        raise RuntimeError(f"could not measure {path}")
    return float(i.group(1)), float(tp.group(1))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=float, default=-4.0, help="oversampled limiter ceiling, dBFS")
    ap.add_argument("--max-tp", type=float, default=-1.5, help="fail if the encoded true peak is above this")
    ap.add_argument("--bitrate", default="192k")
    a = ap.parse_args()
    lim = 10 ** (a.limit / 20)
    af = f"aresample=192000,alimiter=limit={lim:.3f}:attack=1:release=80:level=false,aresample=48000"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", a.video, "-i", a.audio,
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", af, "-c:a", "aac", "-b:a", a.bitrate,
                    "-ar", "48000", "-ac", "2", "-shortest", "-map_metadata", "-1", "-map_chapters", "-1",
                    "-metadata:s:v:0", "handler_name=", "-metadata:s:a:0", "handler_name=", "-movflags", "+faststart",
                    a.out], check=True)
    i, tp = measure(a.out)
    ok = tp <= a.max_tp
    print(f"{a.out}: {i:.1f} LUFS, true peak {tp:.2f} dBTP (max {a.max_tp}) {'OK' if ok else 'FAIL'}")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
