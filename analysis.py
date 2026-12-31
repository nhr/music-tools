"""Audio checks for music_add.py. Same file in, same answer out: no randomness and no network."""
import re
import struct
import subprocess
from pathlib import Path

import numpy as np

RATE = 11025
GRID = [("beat", ">u2"), ("tempo", ">u2"), ("ms", ">u4")]
# Weights for (change per beat, change per bar, section changes, bass), fitted on hand-placed cues.
BAR_WEIGHTS = np.array([0.99, 0.02, 0.37, 0.33])

NOTES = {"C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4, "F": 5, "F#": 6, "GB": 6,
         "G": 7, "G#": 8, "AB": 8, "A": 9, "A#": 10, "BB": 10, "B": 11, "CB": 11, "E#": 5, "FB": 4, "B#": 0}


def camelot(text):
    """'8A', '08a', 'Am', 'F# minor' or 'Bb' -> Camelot. None if it is not a key."""
    s = str(text or "").strip().replace("♯", "#").replace("♭", "b")
    m = re.fullmatch(r"0?([1-9]|1[0-2])\s*([ABab])", s)
    if m:
        return m[1] + m[2].upper()
    m = re.fullmatch(r"([A-Ga-g][#b]?)\s*(m|min|minor|maj|major|M)?", s)
    if not m or m[1].upper() not in NOTES:
        return None
    note, minor = NOTES[m[1].upper()], m[2] in ("m", "min", "minor")
    # C major is 8B and A minor is 8A; each fifth up adds one.
    return f"{((note + 3 if minor else note) * 7 + 7) % 12 + 1}{'A' if minor else 'B'}"


def decode(path, rate=RATE):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(rate),
                        "-f", "s16le", "-"], capture_output=True)
    if r.returncode or not r.stdout:
        raise RuntimeError("ffmpeg could not read the audio")
    return r.stdout


def detect_key(path, tool):
    r = subprocess.run([str(tool), "44100"], input=decode(path, 44100), capture_output=True)
    return camelot(r.stdout.decode().strip()) if r.returncode == 0 else None


def grid_span(data):
    """(offset, end) of the beat entries in a rekordbox .DAT file, or None."""
    pos = struct.unpack(">I", data[4:8])[0]
    while pos + 12 <= len(data):
        head, size = struct.unpack(">II", data[pos + 4:pos + 12])
        if data[pos:pos + 4] == b"PQTZ":
            return pos + head, pos + size
        if size <= 0:
            return None
        pos += size
    return None


def read_grid(dat):
    data = Path(dat).read_bytes()
    span = grid_span(data)
    return np.frombuffer(data[span[0]:span[1]], dtype=GRID) if span else np.empty(0, dtype=GRID)


