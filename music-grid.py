#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["pyrekordbox==0.5.0", "numpy>=1.26,<3"]
# ///
"""Compare rekordbox beat grids with the audio and list the ones worth checking.

Only reports. It never changes rekordbox, its analysis files or the music.
"""
import argparse
import csv
import json
import logging
import os
import struct
import subprocess
import sys
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

SHARE = Path.home() / "Library/Pioneer/rekordbox/share"
CACHE = Path.home() / ".music-grid.jsonl"
VERSION = 1  # raise when measure() changes, so cached results are not reused
RATE, HOP, WINDOW, BINS = 11025, 44, 256, 96
CHUNK = 12000  # ms of audio compared at a time
GRID = [("beat", ">u2"), ("tempo", ">u2"), ("ms", ">u4")]

# Where the attack of a beat normally lands against a correct rekordbox grid, in ms. It depends on how
# rekordbox and ffmpeg each skip the padding at the start of a file.
NORMAL_OFFSET = {".mp3": (-2, -28, -53), ".m4a": (-49,)}

GOOD, WANDERS, JUMPS, TEMPO = "good", "tempo wanders", "jumps", "tempo slightly off"
OFFSET, UNSURE, NO_GRID, SHORT, FAILED = "offset unclear", "cannot tell", "no grid", "too short", "unreadable"
ORDER = [JUMPS, WANDERS, TEMPO, OFFSET, UNSURE, NO_GRID, SHORT, FAILED, GOOD]


