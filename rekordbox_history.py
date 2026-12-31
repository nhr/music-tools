#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["pyrekordbox==0.5.0"]
# ///
"""Print rekordbox's play history as JSON, for music-sync.rb. Only reads the rekordbox database."""
import json
import logging
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta

logging.disable(logging.WARNING)
from pyrekordbox.masterdb import MasterDatabase
from sqlalchemy import text


def when(value):
    return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")


MAX_CRATE = 200  # longer playlists are sorting bins, not sets


def in_order(places):
    """Indices of the longest run of increasing places, allowing gaps."""
    tails, ends, back = [], [], [-1] * len(places)
    for i, p in enumerate(places):
        k = bisect_left(tails, p)
        if k == len(tails):
            tails.append(p)
            ends.append(i)
        else:
            tails[k], ends[k] = p, i
        back[i] = ends[k - 1] if k else -1
    out, i = [], ends[-1] if ends else -1
    while i >= 0:
        out.append(i)
        i = back[i]
    return out[::-1]


def crates_followed(tracks, crates):
    """Playlists that the session played through in order: [{name, played, size}], best first."""
    left, found = set(range(len(tracks))), []
    while True:
        best = None
        for name, places in crates:
            both = [i for i in sorted(left) if tracks[i] in places]
            if len(both) < 5:
                continue
            run = [both[k] for k in in_order([places[tracks[i]] for i in both])]
            if len(run) < max(5, 0.7 * len(both)):
                continue
            density = len(run) / (places[tracks[run[-1]]] - places[tracks[run[0]]] + 1)
            if density >= 0.4 and (best is None or len(run) * density > best[0]):
                best = (len(run) * density, name, len(places), run)
        if best is None:
            return found
        found.append(dict(name=best[1], played=len(best[3]), size=best[2]))
        left -= set(best[3])


def read_crates(con):
    lists = defaultdict(list)
    for pid, name, content in con.execute(text("""select p.ID, p.Name, s.ContentID from djmdPlaylist p
            join djmdSongPlaylist s on s.PlaylistID = p.ID and s.rb_local_deleted = 0
            where p.Attribute = 0 and p.rb_local_deleted = 0 order by p.ID, s.TrackNo""")):
        lists[pid, name].append(content)
    out = []
    for (_, name), tracks in lists.items():
        if len(tracks) <= MAX_CRATE:
            out.append((name, {c: i for i, c in reversed(list(enumerate(tracks)))}))
    return out


def main():
    db = MasterDatabase(path=sys.argv[1]) if len(sys.argv) > 1 else MasterDatabase()
    sessions = {}
    with db.engine.connect() as con:
        crates = read_crates(con)
        rows = con.execute(text("""
            select h.ID, h.Name, h.DateCreated, s.created_at, s.ContentID, t.Title, a.Name, t.FolderPath, t.Length
            from djmdHistory h
            join djmdSongHistory s on s.HistoryID = h.ID and s.rb_local_deleted = 0
            left join djmdContent t on t.ID = s.ContentID
            left join djmdArtist a on a.ID = t.ArtistID
            where h.Attribute = 0 and h.rb_local_deleted = 0
            order by h.DateCreated, h.ID, s.TrackNo"""))
        for sid, name, created, played, content, title, artist, path, length in rows:
            s = sessions.setdefault(sid, dict(id=f"rekordbox:{sid}", name=name, date=created[:10], start=when(created), played=[], tracks=[]))
            s["played"].append(when(played))
            s["tracks"].append(dict(content=content, title=title or "", artist=artist or "", path=path or "", duration=length or 0))
    seen = {}
    for s in sessions.values():
        span = (max(s["played"]) - min(s["played"])).total_seconds() / 60
        # DateCreated is local time; the play times are UTC, so only the gap between them is used.
        end = s["start"] + timedelta(minutes=span, seconds=s["tracks"][-1]["duration"])
        days = (end - s["start"]).days  # rekordbox left open
        s["weekday"], s["start"], s["end"] = s["start"].strftime("%a"), s["start"].strftime("%H:%M"), end.strftime("%H:%M") + (f" (+{days} days)" if days else "")
        del s["played"]
        # When all tracks were logged at once, the session was loaded later (from a USB stick, for example),
        # so rekordbox only knows when it was loaded, not when it was played.
        s["imported"] = span < 1 and len(s["tracks"]) > 3
        key = tuple(t.pop("content") for t in s["tracks"])
        s["follows"] = crates_followed(key, crates)
        s["same_as"] = seen.get(key) if len(key) > 3 else None
        seen.setdefault(key, s["name"])
    json.dump(list(sessions.values()), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