def _lag(a, b):
    a, b, n = a - a.mean(), b - b.mean(), len(a)
    c = np.fft.irfft(np.conj(np.fft.rfft(a)) * np.fft.rfft(b), n)
    k = int(c.argmax())
    return (k - n if k > n / 2 else k), float(c[k] / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def drift(pcm, ms):
    """How far the audio's beats move against the grid, in ms. None when there is no clear pulse."""
    win, hop, bins = 256, 44, 96
    frames = np.lib.stride_tricks.sliding_window_view(pcm, win)[::hop]
    spec = np.log1p(50 * np.abs(np.fft.rfft(frames * np.hanning(win).astype(np.float32), axis=1)))
    onset = np.r_[0, np.maximum(np.diff(spec, axis=0), 0).sum(1)]
    t = (np.arange(len(onset)) * hop + win / 2) / RATE * 1000
    i = np.clip(np.searchsorted(ms, t, "right") - 1, 0, len(ms) - 2)
    phase = (t - ms[i]) / (ms[i + 1] - ms[i])
    inside, beat = (t >= ms[0]) & (t < ms[-1]), float(np.median(np.diff(ms)))
    kernel = np.array([1, 2, 3, 2, 1]) / 9
    ref, moved, track, windows = None, 0.0, [], 0
    for start in np.arange(ms[0], ms[-1] - 8000, 12000):
        windows += 1
        m = inside & (t >= start) & (t < start + 12000)
        b = (phase[m] * bins).astype(int) % bins
        h = np.bincount(b, onset[m], minlength=bins) / np.maximum(np.bincount(b, minlength=bins), 1)
        h = np.convolve(np.r_[h[-2:], h, h[:2]], kernel, "same")[2:-2]
        if (h.max() - np.median(h)) / (h.mean() + 1e-9) <= 0.25:
            continue
        if ref is not None:
            q, similar = _lag(ref, h)
            if similar < 0.35:
                continue
            step = q / bins * beat
            moved += step - beat / 2 * round(step / (beat / 2)) if abs(abs(step) - beat / 2) < 0.08 * beat else step
        ref = h
        track.append(moved)
    if len(track) < 5 or len(track) < windows / 2:
        return None
    y = np.array([np.median(track[max(0, k - 1):k + 2]) for k in range(len(track))])
    return round(float(np.percentile(y, 95) - np.percentile(y, 5)))


def bar_start(pcm, ms, beats):
    """The number rekordbox gives the beat that sounds like beat 1.

    Only a second opinion. On 750 tracks with hand-placed cues, rekordbox was right 99% of the time when
    the two agreed, but when they differed this was right only about half as often as rekordbox. So a
    difference is a reason to look, never a reason to move the grid.
    """
    win, hop, n = 1024, 256, len(ms) - 1
    frames = np.lib.stride_tricks.sliding_window_view(pcm, win)[::hop]
    spec = np.abs(np.fft.rfft(frames * np.hanning(win).astype(np.float32), axis=1))
    t = (np.arange(len(spec)) * hop + win / 2) / RATE * 1000
    edges = np.unique(np.geomspace(2, 512, 33).astype(int))
    bands = np.log1p(20 * np.add.reduceat(spec, edges[:-1], axis=1))
    i = np.searchsorted(ms, t, "right") - 1
    ok = (i >= 0) & (i < n)
    x = np.zeros((n, bands.shape[1]))
    np.add.at(x, i[ok], bands[ok])
    x /= np.maximum(np.bincount(i[ok], minlength=n), 1)[:, None]
    low = x[:, :8].mean(1)
    per_beat = np.r_[0, np.linalg.norm(np.diff(x, axis=0), axis=1)]
    total, per_bar = np.vstack([np.zeros(x.shape[1]), np.cumsum(x, 0)]), np.zeros(n)
    for k in range(4, n - 4):
        per_bar[k] = np.linalg.norm((total[k + 4] - 2 * total[k] + total[k - 4]) / 4)
    score = np.zeros(4)
    for w, f in zip(BAR_WEIGHTS, (per_beat, per_bar, per_bar ** 3, low - np.convolve(low, np.ones(8) / 8, "same"))):
        v = np.array([f[beats[:n] == q].mean() for q in (1, 2, 3, 4)])
        score += w * (v - v.mean()) / (v.std() + 1e-9)
    return int(score.argmax()) + 1


def audio_start(pcm):
    """First moment, in ms, that is not silence."""
    n = RATE // 100
    rms = np.sqrt((pcm[:len(pcm) // n * n].reshape(-1, n) ** 2).mean(1))
    return float(np.argmax(rms > 0.02 * np.percentile(rms, 95)) * n / RATE * 1000)


def first_bar(ms, beats, start):
    """Time of the first beat 1 at or after the start of the audio."""
    c = ms[(beats == 1) & (ms >= start - 0.15 * np.median(np.diff(ms)))]
    return int(c[0]) if len(c) else None


def examine(path, dat):
    """Compare a rekordbox grid with the audio."""
    g = read_grid(dat)
    if len(g) < 32:
        return dict(grid=False)
    pcm = np.frombuffer(decode(path), dtype="<i2").astype(np.float32) / 32768
    ms, beats = g["ms"].astype(float), g["beat"].astype(int)
    return dict(grid=True, drift=drift(pcm, ms), first=bar_start(pcm, ms, beats), start=audio_start(pcm), ms=ms, beats=beats)
