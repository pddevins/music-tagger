"""Read-only scan: current tags plus MusicBrainz candidates and Last.fm genre tags, per album folder.

Uses beets' matching engine (album/artist/title similarity, track count, track lengths, and AcoustID
audio fingerprints when available). Never writes to music files. Output: one JSON line per album.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wma", ".ape", ".wv"}
FIELDS = ["artist", "albumartist", "album", "title", "track", "tracktotal", "disc", "disctotal", "year",
          "genre", "comp", "comments", "length", "format", "bitrate", "mb_albumid", "mb_trackid",
          "albumtypes", "label"]


def album_dirs(root: str, skip=("_Incoming",)):
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip and not d.startswith("."))
        files = sorted(f for f in fns if os.path.splitext(f)[1].lower() in AUDIO and not f.startswith("."))
        if files:
            yield dp, [os.path.join(dp, f) for f in files]


def item_genre(it) -> str | None:
    """beets 2.x keeps genres as a list (`genres`); older versions have a single `genre` string."""
    genres = it.get("genres")
    if isinstance(genres, (list, tuple)) and genres:
        return "; ".join(str(g) for g in genres if g) or None
    g = it.get("genre")
    return g or None


def album_signature(files) -> str:
    st = [os.stat(f) for f in files]
    return f"{len(st)}:{max(s.st_mtime_ns for s in st)}:{sum(s.st_size for s in st)}"


def _ser(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, (list, tuple)):
        return [_ser(x) for x in v]
    return v


def _track(t):
    keys = ["title", "artist", "artist_credit", "artist_id", "artists", "index", "medium", "medium_index",
            "medium_total", "length", "track_id", "disctitle"]
    return {k: _ser(getattr(t, k, None)) for k in keys}


def _album(m):
    i = m.info
    keys = ["album", "album_id", "artist", "artist_id", "artist_credit", "artists", "va", "albumtype",
            "albumtypes", "year", "month", "day", "original_year", "label", "media", "mediums", "country",
            "albumdisambig", "releasegroup_id", "genre", "genres"]
    d = {k: _ser(getattr(i, k, None)) for k in keys}
    d["distance"] = round(float(m.distance), 4)
    d["penalties"] = {k: round(v, 4) for k, v in m.distance.items() if v}
    d["tracks"] = len(i.tracks)
    d["extra_items"] = [_ser(it.path) for it in (getattr(m, "extra_items", None) or [])]
    d["missing_tracks"] = [_track(t) for t in (getattr(m, "extra_tracks", None) or [])]
    d["mapping"] = {_ser(it.path): _track(t) for it, t in m.mapping.items()}
    return d


class Scanner:
    def __init__(self, state_dir: str, fingerprint: bool = True, lastfm: bool = True):
        os.makedirs(state_dir, exist_ok=True)
        beets_dir = os.path.join(state_dir, "beets")
        os.makedirs(beets_dir, exist_ok=True)
        cfg = os.path.join(beets_dir, "config.yaml")
        plugins = ["musicbrainz"] + (["chroma"] if fingerprint else [])
        Path(cfg).write_text(
            "# Written by music-tagger. beets is only used for MusicBrainz matching; it never writes files.\n"
            f"library: {os.path.join(beets_dir, 'unused.db')}\n"
            f"plugins: [{', '.join(plugins)}]\n"
            "musicbrainz:\n  genres: yes\n"
            "import:\n  languages: [en]\n")
        os.environ["BEETSDIR"] = beets_dir
        from beets import config, plugins as bplugins
        config.read(user=True)
        bplugins.load_plugins()
        bplugins.send("pluginload")
        self.lastfm = lastfm
        self._cache = {}

    def _lastfm(self, kind, *names):
        if not self.lastfm or not all(names):
            return []
        key = (kind,) + tuple(n.lower() for n in names)
        if key in self._cache:
            return self._cache[key]
        from beetsplug.lastgenre.client import LASTFM
        out = []
        for _ in range(3):
            try:
                obj = LASTFM.get_album(*names) if kind == "album" else LASTFM.get_artist(*names)
                out = [(t.item.get_name(), int(t.weight)) for t in obj.get_top_tags(limit=10)]
                break
            except Exception as e:  # network hiccup: retry; unknown album/artist: give up
                if "not found" in str(e).lower() or "invalid" in str(e).lower():
                    break
                time.sleep(2)
        self._cache[key] = out
        return out

    def scan_album(self, root: str, folder: str, files: list[str], release_id: str | None = None) -> dict:
        from beets.autotag.match import tag_album
        from beets.autotag.source import Source
        from beets.library import Item
        items, bad = [], []
        for p in files:
            try:
                items.append(Item.from_path(p))
            except Exception as e:  # truncated download, zero-filled copy, wrong extension
                bad.append((os.path.basename(p), e))
        if bad:
            raise UnreadableFiles(bad)
        rec = {"dir": os.path.relpath(folder, root), "signature": album_signature(files), "files": [], "error": None}
        for it in items:
            rec["files"].append({"path": _ser(it.path), **{k: _ser(it.get(k)) for k in FIELDS}})
            rec["files"][-1]["genre"] = item_genre(it)
        # beets logs MusicBrainz failures (HTTP 502, timeouts) and carries on with no candidates. Catch
        # those so an outage isn't mistaken for "this album isn't on MusicBrainz".
        errors = _ErrorLog()
        beets_log = logging.getLogger("beets")
        beets_log.addHandler(errors)
        try:
            proposal = tag_album(Source.from_items(items), search_ids=[release_id] if release_id else [])
            rec["recommendation"] = str(proposal.recommendation)
            rec["candidates"] = [_album(m) for m in proposal.candidates[:5]]
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {e}"[:300]
            rec["candidates"] = []
        finally:
            beets_log.removeHandler(errors)
        mb = [msg for msg in errors.messages if "musicbrainz" in msg.lower()]
        if mb:
            rec["lookup_failed"] = True
            rec["error"] = f"MusicBrainz lookup failed ({_short_error(mb[0])})"
        aa = items[0].albumartist or items[0].artist
        rec["lastfm_album"] = self._lastfm("album", aa, items[0].album)
        rec["lastfm_artist"] = self._lastfm("artist", aa)
        top = rec["candidates"][0] if rec["candidates"] else None
        if top and top.get("artist") and top["artist"].lower() != (aa or "").lower() and not top.get("va"):
            rec["lastfm_artist_mb"] = self._lastfm("artist", top["artist"])
        return rec


class _ErrorLog(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.messages = []

    def emit(self, record):
        try:
            self.messages.append(record.getMessage())
        except Exception:
            pass


def _short_error(msg: str) -> str:
    """'Error in 'MusicBrainz.album_for_id': 502 Server Error: Bad Gateway for url: ...' -> '502 Server Error: Bad Gateway'."""
    msg = msg.split("': ", 1)[-1] if msg.startswith("Error in '") else msg.split(": ", 1)[-1]
    msg = msg.split(" for url:", 1)[0]
    if "Max retries exceeded" in msg or "Connection" in msg:
        return "couldn't connect"
    return msg[:120]


class UnreadableFiles(Exception):
    """One or more files in an album folder can't be read as audio."""
    def __init__(self, bad):
        self.bad = bad
        names = ", ".join(n for n, _ in bad[:3]) + (f" and {len(bad) - 3} more" if len(bad) > 3 else "")
        super().__init__(f"{len(bad)} file(s) can't be read as audio ({names}): the file is damaged or "
                         "incomplete, so copy it again from the source. Nothing in this folder was changed")


