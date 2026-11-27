"""Apply a reviewed plan: write tags, embed cover art, organize files. Every change is recorded in an
undo log first, so `music-tagger undo LOG` can put tags and paths back.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import time
import urllib.request

from . import __version__

TAG_FIELDS = ["title", "artist", "albumartist", "album", "year", "genre", "track", "tracktotal", "disc",
              "disctotal", "comp", "comments", "mb_albumid", "mb_trackid"]
COVER_NAMES = ("cover", "folder", "front", "album", "albumart")
USER_AGENT = f"music-tagger/{__version__} ( https://github.com/pddevins/music-tagger )"


def _mediafile(path, id3_version):
    from mediafile import MediaFile
    return MediaFile(path, id3v23=(id3_version == 3))


def _resize(data: bytes, max_size: int) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if max(im.size) > max_size:
        im.thumbnail((max_size, max_size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90, progressive=False)  # baseline JPEG: older iPods can't show progressive
    return buf.getvalue()


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def _album_key(s: str | None) -> str:
    import re
    s = re.sub(r"\s*[\(\[][^)\]]*(edition|deluxe|remaster|version|anniversary|expanded)[^)\]]*[\)\]]", "", s or "", flags=re.I)
    s = re.sub(r"\s*-\s*(single|ep)$", "", s, flags=re.I)
    return re.sub(r"[^a-z0-9]", "", s.lower().replace("&", "and"))


def itunes_cover(artist: str | None, album: str | None, log) -> bytes | None:
    """Look the album up in the public iTunes Search API and return its artwork (up to 1200px)."""
    if not artist or not album:
        return None
    import urllib.parse
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": f"{artist} {album}", "entity": "album", "media": "music", "limit": 25})
    try:
        results = json.loads(_get(url)).get("results", [])
    except Exception as e:
        log(f"  iTunes lookup failed for {artist} - {album}: {e}")
        return None
    want_artist, want_album = _album_key(artist), _album_key(album)
    def score(r):
        a, b = _album_key(r.get("artistName")), _album_key(r.get("collectionName"))
        if not (a == want_artist or want_artist in a or a in want_artist):
            return None
        if b == want_album:
            return 0
        if b.startswith(want_album) or want_album.startswith(b):
            return 1
        return None
    ranked = sorted((sc, i) for i, r in enumerate(results) if (sc := score(r)) is not None)
    if not ranked:
        log(f"  no iTunes match for {artist} - {album}")
        return None
    art = results[ranked[0][1]].get("artworkUrl100", "")
    try:
        return _get(art.replace("100x100bb", "1200x1200bb")) if art else None
    except Exception as e:
        log(f"  iTunes artwork download failed for {artist} - {album}: {e}")
        return None


def find_cover(folder: str, al: dict, cache: dict, log, sources=("folder", "coverartarchive", "coverartarchive_group", "itunes"),
               override: str | None = None) -> bytes | None:
    """Front cover for an album, from the first source that has one. `override` (a file path or URL
    from album_overrides.cover) wins over everything."""
    key = (folder, al.get("release_id"), al.get("albumartist"), al.get("album"))
    if key in cache:
        return cache[key]
    data = None
    if override:
        try:
            data = _get(override) if override.startswith(("http://", "https://")) else open(override, "rb").read()
        except Exception as e:
            log(f"  album cover override {override} unreadable: {e}")
    for source in sources:
        if data is not None:
            break
        if source == "folder":
            for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                stem, ext = os.path.splitext(fn.lower())
                if ext in (".jpg", ".jpeg", ".png") and any(stem.startswith(n) for n in COVER_NAMES):
                    data = open(os.path.join(folder, fn), "rb").read()
                    break
            if data is None and os.path.isdir(folder):  # a lone image is the cover, whatever its name
                images = [fn for fn in os.listdir(folder) if os.path.splitext(fn.lower())[1] in (".jpg", ".jpeg", ".png")]
                if len(images) == 1:
                    data = open(os.path.join(folder, images[0]), "rb").read()
        elif source == "coverartarchive" and al.get("release_id"):
            try:
                data = _get(f"https://coverartarchive.org/release/{al['release_id']}/front-1200")
            except Exception as e:
                log(f"  no Cover Art Archive image for release {al['release_id']}: {e}")
        elif source == "coverartarchive_group" and al.get("releasegroup_id"):
            try:
                data = _get(f"https://coverartarchive.org/release-group/{al['releasegroup_id']}/front-1200")
            except Exception as e:
                log(f"  no Cover Art Archive image for release group {al['releasegroup_id']}: {e}")
        elif source == "itunes":
            data = itunes_cover(al.get("albumartist"), al.get("album"), log)
    if data is not None:
        log(f"  cover art for {al.get('albumartist')} - {al.get('album')}: {len(data) // 1024} KB")
    cache[key] = data
    return data


def apply_plan(plan: dict, rules, log_path: str, only_dirs=None, auto_only=False, log=print) -> dict:
    fcfg = rules["files"]
    id3v = fcfg["id3_version"]
    stats = {"albums": 0, "tags_written": 0, "moved": 0, "art_embedded": 0, "skipped_review": 0, "errors": 0}
    covers = {}
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    undo = open(log_path, "a")
    for al in plan["albums"]:
        if only_dirs and al["dir"] not in only_dirs:
            continue
        if auto_only and not al["auto"]:
            stats["skipped_review"] += 1
            continue
        stats["albums"] += 1
        src_dirs = set()
        for f in al["files"]:
            try:
                target, work, moved = f["new_path"], f["path"], False
                if target != f["path"]:
                    if os.path.exists(target):
                        raise FileExistsError(f"target already exists: {target}")
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if fcfg["mode"] == "copy":  # originals stay untouched: tag the copy
                        shutil.copy2(f["path"], target)
                        work, moved = target, True
                mf = _mediafile(work, id3v)
                before = {k: getattr(mf, k, None) for k in TAG_FIELDS}
                had_art = bool(mf.images)
                changed = False
                for k, (_, new) in f["changes"].items():
                    if k in TAG_FIELDS:
                        setattr(mf, k, new)
                        changed = True
                art_added = False
                if fcfg["embed_art"] and not had_art and al.get("confidence") != "kept as-is":
                    ov = rules["album_overrides"].get(al["dir"], {})
                    data = find_cover(os.path.dirname(f["path"]), al, covers, log, fcfg["art_sources"], ov.get("cover"))
                    if data:
                        from mediafile import Image, ImageType
                        mf.images = [Image(_resize(data, fcfg["art_max_size"]), desc="", type=ImageType.front)]
                        art_added = changed = True
                if changed:
                    mf.save()
                    stats["tags_written"] += 1
                    stats["art_embedded"] += art_added
                if target != f["path"] and fcfg["mode"] == "move":
                    shutil.move(f["path"], target)
                    src_dirs.add(os.path.dirname(f["path"]))
                    moved = True
                stats["moved"] += moved
                undo.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "path": f["path"], "new_path": target,
                                       "moved": moved, "mode": fcfg["mode"], "before": _jsonable(before),
                                       "changed": list(f["changes"]), "art_added": art_added}) + "\n")
                undo.flush()
            except Exception as e:
                stats["errors"] += 1
                log(f"  ERROR {f['path']}: {type(e).__name__}: {e}")
        if fcfg["mode"] == "move":
            for d in src_dirs:
                _move_extras(d, al["new_dir"], fcfg["move_extras"], log)
    undo.close()
    return stats


def _only_extras(folder: str, exts) -> bool:
    """True if a folder (such as Scans/ or Artwork/) holds at least one file and nothing but extras."""
    found = False
    for dp, _, fns in os.walk(folder):
        for fn in fns:
            if os.path.splitext(fn)[1].lower() not in exts:
                return False
            found = True
    return found


def _move_extras(src: str, dst: str, exts, log):
    """Bring cover images, booklets, cue sheets (and subfolders of only those, such as Scans/) along;
    remove the old folder if it's empty."""
    if not os.path.isdir(src) or not dst or os.path.abspath(src) == os.path.abspath(dst):
        return
    for fn in os.listdir(src):
        p = os.path.join(src, fn)
        if os.path.exists(os.path.join(dst, fn)):
            continue
        if os.path.isfile(p) and os.path.splitext(fn)[1].lower() in exts:
            shutil.move(p, os.path.join(dst, fn))
        elif os.path.isdir(p) and not fn.startswith(".") and _only_extras(p, exts):
            shutil.move(p, os.path.join(dst, fn))
    d = src
    while d and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)
    if os.path.isdir(src) and os.listdir(src):
        log(f"  left in {src}: {', '.join(sorted(os.listdir(src))[:5])}")


def _jsonable(d):
    out = {}
    for k, v in d.items():
        out[k] = v if isinstance(v, (str, int, float, bool, type(None))) else str(v)
    return out


def undo(log_path: str, rules, log=print) -> dict:
    """Restore tags and paths from an undo log, newest change first."""
    id3v = rules["files"]["id3_version"]
    entries = [json.loads(l) for l in open(log_path)][::-1]
    stats = {"restored": 0, "errors": 0}
    for e in entries:
        try:
            cur = e["new_path"]
            if e["moved"]:
                if e["mode"] == "copy":
                    os.remove(cur)
                    cur = e["path"]
                else:
                    os.makedirs(os.path.dirname(e["path"]), exist_ok=True)
                    shutil.move(cur, e["path"])
                    cur = e["path"]
            if e["changed"] or e["art_added"]:
                mf = _mediafile(cur, id3v)
                for k in e["changed"]:
                    if k in e["before"]:
                        setattr(mf, k, e["before"][k])
                if e["art_added"]:
                    mf.images = []
                mf.save()
            stats["restored"] += 1
        except Exception as ex:
            stats["errors"] += 1
            log(f"  ERROR undoing {e['path']}: {ex}")
    return stats
