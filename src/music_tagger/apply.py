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


def find_cover(folder: str, release_id: str | None, cache: dict, log) -> bytes | None:
    key = (folder, release_id)
    if key in cache:
        return cache[key]
    data = None
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        stem, ext = os.path.splitext(fn.lower())
        if ext in (".jpg", ".jpeg", ".png") and any(stem.startswith(n) for n in COVER_NAMES):
            data = open(os.path.join(folder, fn), "rb").read()
            break
    if data is None and release_id:
        url = f"https://coverartarchive.org/release/{release_id}/front-1200"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except Exception as e:
            log(f"  no cover art from Cover Art Archive for {release_id}: {e}")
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
                    data = find_cover(os.path.dirname(f["path"]), al.get("release_id"), covers, log)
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


def _move_extras(src: str, dst: str, exts, log):
    """Bring cover images, booklets, cue sheets along; remove the old folder if it's empty."""
    if not os.path.isdir(src) or not dst or os.path.abspath(src) == os.path.abspath(dst):
        return
    for fn in os.listdir(src):
        p = os.path.join(src, fn)
        if os.path.isfile(p) and os.path.splitext(fn)[1].lower() in exts and not os.path.exists(os.path.join(dst, fn)):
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
