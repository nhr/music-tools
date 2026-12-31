#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["mutagen>=1.47", "numpy>=2", "pyrekordbox==0.5.0", "Unidecode>=1.3"]
# ///
"""Add music to the DJ library and prepare it in rekordbox.

  music_add.py add      move downloads and copy chosen Apple Music tracks into DJDB
  (import the DJDB folders in rekordbox, let analysis finish, then quit rekordbox)
  music_add.py finish   show what would be set on the new tracks (key, INTRO cue) and which grids to check
  music_add.py finish --apply
"""
import argparse
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
HERE = Path(__file__).resolve().parent
DOWNLOADS = HOME / "Downloads"
TRACKS = HOME / "Music/DJDB/Tracks"
SAMPLES = HOME / "Music/DJDB/Samples"
APPLE = HOME / "Music/Music/Media.localized/Music"
HISTORY = HOME / ".music-history.sqlite"
PENDING = HOME / ".music-add-pending.json"
BACKUPS = HOME / "Music/DJ Library Backups"
REKORDBOX = HOME / "Library/Pioneer/rekordbox"
VALID = {".mp3", ".m4a", ".wav", ".aiff"}
RED = 41


# ---- names and tags

def clean(text):
    from unidecode import unidecode
    return unidecode(text.replace("/", "-")).replace("/", "-").strip()


def infer_name(path):
    """A title from a filename, without a leading track number."""
    m = re.match(r"^\d+\w+\s+(.+)$", path.stem)
    return clean(m[1] if m else path.stem)


def read_info(path, apple=False):
    from mutagen import File
    title = artist = genre = ""
    try:
        f = File(path)
        tags = (f.tags if f is not None else None) or {}
        def first(*names):
            for n in names:
                v = tags.get(n)
                if v is not None:
                    v = getattr(v, "text", v)
                    v = v[0] if isinstance(v, (list, tuple)) and v else v
                    if v:
                        return str(v).strip()
            return ""
        title = first("TIT2", "\xa9nam", "sonm")
        artist = first("TPE1", "\xa9ART", "soar")
        genre = first("TCON")  # MP4 genres are left out, as in music-add.rb
    except Exception as e:
        print(f"  could not read tags, using the filename: {path.name} ({e})")
    title = title or infer_name(path)
    if not artist and apple:
        artist = path.parts[-3]
        artist = "Various Artists" if artist.lower() in ("compilation", "compilations") else artist
    sample = any(w in genre.lower() for w in ("tool", "sample", "other")) or artist == "Digital DJ Tips" or path.suffix.lower() == ".wav"
    name = f"{clean(artist)} - {clean(title)}{path.suffix.lower()}" if artist and title else path.name
    return dict(path=path, title=title, artist=artist, sample=sample, name=name, ok=sample or bool(artist and title))


def same_name(text):
    """Names that the Mac's file system treats as the same file."""
    return unicodedata.normalize("NFC", text).casefold()


def place(src, dst, move):
    """Put src at dst. Never replaces a file: raises FileExistsError instead."""
    if move:
        try:
            os.link(src, dst)
            os.unlink(src)
            return
        except FileExistsError:
            raise
        except OSError:
            pass  # another disk, or no hard links: copy instead
    with open(src, "rb") as i, open(dst, "xb") as o:
        try:
            shutil.copyfileobj(i, o, 1 << 20)
        except BaseException:
            os.unlink(dst)
            raise
    shutil.copystat(src, dst)
    if move:
        os.unlink(src)


def audio_files(root):
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in VALID and p.is_file() and not p.name.startswith("."))


def load_pending():
    return json.loads(PENDING.read_text()) if PENDING.exists() else []


def save_pending(rows):
    tmp = PENDING.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    tmp.replace(PENDING)


# ---- add

