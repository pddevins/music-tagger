# music-tagger

Clean up a music library's tags so every app and device shows it the same way. You describe how you want things labeled (the User's rules), and music-tagger fills the gaps from [MusicBrainz](https://musicbrainz.org), applies your rules and files everything into a consistent folder structure.

It's built to be run by you or by an AI coding agent (Claude Code, Codex, Cursor and others). [AGENTS.md](AGENTS.md) tells an agent how to run it safely.

## What it fixes

- **Missing tags:** Album Artist, year, track and disc numbers, genre, cover art and MusicBrainz IDs get filled in from the best-matching MusicBrainz release.
- **Albums split across several artists:** "Rage Against The Machine" vs "Rage Against the Machine", or "Artist" vs "Artist feat. Guest". You choose one spelling, and optionally make Artist always equal Album Artist.
- **Genre sprawl:** 49 sub-genres roll up to the 10 or 15 you actually shuffle by, with one genre per album.
- **Folder chaos:** files move to `Album Artist/Album/07 Title.flac` (or your own template), so folder names always match the tags. Cover images, booklets, logs, cue sheets and artwork subfolders (`Scans/`, `Covers/`) move with the album.
- **Missing cover art:** found in the album folder, the Cover Art Archive or the iTunes Search API, and embedded in every track.
- **Whole-album rips:** one long file plus a `.cue` sheet gets split into proper tracks, sample-exact.
- **Old-device quirks:** ID3v2.3 for iTunes and older iPods, baseline JPEG cover art at a size they can show, and an optional MP3 copy of a lossless library.

## How it works

1. **`scan`** reads your tags and asks MusicBrainz for the best matches. It compares folder names, tags, track count, track lengths and (with AcoustID) the audio itself. It also collects genre tags from MusicBrainz and Last.fm. This step is read-only.
2. **`plan`** applies your rules and writes `plan.json` plus an HTML report of every proposed change, and lists anything it isn't sure about. This step is read-only too.
3. **`apply`** writes the reviewed changes. Every change goes into an undo log first.
4. **`undo`** puts tags and file paths back from that log.
5. **`run`** is the nightly mode. It splits any whole-album images, then only looks at albums that are new or changed since the last run, applies the confident ones and lists the rest for review.
6. **`mirror`** keeps a converted copy (MP3 V0 by default) of a lossless library in sync.
7. **`split-cue`** splits whole-album images by hand, and **`check-rules`** validates a rules file and prints every setting in effect.
8. **`serve`** runs a review page where you pick the release for albums that need review, and **`notify`** sends review items to [ntfy](https://ntfy.sh) with buttons for the simple picks. **`choose`** files one album as the release you pick; the page and buttons run it for you.

**Picking a release.** An album usually has many releases on MusicBrainz (CD, vinyl, digital, reissues) that score about the same. Among those, music-tagger takes the one with as many tracks as you have files, then the one whose disc count fits your files, then the oldest. A rip with no disc numbers is filed as the single-disc digital release, not as sides of a 3-LP vinyl. If the pick is wrong, choose another one on the [review page](#review-page-and-notification-buttons), or pin it in your rules with `album_overrides: {"Folder": {musicbrainz_release: "<id>"}}`.

Matching uses [beets](https://beets.io)' autotagger as a library. beets never touches your files here; music-tagger does all the writing, and only after you've seen the plan.

## Install

Requires Python 3.10+. Optional tools:

- `fpcalc` (Chromaprint) for audio fingerprints. Pass `--no-fingerprint` to skip them.
- `ffmpeg` for splitting whole-album images and for `mirror` (MP3 needs ffmpeg built with libmp3lame, which most packages are).

```bash
# Debian/Ubuntu: sudo apt install libchromaprint-tools ffmpeg     Fedora: sudo dnf install chromaprint-tools ffmpeg
# macOS: brew install chromaprint ffmpeg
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
| `year` | `fill` | Fill empty years, or (`original`) use the album's original release year instead of a reissue's |
| `matching.max_distance` / `high_confidence` | `0.25` / `0.12` | How close a MusicBrainz match has to be to count at all, and to count as high confidence |
| `matching.auto_apply` | `high` | What the nightly mode may change without asking |
| `files.path_template` | `{albumartist}/{album}/{disc_track} {title}` | Folder and file naming |
| `files.mode` / `destination` | `move` / in place | Reorganize in place, or build a tagged copy elsewhere |
| `files.art_sources` / `art_max_size` | folder, Cover Art Archive, iTunes / `600` | Where cover art comes from, in order, and its longest side in pixels |
| `cue.split` | `true` | Split whole-album images (one file plus a cue sheet) into tracks |
| `cue.prefer_musicbrainz` / `length_tolerance` | `true` / `5` | Name split tracks from MusicBrainz, and count a match as high confidence when every track length is within this many seconds |
| `cue.originals` / `archive_dir` / `archive_days` | `archive` / state folder / `null` | Archive or delete images after a verified split, where to, and how many days to keep them (`null` = forever) |
| `mirror.format` / `quality` | `mp3` / `V0` | The converted copy's format and quality |
| `album_overrides` | `{}` | Per-album exceptions: force a release, album artist, album name, year or genre, supply a cover image, replace bad tags, keep an album as-is, or skip it |

[examples/one-artist-everywhere.yaml](examples/one-artist-everywhere.yaml) is a complete profile for people who listen across apps and devices that group music differently. Artist always equals Album Artist, compilations keep their performers, Rap and Hip Hop stay separate genres, and tags and art are iPod-friendly.

## Nightly use

```bash
music-tagger run ~/Music --incoming ~/Music-incoming --rules my-rules.yaml --apply
```

- New rips in `--incoming` get tagged and filed into the library. Whole-album images with a `.cue` sheet are split into tracks first (see below).
- Albums you've edited since the last run get your rules re-applied.
- Anything it isn't sure about is left alone and listed in `review.json`, with the reason. A medium-confidence album says which release it matched, what held it back, and whether other releases tied. For example: `medium confidence: matched Nine Inch Nails - The Fragile (2016, XW, Digital Media, definitive edition); score 0.123, needs 0.12 or lower to file automatically (mostly track titles and lengths); 3 releases of this album scored about the same; picked this one because its disc count fits the files`.
- New rips that aren't filed come up for review again every night until they are, or until you pick a release or leave them on the review page. A library album in review is listed once, and again if you change it. The review page keeps every album that's still waiting, whichever night it was listed.
- An album you've already picked a release for on the review page is filed as that release, with no review.
- If MusicBrainz is down or busy, the album is listed as `MusicBrainz lookup failed` (never as "no match"), nothing is changed, and the next run tries it again.
- A new rip whose file name is already taken in the library isn't filed. It's listed for review, so you can keep one copy and delete the other.
- An album with a file that can't be read as audio (a truncated download, or a copy that came out zero-filled) is skipped and listed for review. Nothing in that folder is changed, and the rest of the run carries on. Copy the damaged file again and the next run picks the album up.
- With `cue.archive_days` set, archived cue images older than that are deleted.
- The last lines of output are `needs_review: N` and one `review:` line per album, ready to pipe into a notification (ntfy, email, Slack). For ntfy, `music-tagger notify` does it for you, with buttons (see below).
- Only one `run` or `choose` works on a state folder at a time. A second one waits for the first (`STATE_DIR/lock`).

Put the incoming folder outside the library, or name it `_Incoming` inside it, so it isn't scanned twice. For example, with cron:

```cron
30 2 * * *  music-tagger run /srv/music --incoming /srv/music/_Incoming --rules /etc/music-tagger.yaml --apply
```

## Review page and notification buttons

When `run` can't decide on its own, you choose. Most of the time that's a tie between releases of the same album (the digital release or the 3-LP vinyl), and you can settle it from your phone without a terminal.

**The page.** `music-tagger serve` runs a small web page that lists every album waiting for review. Each album shows why it stopped, then its candidate releases from MusicBrainz side by side: cover art, year, country, format, disc count, how many tracks it has for your files, how close each track's length is to yours, and a link to the release on MusicBrainz. The tool's pick is marked. Under each album:

- **File as this** files the album as that release, the same way `run` would have with a pin in your rules.
- **File with my own tags** files it without MusicBrainz, keeping your tags (like `album_overrides: as_is`).
- **Leave it** takes it off the list and out of the notifications until its folder changes.

Filing takes about a minute, because MusicBrainz allows 1 request a second. The page shows progress and the result. Every change goes into the same undo log as `run`, so `music-tagger undo` can put it back.

**Notification buttons.** `music-tagger notify` sends one ntfy notification per album the last `run` listed for review (or one summary when there are more than 5). With `--review-url`, tapping a notification opens the page at that album. An album with candidate releases also gets up to 2 buttons, like **File: 2016 Digital** and **File: 1999 Vinyl x3**, which file it as that release straight from the notification. When it's done, the page sends a confirmation (`Filed: ...` or `Couldn't file: ...`) if you gave `serve` an `--ntfy` topic.

```bash
# the page (keep it running, e.g. as a systemd service)
music-tagger serve ~/Music --incoming ~/Music/_Incoming --rules my-rules.yaml --state ~/.local/state/music-tagger \
    --listen 0.0.0.0:8765 --url https://music.your-tailnet.ts.net:8443 --ntfy https://ntfy.sh/your-topic

# after each nightly run
music-tagger run ~/Music --incoming ~/Music/_Incoming --rules my-rules.yaml --state ~/.local/state/music-tagger --apply
music-tagger notify --state ~/.local/state/music-tagger --ntfy https://ntfy.sh/your-topic --review-url https://music.your-tailnet.ts.net:8443
```

| Option | Default | What it does |
|---|---|---|
| `serve --listen` | `127.0.0.1:8765` | Address and port to listen on. `[::]:8765` answers on IPv6 and IPv4 |
| `serve --url` | none | The page's address as your phone reaches it |
| `serve --ntfy` | none | ntfy topic URL for a confirmation after each album filed from the page or a button |
| `notify --review-url` | none | The page's address. Without it, notifications are text only |
| `NTFY_TOKEN` (environment) | none | Access token, for an ntfy server that needs one |

`serve` and `run` must use the same `--state` folder, and `serve` should get the same `--rules`, `--incoming` and network flags (`--no-fingerprint`, `--no-lastfm`) as your nightly `run`.

**What it remembers.** Your picks are saved in `STATE_DIR/choices.json`, keyed by album folder, and they act like `album_overrides`. When an album is filed, its pick moves with it, so a later rescan of that album still uses the release you chose. A pin in your rules file always wins over a pick from the page. The albums waiting for a decision are in `STATE_DIR/pending.json`.

**By hand.** `choose` is what the page runs, and it works on its own too:

```bash
music-tagger choose "/srv/music/_Incoming/Some Album" --release <MusicBrainz release ID> --library /srv/music --incoming /srv/music/_Incoming --rules my-rules.yaml --state STATE_DIR
music-tagger choose "Artist/Album" --keep-tags ...     # or --leave
```

It refuses (and changes nothing) when MusicBrainz doesn't return the release you picked for those files, or when your rules file pins a different one. If MusicBrainz is down, your pick is saved and the next `run` files the album.

**Keep the page private.** It moves files. Run it on your home network, or behind a private network like [Tailscale](https://tailscale.com) (`tailscale serve` gives it an HTTPS address only your devices can reach), never on the open internet. Opening it needs the secret in `STATE_DIR/serve-token`: notification links carry it, and the page then keeps it in a cookie. Each notification button carries its own one-off code instead, which only files that album as that release. If a link is ever exposed, delete `serve-token` and restart `serve` to make a new one.

## Whole-album images (.cue)

Some rips are one long file for the whole album plus a `.cue` sheet listing where each track starts (`[img+cue]` releases, EAC image rips, many vinyl capture tools). Players, iPods and music servers mostly ignore cue sheets, so the album plays as one song.

**How images are found.** In each album folder, a cue sheet counts as an image's when one of the files it names holds 2 or more tracks:

- The file can be FLAC, WAV, AIFF, APE or WavPack. Cue sheets often name a `.wav` that was later compressed to `.flac`, so a file with the same name and a different extension matches too.
- A FLAC file with the cue sheet embedded in its `CUESHEET` tag (and no `.cue` file) counts as well.
- Cue sheets that sit next to already-split tracks (one file per track) are ignored.

`run` splits these before tagging, and you can do it by hand:

```bash
music-tagger split-cue ~/Music-incoming --dry-run     # list what would be split
music-tagger split-cue ~/Music-incoming               # split, then archive each image
```

- Every cut is sample-exact, and the tracks keep the image's sample rate and bit depth (FLAC out, from FLAC, WAV, AIFF, APE or WavPack in).
- Cuts fall on each track's `INDEX 01`. Pregaps stay at the end of the previous track, and anything before track 1 stays in track 1, so no audio is dropped. Floating-point audio can't be stored losslessly as FLAC, so it's left alone.
- Titles, performers, track numbers, date, genre, ISRCs, songwriters and ReplayGain come from the cue sheet. Other tags and embedded cover art come from the image.
- Before the image is moved, the tracks' decoded audio is compared with the image's, sample for sample. If anything differs, the tracks are deleted, the image stays put, and `run` lists the folder for review.

**Naming split albums.** A cue sheet's titles are whatever the ripping program wrote ("The Mission 'M Is for Milla Mix'"), not names you chose. So for albums `run` has split, `cue.prefer_musicbrainz` uses MusicBrainz's titles and album name even with `fill_only: true` ("The Mission (M Is for Milla mix)"). Those spelling differences also make the match score worse, while a CD image's track lengths are the disc's own table of contents. So when every track is within `cue.length_tolerance` seconds of the MusicBrainz release (and the track counts match), the match counts as high confidence and is filed without asking. Vinyl rips rarely match CD lengths that closely, so expect those to come up for review. `run` remembers which folders it split (`STATE_DIR/cue-splits.json`) until they're filed, so this still applies to an album you approve on a later night.

**What happens to the image.** After a verified split, the image and its cue sheet go to `STATE_DIR/cue-originals/YYYY-MM-DD/<album folder>/` (or `cue.archive_dir`), or are deleted with `cue.originals: delete`. With `cue.archive_days: 30`, each `run` deletes dated folders more than 30 days old. Only folders named like a date are ever deleted, so anything else you keep in the archive folder is safe. The default, `null`, keeps everything.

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
- With `fill_only: true`, it never overwrites a tag you've set unless one of your rules requires it. Tracks split from a cue image are the exception (see `cue.prefer_musicbrainz`): their tags came from the ripping program.
- `apply` never overwrites an existing file. Collisions are reported as errors, and `run` lists them for review.
- Splitting a cue image never changes the image. It's only archived (or deleted) after the new tracks are verified sample for sample.
- `mirror` only removes files it created.
- The review page and notification buttons file albums through `choose`, which logs every change for `undo` like `apply` does. The page only answers with its secret, and each button only does the one thing it says.
- Still, back up before your first `apply`. A filesystem snapshot is ideal.

## Data sources

- [MusicBrainz](https://musicbrainz.org): release and track data, canonical artist names, community genre votes.
- [AcoustID](https://acoustid.org): audio fingerprints.
- [Last.fm](https://www.last.fm): genre tags.
- [Cover Art Archive](https://coverartarchive.org): cover images.
- [iTunes Search API](https://performance-partners.apple.com/search-api): cover images the Cover Art Archive doesn't have.

All of them are free to use at this scale. Please respect their rate limits.

## License

MIT
