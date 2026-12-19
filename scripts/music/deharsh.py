"""Static de-harsh chain for calm background music (one ffmpeg filter, stereo in -> stereo out).

Rule: tone shaping above 4 kHz is *static* (shelves, low-pass). Nothing here moves the high band on its own.

An earlier design split the signal at 4 kHz and put a fast compressor (0.1 ms attack, 20:1) on the top band. It
measured well (no spikes left) but sounded worse on long listening: every note onset ducked the whole top band,
which then swelled back within ~80-400 ms, so the generator's faint high-frequency grain and any stationary
4-6 kHz tonal lines 'breathed' in time with the notes. Listeners heard it as a metallic layer riding on every
phrase. On a spectrogram it shows as dark vertical stripes at each onset where the raw track has bright ones.

So the chain is:
  * slow, gentle full-band compression (soft dynamics, no pumping),
  * a -6 dB high shelf from 5 kHz,
  * a low-pass (default 8 kHz, two 2-pole stages): brushes and sibilants stay soft, voices stay clear.
    Felt piano / cello / strings need even less up there; 11 kHz is a reasonable brighter setting.
Sudden loud entries are handled by the full-band startle limiter in soften.py, not here.
Used by build_playlist.py (--deharsh), harsh_check.py (--deharsh) and pick_tracks.py (--deharsh).
"""


def chain(lowpass_hz=8000, shelf_db=-6.0, shelf_hz=5000):
    return (f"acompressor=threshold=0.1:ratio=2.5:attack=40:release=600:knee=6,"
            f"highshelf=f={shelf_hz}:g={shelf_db},lowpass=f={lowpass_hz},lowpass=f={lowpass_hz}")


CHAIN = chain()