def cmd_add(a):
    taken = {d: {same_name(p.name) for p in audio_files(d)} for d in (TRACKS, SAMPLES)}
    print(f"Library: {len(taken[TRACKS])} tracks, {len(taken[SAMPLES])} samples")
    pending = load_pending()

    def add(info, move):
        folder = SAMPLES if info["sample"] else TRACKS
        dst = folder / info["name"]
        try:
            place(info["path"], dst, move)
        except FileExistsError:
            print(f"  ! already in {folder.name}, left alone: {info['name']}")
            return False
        taken[folder].add(same_name(dst.name))
        pending.append(dict(path=str(dst), sample=info["sample"]))
        save_pending(pending)
        print(f"  + {folder.name}/{dst.name}")
        return True

    ready, seen = [], set()
    print("Downloads:")
    for p in audio_files(DOWNLOADS):
        i = read_info(p)
        folder = SAMPLES if i["sample"] else TRACKS
        k = (folder, same_name(i["name"]))
        if not i["ok"]:
            print(f"  ! no artist or title, fix the tags: {p}")
        elif k[1] in taken[folder] or k in seen:
            print(f"  ! already in {folder.name}, left alone: {i['name']}")
        else:
            seen.add(k)
            ready.append(i)
            print(f"  {folder.name}/{i['name']}")
    if not ready:
        print("  nothing to add")
    elif not a.dry_run and input(f"Move these {len(ready)} files? [Y/n] ").strip().lower() in ("", "y", "yes"):
        for i in ready:
            add(i, move=True)

    con = sqlite3.connect(f"file:{HISTORY}?mode=rw", uri=True)
    known = {r[0] for r in con.execute("SELECT PATH FROM ATRACKS")}
    new = [p for p in audio_files(APPLE) if str(p) not in known]
    print(f"Apple Music: {len(new)} new")
    for p in new:
        i = read_info(p, apple=True)
        folder = SAMPLES if i["sample"] else TRACKS
        if not i["ok"] or same_name(i["name"]) in taken[folder]:
            print(f"  ! {'no artist or title' if not i['ok'] else 'already in ' + folder.name}, skipped: {i['name']}")
            continue
        if a.dry_run:
            print(f"  {folder.name}/{i['name']}")
            continue
        answer = input(f"  Add '{i['title']}' by '{i['artist']}'? [Y/n/q] ").strip().lower()
        if answer == "q":
            break
        if answer in ("", "y", "yes") and not add(i, move=False):
            continue
        with con:  # "no" is remembered too, so it is not asked again
            con.execute("INSERT OR IGNORE INTO ATRACKS (PATH) VALUES (?)", (str(p),))
    con.close()
    if pending and not a.dry_run:
        print(f"\n{len(pending)} waiting. Import DJDB in rekordbox, let analysis finish, quit rekordbox, then run: music_add.py finish")


# ---- finish

