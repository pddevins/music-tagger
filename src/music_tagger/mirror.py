"""Keep a lossy copy of a (lossless) library for devices and apps that need it, such as older iPods.

  music-tagger mirror SOURCE DEST --rules RULES --state STATE_DIR

- Lossless files (FLAC, WAV, AIFF, APE, WavPack) are converted with ffmpeg (default: MP3 V0, ID3v2.3).
- Files already in a device-friendly format (MP3, AAC/M4A, ...) are copied as they are.
- Tags are copied from the source; cover art is resized to `art_max_size` as a baseline JPEG.
- Changed sources are converted again; deleted sources have their copies removed. Only files the
  mirror created are ever removed: anything else in DEST is left alone and reported.
- Playlists (.m3u/.m3u8) are copied with their paths pointed at the converted files.
- Each run that adds or changes songs writes an import list (an .m3u8 of just those songs) to
  DEST/<import_lists folder>, for players such as iTunes that copy files into their own library.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".ape", ".wv"}
PLAYLISTS = {".m3u", ".m3u8"}
FORMATS = {
    "mp3": {"ext": ".mp3", "codec": ["-c:a", "libmp3lame"]},
    "aac": {"ext": ".m4a", "codec": ["-c:a", "aac"]},
    "opus": {"ext": ".opus", "codec": ["-c:a", "libopus"]},
}


def _sig(path: str) -> str:
    st = os.stat(path)
    return f"{st.st_size}:{st.st_mtime_ns}"


def _quality_args(fmt: str, quality: str) -> list[str]:
    q = str(quality)
    if fmt == "mp3":
        return ["-q:a", q[1:]] if q.upper().startswith("V") else ["-b:a", q]
    return ["-b:a", q]


def _copy_tags_and_art(src: str, dst: str, id3v23: bool, art_max: int, keep_src_tags: bool = True):
    from mediafile import Image, ImageType, MediaFile
    from .apply import _resize
    out = MediaFile(dst, id3v23=id3v23)
    if keep_src_tags:
        s = MediaFile(src)
        for field in s.fields():
            if field in ("images", "art"):
                continue
            try:
                v = getattr(s, field)
            except Exception:
                continue
            if v not in (None, "", [], 0) or field == "comp":
                try:
                    setattr(out, field, v)
                except Exception:
                    pass
        images = s.images
    else:
        images = out.images
    if images:
        img = images[0]
        out.images = [Image(_resize(img.data, art_max), desc="", type=ImageType.front)]
    out.save()


def _convert(src: str, tmp: str, cfg: dict):
    f = FORMATS[cfg["format"]]
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src, "-map", "0:a:0", "-map_metadata", "-1",
           *f["codec"], *_quality_args(cfg["format"], cfg["quality"])]
    if cfg["format"] == "mp3":
        cmd += ["-id3v2_version", str(cfg["id3_version"]), "-f", "mp3"]
    elif cfg["format"] == "aac":
        cmd += ["-f", "ipod"]
    elif cfg["format"] == "opus":
        cmd += ["-f", "ogg"]
    subprocess.run(cmd + [tmp], check=True, capture_output=True)


def _process(job):
    src, dst, kind, cfg = job
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".partial"
    try:
        if kind == "convert":
            _convert(src, tmp, cfg)
            _copy_tags_and_art(src, tmp, cfg["id3_version"] == 3, cfg["art_max_size"])
        else:
            shutil.copy2(src, tmp)
            if os.path.splitext(src)[1].lower() == ".mp3" or cfg["resize_copied_art"]:
                _copy_tags_and_art(src, tmp, cfg["id3_version"] == 3, cfg["art_max_size"], keep_src_tags=False)
        os.replace(tmp, dst)
        return None
    except Exception as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        detail = e.stderr.decode(errors="replace")[-300:] if isinstance(e, subprocess.CalledProcessError) else str(e)
        return f"{src}: {type(e).__name__}: {detail}"


def _rewrite_playlist(src: str, dst: str, renamed: dict, src_root: str, dst_root: str):
    """Copy a playlist, pointing each entry at its mirrored file (relative entries stay relative)."""
    base = os.path.dirname(src)
    lines = []
    for line in open(src, encoding="utf-8-sig", errors="replace").read().splitlines():
        if line.strip() and not line.startswith("#"):
            target = os.path.normpath(os.path.join(base, line.strip()))
            rel = os.path.relpath(target, src_root)
            if rel in renamed:
                new_abs = os.path.join(dst_root, renamed[rel])
                line = os.path.relpath(new_abs, os.path.dirname(dst)) if not os.path.isabs(line.strip()) else new_abs
        lines.append(line)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def mirror(src_root: str, dst_root: str, cfg: dict, state_dir: str, log=print) -> dict:
    os.makedirs(state_dir, exist_ok=True)
    state_path = os.path.join(state_dir, "mirror-state.json")
    state = json.load(open(state_path)) if os.path.exists(state_path) else {}
    fmt_ext = FORMATS[cfg["format"]]["ext"]
    skip_dirs = set(cfg["skip_folders"])
    jobs, renamed, playlists, seen = [], {}, [], set()
    for dp, dns, fns in os.walk(src_root):
        dns[:] = sorted(d for d in dns if d not in skip_dirs and not d.startswith("."))
        for fn in sorted(fns):
            if fn.startswith("."):
                continue
            src = os.path.join(dp, fn)
            rel = os.path.relpath(src, src_root)
            ext = os.path.splitext(fn)[1].lower()
            if ext in PLAYLISTS:
                playlists.append(rel)
                continue
            if ext in LOSSLESS:
                kind, out_rel = "convert", os.path.splitext(rel)[0] + fmt_ext
            elif ext in cfg["copy_formats"]:
                kind, out_rel = "copy", rel
            else:
                continue
            renamed[rel] = out_rel
            seen.add(rel)
            prev = state.get(rel)
            if prev and prev["sig"] == _sig(src) and prev["out"] == out_rel and os.path.exists(os.path.join(dst_root, out_rel)):
                continue
            jobs.append((rel, out_rel, kind))
    stats = {"converted": 0, "copied": 0, "removed": 0, "unchanged": len(seen) - len(jobs), "errors": 0, "playlists": len(playlists)}
    done = []
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        results = pool.map(_process, [(os.path.join(src_root, r), os.path.join(dst_root, o), k, cfg) for r, o, k in jobs])
        for (rel, out_rel, kind), err in zip(jobs, results):
            if err:
                stats["errors"] += 1
                log(f"  ERROR {err}")
                continue
            old = state.get(rel, {}).get("out")
            if old and old != out_rel and os.path.exists(os.path.join(dst_root, old)):
                os.remove(os.path.join(dst_root, old))
            state[rel] = {"sig": _sig(os.path.join(src_root, rel)), "out": out_rel}
            stats["converted" if kind == "convert" else "copied"] += 1
            done.append(out_rel)
            json.dump(state, open(state_path, "w"))  # progress survives an interrupted first run
    for rel in [r for r in state if r not in seen]:  # source gone: remove the copy we made
        out = os.path.join(dst_root, state.pop(rel)["out"])
        if os.path.exists(out):
            os.remove(out)
            stats["removed"] += 1
            d = os.path.dirname(out)
            while d.startswith(os.path.abspath(dst_root)) and d != os.path.abspath(dst_root) and os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
                d = os.path.dirname(d)
    json.dump(state, open(state_path, "w"))
    for rel in playlists:
        _rewrite_playlist(os.path.join(src_root, rel), os.path.join(dst_root, rel), renamed, src_root, dst_root)
    if done and cfg["import_lists"]:
        folder = os.path.join(dst_root, cfg["import_lists"])
        os.makedirs(folder, exist_ok=True)
        name = os.path.join(folder, f"{dt.datetime.now():%Y-%m-%d %H%M} ({len(done)} songs).m3u8")
        with open(name, "w", encoding="utf-8") as fh:
            fh.write("#EXTM3U\n" + "\n".join(os.path.relpath(os.path.join(dst_root, o), folder) for o in sorted(done)) + "\n")
        stats["import_list"] = name
        cutoff = dt.datetime.now() - dt.timedelta(days=cfg["import_list_days"])
        for fn in os.listdir(folder):
            p = os.path.join(folder, fn)
            if fn.endswith(".m3u8") and dt.datetime.fromtimestamp(os.path.getmtime(p)) < cutoff:
                os.remove(p)
    managed = {v["out"] for v in state.values()} | set(playlists)
    foreign = []
    for dp, dns, fns in os.walk(dst_root):
        dns[:] = [d for d in dns if not (cfg["import_lists"] and os.path.join(dp, d) == os.path.join(dst_root, cfg["import_lists"]))]
        for fn in fns:
            rel = os.path.relpath(os.path.join(dp, fn), dst_root)
            if rel not in managed and not fn.endswith(".partial"):
                foreign.append(rel)
    stats["not_managed"] = len(foreign)
    if foreign:
        log(f"  {len(foreign)} file(s) in {dst_root} weren't made by the mirror and were left alone, e.g. {foreign[:3]}")
    return stats