def parse_grid(data):
    """The beat entries of a rekordbox .DAT file, or None."""
    if len(data) < 8:
        return None
    pos = struct.unpack(">I", data[4:8])[0]
    while pos + 12 <= len(data):
        head, size = struct.unpack(">II", data[pos + 4:pos + 12])
        if data[pos:pos + 4] == b"PQTZ":
            entries = data[pos + head:pos + size]
            grid = np.frombuffer(entries[:len(entries) // 8 * 8], dtype=GRID)
            return grid if len(grid) > 16 else None
        if size <= 0:
            return None
        pos += size
    return None


def read_grid(analysis_path):
    try:
        return parse_grid((SHARE / (analysis_path or "").lstrip("/")).read_bytes())
    except OSError:
        return None


def decode(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                        "-f", "s16le", "-"], capture_output=True, timeout=120)
    return np.frombuffer(r.stdout[:len(r.stdout) // 2 * 2], dtype="<i2").astype(np.float32) / 32768


def onsets(pcm):
    """(times in ms, how much new sound starts at each)."""
    frames = np.lib.stride_tricks.sliding_window_view(pcm, WINDOW)[::HOP]
    spec = np.log1p(50 * np.abs(np.fft.rfft(frames * np.hanning(WINDOW).astype(np.float32), axis=1)))
    strength = np.r_[0, np.maximum(np.diff(spec, axis=0), 0).sum(1)]
    return (np.arange(len(strength)) * HOP + WINDOW / 2) / RATE * 1000, strength


def shift_between(a, b):
    """How many bins b is later than a, going round the beat, and how alike they are."""
    a, b = a - a.mean(), b - b.mean()
    c = np.fft.irfft(np.conj(np.fft.rfft(a)) * np.fft.rfft(b), BINS)
    k = int(c.argmax())
    before, top, after = c[k - 1], c[k], c[(k + 1) % BINS]
    bend = before - 2 * top + after
    q = k + (0.5 * (before - after) / bend if bend else 0)
    return (q - BINS if q > BINS / 2 else q), float(top / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def measure(pcm, ms):
    """Where the attacks fall inside the grid's beats, followed through the track."""
    if len(pcm) < RATE * 20:
        return dict(status=SHORT)
    times, strength = onsets(pcm)
    i = np.clip(np.searchsorted(ms, times, "right") - 1, 0, len(ms) - 2)
    phase = (times - ms[i]) / (ms[i + 1] - ms[i])
    inside, beat = (times >= ms[0]) & (times < ms[-1]), float(np.median(np.diff(ms)))
    smooth = np.abs(np.fft.fft(np.array([1, 2, 3, 2, 1]) / 9, BINS))
    starts = np.arange(ms[0], ms[-1] - 8000, CHUNK)
    if not len(starts):
        return dict(status=SHORT)
    shapes, loud = [], []
    for start in starts:
        m = inside & (times >= start) & (times < start + CHUNK)
        b = (phase[m] * BINS).astype(int) % BINS
        h = np.bincount(b, strength[m], minlength=BINS) / np.maximum(np.bincount(b, minlength=BINS), 1)
        shapes.append(np.real(np.fft.ifft(np.fft.fft(h) * smooth)))
        loud.append(float(strength[m].mean()) if m.any() else 0)
    shapes, loud = np.array(shapes), np.array(loud)
    contrast = (shapes.max(1) - np.median(shapes, 1)) / (shapes.mean(1) + 1e-9)
    clear = (contrast > 0.25) & (loud > 0.3 * np.median(loud))
    reference, moved, track = None, 0.0, []
    for shape, start, ok in zip(shapes, starts, clear):
        if not ok:
            continue
        if reference is not None:
            q, alike = shift_between(reference, shape)
            if alike < 0.35:
                continue
            moved += q
        reference = shape
        track.append((round(float(start) / 1000), round(moved / BINS * beat)))
    typical = np.median(shapes[clear], 0) if clear.any() else shapes.mean(0)
    peak = float(((typical.argmax() + .5) / BINS + .5) % 1 - .5) * beat
    return dict(status="ok", beat_ms=beat, track=track, windows=len(starts), peak_ms=round(peak, 1))


def fold(x, period):
    return (x + period / 2) % period - period / 2


def judge(m, suffix, bpm):
    """Turn a measurement into a verdict. Half-beat steps are ignored: they are off-beat hats, not drift."""
    out = dict(verdict=m["status"], drift_ms=None, offset_ms=None, better_bpm=None, at=None)
    if m["status"] != "ok":
        return out
    track, half = m["track"], m["beat_ms"] / 2
    if len(track) < 5 or len(track) < m["windows"] / 2:
        return dict(out, verdict=UNSURE)
    x = np.array([t for t, _ in track], float)
    steps = np.array([s - half * round(s / half) if abs(fold(s, half)) < .08 * m["beat_ms"] else s
                      for s in np.diff([y for _, y in track])])
    y = np.r_[0, np.cumsum(steps)]
    y = np.array([np.median(y[max(0, k - 1):k + 2]) for k in range(len(y))])
    slope, start = np.polyfit(x, y, 1)
    left = y - (slope * x + start)
    spread, wobble = (float(np.percentile(v, 95) - np.percentile(v, 5)) for v in (y, left))
    out["drift_ms"] = round(spread)
    if spread <= 25:
        off = min((abs(fold(m["peak_ms"] - n, half)) for n in NORMAL_OFFSET.get(suffix, (-2,))))
        return dict(out, verdict=GOOD if off <= 18 else OFFSET, offset_ms=round(off))
    if wobble <= 15:
        return dict(out, verdict=TEMPO, better_bpm=round(bpm / (1 + float(slope) / 1000), 3))
    big = int(np.abs(steps).argmax())
    if abs(steps[big]) > .15 * m["beat_ms"] and np.abs(steps).sum() < 2.5 * abs(steps[big]):
        return dict(out, verdict=JUMPS, at=int(x[big + 1]))
    return dict(out, verdict=WANDERS)


def cue_bar(grid, cues):
    """The grid beat that hot cues sit on, when they agree it is not beat 1: (beat, cues on it), or None."""
    if grid is None or len(cues) < 3:
        return None
    ms = grid["ms"].astype(float)
    near = [int(np.abs(ms - c).argmin()) for c in cues]
    beat, n = Counter(int(grid["beat"][k]) for k in near).most_common(1)[0]
    if beat != 1 and n / len(cues) >= .8 and np.median([abs(c - ms[k]) for c, k in zip(cues, near)]) <= 25:
        return beat, n
    return None


def fingerprint(path, grid):
    """Changes when the audio file or the grid does."""
    s = os.stat(path)
    return f"{VERSION}:{s.st_size}:{int(s.st_mtime)}:{zlib.crc32(grid.tobytes())}"


def scan(job):
    path, analysis_path, key = job
    try:
        grid = read_grid(analysis_path)
        pcm = decode(path)
        m = measure(pcm, grid["ms"].astype(float)) if len(pcm) else dict(status=FAILED)
    except Exception as e:
        print(f"{path}: {e!r}", file=sys.stderr)
        m = dict(status=FAILED)
    return dict(path=path, key=key, **m)


def library(playlist, match):
    logging.disable(logging.WARNING)
    from pyrekordbox.masterdb import MasterDatabase
    from sqlalchemy import text
    with MasterDatabase().engine.connect() as c:
        cues = defaultdict(list)
        for t, at in c.execute(text("select ContentID, InMsec from djmdCue where Kind > 0 and rb_local_deleted = 0")):
            cues[t].append(at)
        rows = c.execute(text(
            "select t.ID, t.Title, a.Name, t.FolderPath, t.AnalysisDataPath, t.BPM from djmdContent t "
            "left join djmdArtist a on a.ID = t.ArtistID where t.rb_local_deleted = 0 order by a.Name, t.Title")).fetchall()
        if playlist:
            ids = [r[0] for r in c.execute(text(
                "select ID from djmdPlaylist where Name = :n and rb_local_deleted = 0"), dict(n=playlist))]
            if len(ids) != 1:
                sys.exit(f"{len(ids)} rekordbox playlists are called {playlist!r}; it has to be exactly one.")
            wanted = {r[0] for r in c.execute(text(
                "select ContentID from djmdSongPlaylist where PlaylistID = :p and rb_local_deleted = 0"), dict(p=ids[0]))}
            rows = [r for r in rows if r[0] in wanted]
    tracks = [dict(id=i, title=t or "", artist=a or "", path=p or "", dat=d, bpm=(b or 0) / 100, cues=cues.get(i, []))
              for i, t, a, p, d, b in rows if "/Samples/" not in (p or "")]
    if match:
        tracks = [t for t in tracks if match.lower() in f"{t['artist']} - {t['title']}".lower()]
    return tracks


def load_cache():
    found = {}
    if CACHE.exists():
        with CACHE.open() as f:
            for line in f:
                try:
                    r = json.loads(line)
                    found[r["path"]] = r
                except (ValueError, KeyError):
                    pass  # a line cut short when a run was stopped
    return found


def measure_all(tracks):
    """Measure what the cache does not have. Safe to stop: finished tracks are kept."""
    cache, jobs = load_cache(), []
    for t in tracks:
        grid = read_grid(t["dat"])
        t["bar"] = cue_bar(grid, t["cues"])
        t["variable"] = grid is not None and len(set(grid["tempo"].tolist())) > 1
        if not os.path.exists(t["path"]):
            t["measured"] = dict(status=FAILED)
        elif grid is None:
            t["measured"] = dict(status=NO_GRID)
        else:
            t["key"] = fingerprint(t["path"], grid)
            if cache.get(t["path"], {}).get("key") != t["key"]:
                jobs.append((t["path"], t["dat"], t["key"]))
    if jobs:
        print(f"Listening to {len(jobs)} tracks ({len(tracks) - len(jobs)} need no new check).", flush=True)
        with CACHE.open("a") as f, ProcessPoolExecutor(max(1, (os.cpu_count() or 4) - 3)) as pool:
            for n, done in enumerate(as_completed([pool.submit(scan, j) for j in jobs]), 1):
                r = done.result()
                cache[r["path"]] = r
                if r["status"] != FAILED:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    f.flush()
                if n % 250 == 0:
                    print(f"  {n} of {len(jobs)}", flush=True)
    for t in tracks:
        if "measured" not in t:
            t["measured"] = cache[t["path"]]
        t.update(judge(t["measured"], Path(t["path"]).suffix.lower(), t["bpm"]))


def name(t):
    return f"{t['artist']} - {t['title']}" if t["artist"] else t["title"]


def write_reports(tracks, folder):
    """A CSV of everything, and one .m3u8 per problem to import into rekordbox as a playlist."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "grids.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["artist", "title", "bpm", "verdict", "drift_ms", "offset_ms", "better_bpm", "jump_at_seconds",
                    "cues_say_beat_1_is_grid_beat", "hot_cues", "grid_type", "path"])
        for t in tracks:
            w.writerow([t["artist"], t["title"], t["bpm"], t["verdict"], t["drift_ms"], t["offset_ms"], t["better_bpm"],
                        t["at"], t["bar"][0] if t["bar"] else None, len(t["cues"]),
                        "variable" if t["variable"] else "fixed", t["path"]])
    lists = {"bar start": [t for t in tracks if t["bar"]]}
    for v in (JUMPS, WANDERS, TEMPO, OFFSET):
        lists[v] = [t for t in tracks if t["verdict"] == v]
    for label, group in lists.items():
        target = folder / f"GRID {label.upper()}.m3u8"
        if group:
            target.write_text("#EXTM3U\n" + "".join(f"#EXTINF:-1,{name(t)}\n{t['path']}\n" for t in group), encoding="utf-8")
        else:
            target.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description="List rekordbox beat grids that do not fit the audio. Changes nothing in rekordbox.")
    ap.add_argument("--playlist", help="only this rekordbox playlist")
    ap.add_argument("--match", help="only tracks with this text in 'artist - title'")
    ap.add_argument("--out", type=Path, help="folder for a CSV and rekordbox-ready .m3u8 playlists")
    ap.add_argument("--show", type=int, default=10, help="tracks to print for each problem (default 10)")
    a = ap.parse_args()
    tracks = library(a.playlist, a.match)
    if not tracks:
        sys.exit("No tracks found.")
    measure_all(tracks)
    tracks.sort(key=lambda t: (ORDER.index(t["verdict"]), -(t["drift_ms"] or 0), name(t).lower()))
    count, cued = Counter(t["verdict"] for t in tracks), Counter(t["verdict"] for t in tracks if t["cues"])
    print(f"\n{len(tracks)} tracks (Samples are left out)\n\n{'':22}{'tracks':>8}{'with hot cues':>16}")
    for v in ORDER:
        if count[v]:
            print(f"{v:22}{count[v]:>8}{cued[v]:>16}")
    bars = [t for t in tracks if t["bar"]]
    print(f"\n{'bar start':22}{len(bars):>8}   hot cues agree that beat 1 is somewhere else (counted above too)")
    for label, group in [("bar start", bars)] + [(v, [t for t in tracks if t["verdict"] == v]) for v in (JUMPS, WANDERS, TEMPO, OFFSET)]:
        if not group or a.show < 1:
            continue
        print(f"\n{label.upper()}")
        group = sorted(group, key=lambda t: not t["cues"])
        for t in group[:a.show]:
            detail = {"bar start": lambda: f"{t['bar'][1]} of {len(t['cues'])} cues are on beat {t['bar'][0]}",
                      JUMPS: lambda: f"near {t['at'] // 60}:{t['at'] % 60:02}", WANDERS: lambda: f"by {t['drift_ms']} ms",
                      TEMPO: lambda: f"{t['bpm']} may be {t['better_bpm']}", OFFSET: lambda: f"by about {t['offset_ms']} ms"}[label]()
            print(f"  {name(t)[:70]}  ({detail})")
        if len(group) > a.show:
            print(f"  ... and {len(group) - a.show} more")
    if a.out:
        write_reports(tracks, a.out.expanduser())
        print(f"\nReports written to {a.out.expanduser()}")


if __name__ == "__main__":
    main()