def key_tool():
    """Build the key detector once; None if libKeyFinder is not installed."""
    out, src = HOME / ".cache/music-tools/keydetect", HERE / "keydetect.cpp"
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        prefix = subprocess.run(["brew", "--prefix"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["clang++", "-std=c++17", "-O2", str(src), f"-I{prefix}/include", f"-L{prefix}/lib", "-lkeyfinder", "-o", str(out)],
                       check=True, capture_output=True)
        return out
    except (OSError, subprocess.CalledProcessError):
        print("No key detector (brew install libkeyfinder). Only keys already in the files will be used.")
        return None


def tagged_key(path):
    from analysis import camelot
    from mutagen import File
    try:
        tags = File(path).tags or {}
    except Exception:
        return None
    for k in tags.keys():
        if str(k).lower() in ("tkey", "txxx:initialkey", "txxx:initial_key", "txxx:key") or str(k).lower().endswith((":initialkey", ":initial_key")):
            v = getattr(tags[k], "text", tags[k])
            v = v[0] if isinstance(v, (list, tuple)) and v else v
            key = camelot(bytes(v).decode("utf-8", "ignore") if isinstance(v, bytes) else v)
            if key:
                return key
    return None


def plan(job):
    """Work out one track. Reads only."""
    import analysis as A
    path, dat, tool = job
    p = dict(notes=[], key=None, intro=None)
    try:
        p["key"] = tagged_key(path)
        p["key_from"] = "file"
        if not p["key"] and tool:
            p["key"], p["key_from"] = A.detect_key(path, tool), "detected"
            if p["key"]:
                p["notes"].append("key was detected, not in the file")
        e = A.examine(path, dat)
        if not e["grid"]:
            p["notes"].append("no usable beat grid, so no INTRO")
            return p
        if e["drift"] is None:
            p["notes"].append("no clear pulse: check the grid")
        elif e["drift"] > 25:
            p["notes"].append(f"tempo moves {e['drift']} ms against the grid: needs a custom grid")
        if e["first"] != 1:
            p["notes"].append(f"check beat 1: it may be beat {e['first']}")
        p["intro"] = A.first_bar(e["ms"], e["beats"], e["start"])
        if p["intro"] is None:
            p["notes"].append("no first bar found, so no INTRO")
        elif p["intro"] - e["start"] > 1.5 * (e["ms"][1] - e["ms"][0]):
            p["notes"].append(f"music starts {(p['intro'] - e['start']) / 1000:.1f}s before INTRO: check the cue")
    except Exception as x:
        p["error"] = f"{type(x).__name__}: {x}"
    return p


def running():
    return subprocess.run(["pgrep", "-x", "rekordbox"], capture_output=True).returncode == 0


def backup(db):
    folder = BACKUPS / datetime.now().strftime("%Y-%m-%d %H%M%S before music-add")
    folder.mkdir(parents=True)
    for s in ("", "-wal"):
        f = Path(str(db) + s)
        if f.exists():
            shutil.copy2(f, folder / f.name)
            if (folder / f.name).read_bytes() != f.read_bytes():
                sys.exit("backup does not match; nothing was changed")
    return folder


def stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " +00:00"


def key_id(con, text, name, now):
    r = con.execute(text("select ID from djmdKey where ScaleName=:n and rb_local_deleted=0"), {"n": name}).fetchone()
    if r:
        return r[0]
    while True:
        i = str(random.SystemRandom().randrange(1 << 28, 1 << 32))
        if not con.execute(text("select 1 from djmdKey where ID=:i"), {"i": i}).fetchone():
            break
    con.execute(text("""insert into djmdKey (ID,ScaleName,UUID,rb_data_status,rb_local_data_status,rb_local_deleted,rb_local_synced,created_at,updated_at)
        values (:i,:n,:u,0,0,0,0,:t,:t)"""), dict(i=i, n=name, u=str(uuid.uuid4()), t=now))
    return i


def cmd_finish(a):
    from concurrent.futures import ProcessPoolExecutor
    from pyrekordbox.masterdb import MasterDatabase
    from sqlalchemy import text
    import analysis as A
    if running():
        sys.exit("rekordbox is running; quit it first")
    db, share = Path(a.db), Path(a.share)
    pending = load_pending()
    if not pending:
        return print("Nothing is waiting.")
    engine = MasterDatabase(path=db).engine
    with engine.connect() as con:
        lib = {same_name(r["FolderPath"] or ""): dict(r) for r in con.execute(text(
            """select t.ID,t.UUID,t.Title,t.FolderPath,t.AnalysisDataPath,k.ScaleName from djmdContent t
            left join djmdKey k on k.ID=t.KeyID where t.rb_local_deleted=0""")).mappings()}
        cues = dict(con.execute(text("select ContentID,count(*) from djmdCue where Kind>0 and rb_local_deleted=0 group by 1")).fetchall())
    todo, wait = [], []
    for row in pending:
        t = lib.get(same_name(row["path"]))
        dat = share / t["AnalysisDataPath"].lstrip("/") if t and t["AnalysisDataPath"] else None
        if row["sample"]:
            if not t:
                wait.append(row)
            continue
        if not t or not dat or not dat.exists() or A.grid_span(dat.read_bytes()) is None:
            print(f"  waiting ({'not analysed' if t else 'not imported'}): {Path(row['path']).name}")
            wait.append(row)
        else:
            todo.append((row, t, dat))
    samples = sum(r["sample"] for r in pending) - sum(r["sample"] for r in wait)
    if samples:
        print(f"  {samples} samples imported: left exactly as rekordbox made them")
    tool = key_tool() if todo else None
    with ProcessPoolExecutor(max(1, min(6, (os.cpu_count() or 2) - 2))) as ex:
        plans = list(ex.map(plan, [(t["FolderPath"], d, tool) for _, t, d in todo]))
    good, check = [], 0
    for (row, t, dat), p in zip(todo, plans):
        if "error" in p:
            print(f"  ! {t['Title']}: {p['error']}")
            wait.append(row)
            continue
        if cues.get(t["ID"]):
            p["intro"] = None
            p["notes"].append("already has hot cues, so no INTRO was added")
        good.append((row, t, dat, p))
        check += bool(p["notes"])
        intro = "-" if p["intro"] is None else f"{p['intro'] / 1000:.2f}s"
        print(f"  {t['Title']}: key {p['key'] or t['ScaleName'] or '-'}, INTRO {intro}" + "".join(f"\n      check: {n}" for n in p["notes"]))
    print(f"{len(good)} ready, {check} to check, {len(wait)} waiting")
    if not a.apply:
        return print("Preview only. Run again with --apply to save.")
    if good:
        if running():
            sys.exit("rekordbox was opened; quit it and run this again")
        folder, now = backup(db), stamp()
        with engine.begin() as con:
            for _, t, _, p in good:
                if p["key"] and p["key"] != t["ScaleName"]:
                    con.execute(text("update djmdContent set KeyID=:k,updated_at=:n where ID=:i"), dict(k=key_id(con, text, p["key"], now), n=now, i=t["ID"]))
                if p["intro"] is not None:
                    while True:
                        i = str(random.SystemRandom().randrange(1 << 28, 1 << 32))
                        if not con.execute(text("select 1 from djmdCue where ID=:i"), {"i": i}).fetchone():
                            break
                    con.execute(text("""insert into djmdCue (ID,ContentID,InMsec,InFrame,InMpegFrame,InMpegAbs,OutMsec,OutFrame,OutMpegFrame,OutMpegAbs,
                        Kind,Color,ColorTableIndex,Comment,ContentUUID,UUID,rb_data_status,rb_local_data_status,rb_local_deleted,rb_local_synced,created_at,updated_at)
                        values (:i,:c,:ms,:f,0,0,-1,0,0,0,1,-1,:red,'INTRO',:cu,:u,0,0,0,0,:n,:n)"""),
                        dict(i=i, c=t["ID"], ms=p["intro"], f=int(p["intro"] * 0.15), red=RED, cu=t["UUID"], u=str(uuid.uuid4()), n=now))
        with engine.connect() as con:
            bad = [t["Title"] for _, t, _, p in good if
                   (p["key"] and con.execute(text("select k.ScaleName from djmdContent t join djmdKey k on k.ID=t.KeyID where t.ID=:i"), {"i": t["ID"]}).scalar() != p["key"]) or
                   (p["intro"] is not None and con.execute(text("select InMsec,Comment,ColorTableIndex from djmdCue where ContentID=:i and Kind=1"), {"i": t["ID"]}).fetchall() != [(p["intro"], "INTRO", RED)])]
            ok = con.execute(text("pragma integrity_check")).scalar() == "ok"
        print(f"Backup: {folder}")
        if bad or not ok:
            sys.exit(f"CHECK FAILED ({'database' if not ok else ', '.join(bad)}). Restore the backup above before opening rekordbox.")
        print(f"Saved and checked: {len(good)} tracks")
    save_pending(wait)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("--dry-run", action="store_true", help="only show what would be added")
    s.set_defaults(run=cmd_add)
    s = sub.add_parser("finish")
    s.add_argument("--apply", action="store_true", help="save the changes (a backup is made first)")
    s.add_argument("--db", default=REKORDBOX / "master.db", help=argparse.SUPPRESS)
    s.add_argument("--share", default=REKORDBOX / "share", help=argparse.SUPPRESS)
    s.set_defaults(run=cmd_finish)
    a = ap.parse_args()
    a.run(a)


if __name__ == "__main__":
    main()
