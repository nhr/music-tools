# Music Tools
This is a trio of Ruby scripts that I use to keep my DJing music library organized and to keep track of what I played.

For details on how I organize my DJing library, you can check out my [blog post](https://harrisonripps.com/2025/03/30/dj-music-management-best-practices.html).

## Genres for new purchases
New iTunes purchases only carry a genre code, and often a broad one such as "Dance" or "Electronic". For those, `music-add.rb` looks the song up on [Discogs](https://www.discogs.com/developers) and writes a more specific genre, but only if one clearly stands out. Otherwise it keeps Apple's genre and says why. A failed lookup never stops an import, and a genre that is already in the file is never changed.

This needs a free Discogs token, read with the [1Password command line tool](https://developer.1password.com/docs/cli/) from `op://Private/Discogs/api token`, or from the reference in `DISCOGS_TOKEN_REF`. The genre names are at the top of `genre_lookup.rb`.

## Checking beat grids
`music-grid.py` compares every rekordbox beat grid with the audio and lists the ones worth checking. It only reports: it never changes rekordbox, its analysis files or the music. It needs [uv](https://docs.astral.sh/uv/) and ffmpeg.

```
music-grid.py                               # whole library
music-grid.py --playlist "Friday"           # one playlist
music-grid.py --out ~/Desktop/grids         # also write a CSV, and playlists to import into rekordbox
```

| Result | Meaning |
|---|---|
| bar start | The hot cues agree that beat 1 is on another beat |
| jumps | The grid fits, then is off from one point on |
| tempo wanders | The beat moves around the grid, as with live drumming |
| tempo slightly off | The beat drifts away steadily; a better BPM is suggested |
| offset unclear | The tempo holds, but the grid may sit early or late |
| cannot tell | No clear pulse to compare with |

These are reasons to look, not proof. The first full run takes a while; results are kept in `~/.music-grid.jsonl`, and later runs only listen to tracks whose file or grid has changed. Files in a `Samples` folder are left out.
