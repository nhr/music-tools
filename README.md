# Music Tools
These are scripts that I use to keep my DJing music library organized and to keep track of what I played.

For details on how I organize my DJing library, you can check out my [blog post](https://harrisonripps.com/2025/03/30/dj-music-management-best-practices.html).

| Script | What it does | Works with |
|---|---|---|
| `music_add.py` | Adds new music and prepares it in rekordbox | rekordbox 7 |
| `music-add.rb` | Adds new music (older version) | any |
| `music-sync.rb` | Records what I played | Serato history exports |
| `music-report.rb` | Makes a play history page | `music-sync.rb` data |

## Adding music
Needs [uv](https://docs.astral.sh/uv/), `ffmpeg` and, to detect missing keys, `brew install libkeyfinder`.

1. `./music_add.py add` moves new downloads and copies chosen Apple Music tracks into the library. It never replaces an existing file. Use `--dry-run` to preview.
2. Import the library folders in rekordbox, let analysis finish, then quit rekordbox.
3. `./music_add.py finish` shows what it would set on the new tracks. Add `--apply` to save. The rekordbox database is backed up first, and the result is checked afterwards.

`finish` only touches tracks that `add` added:

- **Key:** in Camelot notation, from the file's tags, or detected with libKeyFinder if there is none.
- **INTRO:** a red hot cue A on the first bar line where the music has started. Skipped if the track already has hot cues.
- **Beat grid:** rekordbox's grid is compared with the audio but never changed. Tracks with a moving tempo, an unclear pulse or a doubtful beat 1 are listed to check by ear.
- **Samples** are left as rekordbox made them.

The same files always give the same result. Run the tests with `uv run test_music_add.py`.
