# music-tagger

Clean up a music library's tags so every app and device shows it the same way. You describe how you want things labeled (the User's rules), and music-tagger fills the gaps from [MusicBrainz](https://musicbrainz.org), applies your rules and files everything into a consistent folder structure.

It's built to be run by you or by an AI coding agent (Claude Code, Codex, Cursor and others). [AGENTS.md](AGENTS.md) tells an agent how to run it safely.

## What it fixes

- **Missing tags:** Album Artist, year, track and disc numbers, genre, cover art and MusicBrainz IDs get filled in from the best-matching MusicBrainz release.
- **Albums split across several artists:** "Rage Against The Machine" vs "Rage Against the Machine", or "Artist" vs "Artist feat. Guest". You choose one spelling, and optionally make Artist always equal Album Artist.
- **Genre sprawl:** 49 sub-genres roll up to the 10 or 15 you actually shuffle by, with one genre per album.
- **Folder chaos:** files move to `Album Artist/Album/07 Title.flac` (or your own template).
- **Old-device quirks:** ID3v2.3 for iTunes and older iPods, and baseline JPEG cover art at a size they can show.

## How it works

1. **`scan`** reads your tags and asks MusicBrainz for the best matches. It compares folder names, tags, track count, track lengths and (with AcoustID) the audio itself. It also collects genre tags from MusicBrainz and Last.fm. This step is read-only.
2. **`plan`** applies your rules and writes `plan.json` plus an HTML report of every proposed change, and lists anything it isn't sure about. This step is read-only too.
3. **`apply`** writes the reviewed changes. Every change goes into an undo log first.
4. **`undo`** puts tags and file paths back from that log.
5. **`run`** is the nightly mode. It only looks at albums that are new or changed since the last run, applies the confident ones and lists the rest for review.

Matching uses [beets](https://beets.io)' autotagger as a library. beets never touches your files here; music-tagger does all the writing, and only after you've seen the plan.

## Install

Requires Python 3.10+, plus `fpcalc` (Chromaprint) for audio fingerprints. Fingerprints are optional; pass `--no-fingerprint` to skip them.

```bash
# Debian/Ubuntu: sudo apt install libchromaprint-tools     Fedora: sudo dnf install chromaprint-tools
# macOS: brew install chromaprint
python3 -m venv ~/.venvs/music-tagger
~/.venvs/music-tagger/bin/pip install git+https://github.com/pddevins/music-tagger
```

## Quick start

```bash
cp config/rules.example.yaml my-rules.yaml      # edit to taste
music-tagger check-rules my-rules.yaml

music-tagger scan ~/Music --rules my-rules.yaml --out scan.jsonl
music-tagger plan scan.jsonl --library ~/Music --rules my-rules.yaml --out plan.json
# open report/report.html and read it

# back up your library, then:
music-tagger apply plan.json --rules my-rules.yaml --yes
# changed your mind?
music-tagger undo undo-YYYYMMDD-HHMMSS.jsonl --rules my-rules.yaml --yes
```

A first scan takes about 1 to 2 seconds per track: MusicBrainz allows 1 request per second, and fingerprinting reads every file.

## The User's rules

Everything is an option in a YAML (or JSON) file. Leave out what you don't care about and the defaults apply. [config/rules.example.yaml](config/rules.example.yaml) documents every option. The main ones:

| Option | Default | What it does |
|---|---|---|
| `fill_only` | `true` | Keep tags you've set; only fill empty ones |
| `artists.artist_equals_album_artist` | `false` | Force Artist = Album Artist so every app lists albums under one name |
| `artists.featured_artists` | `title` | Move "feat. X" into the title, keep it, or drop it |
| `artists.duo_credits` | `keep` | Keep "A & B" albums as one artist, or use the first name |
| `artists.spelling` / `spelling_overrides` | `musicbrainz` / `{}` | One spelling per artist, with your exceptions |
| `compilations.track_artist` | `performer` | On compilations, keep each track's performer or use the Album Artist |
| `genres.main_genres` / `genres.map` | 19 common genres | Your genre list, and how sub-genres roll up into it |
| `genres.tree` | `beets` | Roll anything `map` misses up beets' ~800-genre tree (from Wikipedia) to your list |
| `genres.priority` / `genres.fallback` | `[Holiday, Soundtrack]` / `[]` | Genres that always win, and genres used only when nothing else fits |
| `punctuation` | `keep` | `ascii` turns MusicBrainz's typographic hyphens and quotes into plain ones, so names don't split |
| `matching.partial_albums` | `true` | Judge a folder with a few songs from an album on the songs it has |
| `year` | `fill` | Fill empty years, or replace reissue years with the original |
| `matching.auto_apply` | `high` | What the nightly mode may change without asking |
| `files.path_template` | `{albumartist}/{album}/{disc_track} {title}` | Folder and file naming |
| `files.mode` / `destination` | `move` / in place | Reorganize in place, or build a tagged copy elsewhere |
| `album_overrides` | `{}` | Per-album exceptions: force a release, artist or genre, replace bad tags, keep an album as-is, or skip it |

[examples/one-artist-everywhere.yaml](examples/one-artist-everywhere.yaml) is a complete profile for people who listen across apps and devices that group music differently. Artist always equals Album Artist, compilations keep their performers, Rap and Hip Hop stay separate genres, and tags and art are iPod-friendly.

## Nightly use

```bash
music-tagger run ~/Music --incoming ~/Music-incoming --rules my-rules.yaml --apply
```

- New rips in `--incoming` get tagged and filed into the library. Whole-album images with a `.cue` sheet are split into tracks first.
- Albums you've edited since the last run get your rules re-applied.
- Anything low-confidence is left alone and listed in `review.json`.
- The last lines of output are `needs_review: N` and one `review:` line per album, ready to pipe into a notification (ntfy, email, Slack).

Put the incoming folder outside the library, or name it `_Incoming` inside it, so it isn't scanned twice. For example, with cron:

```cron
30 2 * * *  music-tagger run /srv/music --incoming /srv/music/_Incoming --rules /etc/music-tagger.yaml --apply
```

## Whole-album images (.cue)

Some rips are one long file for the whole album plus a `.cue` sheet listing where each track starts (`[img+cue]` releases, many vinyl capture tools). Players, iPods and music servers mostly ignore cue sheets, so the album plays as one song.

`run` splits these before tagging, and you can do it by hand:

```bash
music-tagger split-cue ~/Music-incoming --dry-run     # list what would be split
music-tagger split-cue ~/Music-incoming               # split, then archive each image
```

- Every cut is sample-exact, and the tracks keep the image's sample rate and bit depth (FLAC out, from FLAC, WAV, AIFF, APE or WavPack in).
- Titles, performers, track numbers, date, genre, ISRCs and ReplayGain come from the cue sheet.
- Before the image is moved, the tracks' decoded audio is compared with the image's, sample for sample. If anything differs, the tracks are deleted and the image stays put.
- The image and cue sheet are archived to `STATE_DIR/cue-originals/YYYY-MM-DD/` (or `cue.archive_dir`), or deleted with `cue.originals: delete`. Set `cue.archive_days: 30` to have `run` delete archived images after 30 days.

## A converted copy for older devices

Keep lossless masters and still feed an iPod, a car stereo, or iTunes:

```bash
music-tagger mirror ~/Music ~/Music-mp3 --rules my-rules.yaml --state ~/.local/state/music-tagger
```

- FLAC (and other lossless files) become MP3 V0 by default, with ID3v2.3 tags and 600px cover art.
- MP3s and other formats in `mirror.copy_formats` are copied as they are.
- Retagged or replaced masters get converted again; deleted ones disappear from the copy.
- Playlists come along with their paths pointed at the converted files.
- Each run that adds or changes songs writes an import list (`_Import lists/<date> (N songs).m3u8`), so a player that keeps its own copy, like iTunes, can import just those songs.

Run it after `run` in the same nightly job. It only removes files it created, and it needs `ffmpeg`.

## Safety

- `scan` and `plan` never write to music files.
- `apply` and `undo` refuse to run without `--yes`.
- Every applied change is logged with the old values first, so `undo` can reverse it.
- With `fill_only: true`, it never overwrites a tag you've set unless one of your rules requires it.
- `apply` never overwrites an existing file; collisions are reported as errors.
- Still, back up before your first `apply`. A filesystem snapshot is ideal.

## Data sources

- [MusicBrainz](https://musicbrainz.org): release and track data, canonical artist names, community genre votes.
- [AcoustID](https://acoustid.org): audio fingerprints.
- [Last.fm](https://www.last.fm): genre tags.
- [Cover Art Archive](https://coverartarchive.org): cover images.

All of them are free to use at this scale. Please respect their rate limits.

## License

MIT
