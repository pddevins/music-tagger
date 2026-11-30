# AGENTS.md: running music-tagger for a user

Instructions for AI coding agents (Claude Code, Codex, Cursor, Aider and others) helping someone clean up their music library with this tool. The user's music collection is irreplaceable to them, so follow this workflow in order and don't skip the review step.

## 1. Learn the user's rules before scanning

Ask only what the defaults don't already answer. The questions that matter:

1. **Which apps and devices do they listen on, and how do those group music?** If they group differently (some by Artist, some by Album Artist), suggest `artists.artist_equals_album_artist: true`.
2. **What should happen to guest credits** ("feat.")? Options: `title`, `keep` or `drop`.
3. **Compilations** (soundtracks, "best of" albums): should each track keep its performer, or should the Album Artist be used everywhere?
4. **Their genre list.** Offer to build it from what's in their library. The scan and plan report show every raw genre and where it lands.
5. **Any names with a deliberate spelling** (for example "TOOL"): these go in `artists.spelling_overrides`.
6. **Where files should end up,** and in-place (`mode: move`) or a tagged copy (`mode: copy` with `destination`).
7. **Old devices** (iPods, car stereos): keep `id3_version: 3` and `art_max_size: 600`.

Write their answers to a rules file (start from `config/rules.example.yaml` or `examples/`). Then run `music-tagger check-rules FILE`, which rejects unknown or invalid options.

## 2. Scan (read-only)

```bash
music-tagger scan LIBRARY --rules RULES --out scan.jsonl
```

- It's slow: MusicBrainz allows 1 request per second, and fingerprinting reads each file. Run it in the background for large libraries.
- It's resumable: re-running it skips albums already in `scan.jsonl`.
- `--only "Artist/Album"` scans a single folder, which is useful for testing rules.

## 3. Plan and review with the user (read-only)

```bash
music-tagger plan scan.jsonl --library LIBRARY --rules RULES --out plan.json
```

Then summarize `report/report.html` for the user:

- **Albums needing review.** Explain each reason in plain words.
- **The genre decisions table.** Users almost always want to adjust a few mappings.
- **Spot checks.** Show 2 or 3 real before/after examples, including one compilation.

Iterate: edit the rules or add `album_overrides`, re-run `plan` (no need to re-scan), and review again. Only move on when the user has said the plan looks right.

## 4. Back up, then apply

- **Confirm a backup exists.** Suggest a filesystem snapshot (ZFS, Btrfs, LVM), a copy, or `files.mode: copy` into a new folder.
- **Never run `apply` with `--yes` without explicit approval in this conversation.** A plan they approved earlier for a different rules file doesn't count.

```bash
music-tagger apply plan.json --rules RULES --yes      # writes an undo log next to plan.json
```

- **Report the stats honestly.** If `errors` is above 0, show the error lines.
- **Spot-check a few files afterwards,** for example by reading tags back with `mutagen-inspect` or `ffprobe`.
- **Undoing:** `music-tagger undo UNDO.jsonl --rules RULES --yes` reverses a run.
- **Rename album exception keys.** `album_overrides` are keyed by folder, and `apply` prints `album_overrides: rename key ...` lines when organizing moved one. Update the rules file before the next scan.
- **Confirm a clean run.** Re-scan the organized library and re-plan. A clean library shows no tag changes and no file moves, apart from albums still flagged for review.

## 5. Optional: nightly mode

```bash
music-tagger run LIBRARY --incoming INCOMING --rules RULES --state STATE_DIR --apply
```

- **What it changes:** it only applies albums that are high confidence (per `matching.auto_apply`) and have no review flags. Everything else is listed in `STATE_DIR/review.json` and in the `review:` output lines.
- **Acting on a review line:** the reason says what to do. `medium confidence: matched ...` names the release it picked and why it stopped. Check that release with the user, then file it with `music-tagger choose FOLDER --release MBID --library LIBRARY --incoming INCOMING --rules RULES --state STATE_DIR` (or `--keep-tags`, or `--leave`). That's what the review page runs, so the choice is remembered the same way. `can't be read as audio` means the user has to copy the file again. `MusicBrainz lookup failed` fixes itself on the next run.
- **Review page and buttons:** `music-tagger serve` lets the user do the same from a browser, and `music-tagger notify` puts buttons for simple picks on ntfy notifications. If the user wants that, set `serve` up as a service with the same `--state`, `--rules` and `--incoming` as the nightly `run`, and keep it off the public internet (home network or Tailscale only). Never share `STATE_DIR/serve-token`.
- **Notifications:** wire `needs_review: N` into whatever the user uses (ntfy, email, a chat webhook) and schedule it with cron or a systemd timer.

Whole-album images (one file plus a `.cue` sheet) are split into tracks by `run` before tagging, then named from MusicBrainz (`cue.prefer_musicbrainz`), and filed automatically when every track length matches the release (`cue.length_tolerance`). To do it on its own, use `music-tagger split-cue FOLDER --dry-run` first, then without `--dry-run`. If a split fails verification the image is left untouched and the folder shows up for review: tell the user, don't split it another way.

## 6. Optional: a converted copy

`music-tagger mirror SOURCE DEST --rules RULES --state STATE_DIR` keeps a lossy copy (MP3 V0 by default) of a lossless library, for iPods and other devices. Run it after `run` in the nightly job. It only removes files it created; anything else in DEST is reported and left alone. Make sure DEST isn't inside SOURCE.

## Rules for agents

- **Never edit music files directly** (with mutagen, ffmpeg, or anything else) as a shortcut. Go through `plan` and `apply`, so every change is in the undo log.
- **Don't change the user's rules file without telling them** what changed and why.
- **Don't strip DRM or convert protected files** (`.m4p`). Tell the user and move on.
- **Low-confidence matches are the user's call.** Suggest a specific MusicBrainz release with `album_overrides: {"Folder": {musicbrainz_release: "<id>"}}`, and let them confirm.
- **Respect the data sources.** Don't parallelize MusicBrainz requests or remove the rate limiting.

## Project layout

- `src/music_tagger/rules.py`: the options, their defaults and validation. Add new options here first.
- `src/music_tagger/scan.py`: read-only MusicBrainz, AcoustID and Last.fm collection.
- `src/music_tagger/plan.py`: the rules engine. These are pure functions, and `tests/` covers them.
- `src/music_tagger/apply.py`: the only module that writes music files in place, plus `undo`.
- `src/music_tagger/cue.py`: splits whole-album images into tracks (writes the new tracks next to the image, then archives or deletes the image only after verifying them).
- `src/music_tagger/mirror.py`: builds the converted copy (writes only inside its destination).
- `src/music_tagger/choices.py`: the user's picks (`choices.json`), the albums waiting for review (`pending.json`), and the lock `run` and `choose` share.
- `src/music_tagger/serve.py`: the review page. It reads `pending.json` and runs `choose` for each button.
- `src/music_tagger/notify.py`: ntfy notifications with buttons.
- `src/music_tagger/report.py`: the HTML and CSV report.
- `src/music_tagger/cli.py`: the commands.

Run the tests with `pip install -e .[dev] && pytest`. A new rule option needs a default in `DEFAULTS`, documentation in `config/rules.example.yaml`, and a test.