def scan(root: str, out_path: str, state_dir: str, only: list[str] | None = None, fingerprint=True,
         lastfm=True, overrides: dict | None = None, log=print, failed: dict | None = None) -> int:
    """Scan every album folder under root (or only the given relative folders). Resumable: folders
    already in out_path are skipped. A folder with unreadable files is skipped and logged, and its
    reason is put in `failed` (relative folder -> reason) when given."""
    scanner = Scanner(state_dir, fingerprint, lastfm)
    done = set()
    if os.path.exists(out_path):
        done = {json.loads(l)["dir"] for l in open(out_path)}
    n = 0
    with open(out_path, "a") as out:
        for folder, files in album_dirs(root):
            rel = os.path.relpath(folder, root)
            if rel in done or (only and rel not in only):
                continue
            ov = (overrides or {}).get(rel, {})
            if ov.get("skip"):
                continue
            try:
                rec = scanner.scan_album(root, folder, files, ov.get("musicbrainz_release"))
            except UnreadableFiles as e:
                log(f"{rel}: skipped, {e}")
                if failed is not None:
                    failed[rel] = str(e)
                continue
            out.write(json.dumps(rec) + "\n"); out.flush()
            top = rec["candidates"][0] if rec["candidates"] else None
            log(f"{rel}: {len(files)} tracks, best match "
                f"{top['distance'] if top else '-'} {(top['artist'] + ' - ' + top['album']) if top else (rec['error'] or 'none')}")
            n += 1
    return n


if __name__ == "__main__":
    scan(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
