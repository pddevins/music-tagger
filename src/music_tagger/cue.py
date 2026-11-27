"""Split whole-album images (one big audio file plus a .cue sheet) into one FLAC per track.

CD rippers and vinyl capture tools often save an album as a single file with a cue sheet listing where
each track starts. Most players, iPods and music servers ignore cue sheets, so the album shows up as one
long song. This module turns the image into separate tracks:

- Cut points come from each track's INDEX 01 (minutes:seconds:frames, 75 frames per second), so every
  cut is sample-exact. Pregaps stay at the end of the previous track; anything before track 1 stays
  in track 1, so no audio is dropped.
- Tracks are written as FLAC at the source's sample rate and bit depth (lossless from FLAC, WAV, AIFF,
  APE, WavPack). Floating-point audio can't be stored losslessly in FLAC and is left alone.
- Titles, performers, track numbers, date, genre, ISRC, songwriter and ReplayGain come from the cue
  sheet; other tags and embedded cover art come from the image file.
- Before the image is touched, the decoded audio of the new tracks is checked against the image:
  every sample has to match. If anything differs, the new tracks are deleted and the image stays.
- After a verified split the image and its cue sheet are archived in a dated folder
  (archive_dir/YYYY-MM-DD/...), or deleted if the user's rules say so. With `archive_days` set, `run`
  deletes dated folders older than that; anything else in archive_dir is never touched.

A cue sheet can also be embedded in a FLAC file's CUESHEET tag; that works the same way.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess

IMAGE_EXTS = (".flac", ".wav", ".aiff", ".aif", ".ape", ".wv")
FRAMES_PER_SECOND = 75
_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class CueError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------
# Parsing

def _read_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


def _value(rest: str) -> str:
    rest = rest.strip()
    if rest.startswith('"'):
        end = rest.rfind('"')
        return rest[1:end] if end > 0 else rest[1:]
    return rest


def parse_time(t: str) -> int:
    """'MM:SS:FF' -> CD frames (1/75 s)."""
    m = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2})", t.strip())
    if not m:
        raise CueError(f"bad cue time {t!r}")
    mm, ss, ff = map(int, m.groups())
    if ss > 59 or ff >= FRAMES_PER_SECOND:
        raise CueError(f"bad cue time {t!r}")
    return (mm * 60 + ss) * FRAMES_PER_SECOND + ff


def frames_to_samples(frames: int, sample_rate: int) -> int:
    return frames * sample_rate // FRAMES_PER_SECOND


def parse_cue(text: str) -> dict:
    """Cue sheet text -> {'album': {...}, 'files': [name, ...], 'tracks': [{...}, ...]}.

    Each track has number, file (index into files), start (frames of INDEX 01), and any of title,
    performer, songwriter, isrc, replaygain_track_gain, replaygain_track_peak."""
    album: dict = {}
    files: list[str] = []
    tracks: list[dict] = []
    cur = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        word, _, rest = line.partition(" ")
        word = word.upper()
        target = cur if cur is not None else album
        if word == "FILE":
            # FILE "name" WAVE: the type is the last word, the name may contain spaces
            m = re.match(r'^\s*"(.*)"\s+\S+\s*$', rest) or re.match(r"^\s*(.*?)\s+\S+\s*$", rest)
            files.append(m.group(1) if m else _value(rest))  # a track's INDEX 01 can follow in the new file
        elif word == "TRACK":
            num, _, kind = rest.strip().partition(" ")
            if kind.strip().upper() != "AUDIO":
                cur = {"skip": True}
                continue
            if not files:
                raise CueError("TRACK before any FILE")
            cur = {"number": int(num), "file": len(files) - 1}
            tracks.append(cur)
        elif word == "INDEX" and cur is not None and not cur.get("skip"):
            idx, _, t = rest.strip().partition(" ")
            if int(idx) == 1:
                cur["start"] = parse_time(t)
                cur["file"] = len(files) - 1  # INDEX 01 decides which file the track lives in
        elif word in ("TITLE", "PERFORMER", "SONGWRITER", "ISRC", "CATALOG"):
            target[word.lower()] = _value(rest)
        elif word == "REM":
            key, _, val = rest.strip().partition(" ")
            key = key.upper()
            val = _value(val)
            if key in ("DATE", "GENRE", "COMMENT", "COMPOSER", "LABEL"):
                target[key.lower()] = val
            elif key in ("DISCNUMBER", "DISC"):
                n, _, total = val.partition("/")
                if n.strip().isdigit():
                    album["disc"] = int(n)
                if total.strip().isdigit():
                    album["disctotal"] = int(total)
            elif key == "TOTALDISCS" and val.isdigit():
                album["disctotal"] = int(val)
            elif key.startswith("REPLAYGAIN_"):
                target[key.lower()] = val
    tracks = [t for t in tracks if not t.get("skip")]
    for t in tracks:
        if "start" not in t:
            raise CueError(f"track {t['number']} has no INDEX 01")
    return {"album": album, "files": files, "tracks": tracks}


# ---------------------------------------------------------------------------------------------------
# Finding images

def _resolve(folder: str, name: str, audio_in_folder: list[str], single_file_cue: bool) -> str | None:
    """Find the audio file a cue FILE line points at. Cue sheets often name a .wav that was later
    compressed to .flac, or differ in case."""
    base = os.path.basename(name.replace("\\", "/"))
    by_lower = {f.lower(): f for f in audio_in_folder}
    if base.lower() in by_lower:
        return os.path.join(folder, by_lower[base.lower()])
    stem = os.path.splitext(base)[0].lower()
    for f in audio_in_folder:
        if os.path.splitext(f)[0].lower() == stem:
            return os.path.join(folder, f)
    if single_file_cue and len(audio_in_folder) == 1:
        return os.path.join(folder, audio_in_folder[0])
    return None


def _embedded_cuesheet(path: str) -> str | None:
    if not path.lower().endswith(".flac"):
        return None
    try:
        from mutagen.flac import FLAC
        tags = FLAC(path).tags or {}
        for k in ("CUESHEET", "cuesheet"):
            if k in tags:
                return tags[k][0]
    except Exception:
        return None
    return None


def find_images(folder: str) -> list[dict]:
    """Whole-album images in one folder: [{'cue': path or None, 'sheet': parsed, 'audio': [paths]}].

    A cue sheet counts only if one of its files holds two or more tracks; per-track cue sheets
    (the kind EAC writes next to already-split tracks) are ignored."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    audio = [f for f in names if f.lower().endswith(IMAGE_EXTS) and os.path.isfile(os.path.join(folder, f))]
    if not audio:
        return []
    found, claimed = [], set()
    candidates = [(os.path.join(folder, f), _read_text(os.path.join(folder, f)))
                  for f in names if f.lower().endswith(".cue") and not f.startswith(".")]
    if not candidates and len(audio) == 1:
        sheet = _embedded_cuesheet(os.path.join(folder, audio[0]))
        if sheet:
            candidates = [(None, sheet)]
    for cue_path, text in candidates:
        try:
            sheet = parse_cue(text)
        except CueError:
            continue
        if not sheet["tracks"]:
            continue
        paths = [_resolve(folder, n, audio, len(sheet["files"]) == 1) for n in sheet["files"]]
        if cue_path is None:
            paths = [os.path.join(folder, audio[0])] * len(sheet["files"])
        counts = {}
        for t in sheet["tracks"]:
            counts[t["file"]] = counts.get(t["file"], 0) + 1
        if not any(c >= 2 for c in counts.values()):
            continue
        used = sorted({paths[i] for i in counts if paths[i]})
        if any(paths[i] is None for i in counts) or claimed & set(used):
            continue
        claimed |= set(used)
        found.append({"cue": cue_path, "sheet": sheet, "audio": paths})
    return found


# ---------------------------------------------------------------------------------------------------
# Splitting

def _probe(path: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=sample_rate,sample_fmt,bits_per_raw_sample,bits_per_sample,channels",
                          "-of", "json", path], check=True, capture_output=True, text=True).stdout
    s = json.loads(out)["streams"][0]
    bits = int(s.get("bits_per_raw_sample") or 0) or int(s.get("bits_per_sample") or 0)
    return {"rate": int(s["sample_rate"]), "fmt": s["sample_fmt"], "bits": bits}


def _flac_args(info: dict) -> list[str]:
    fmt = info["fmt"].rstrip("p")
    if fmt in ("flt", "dbl"):
        raise CueError("floating-point audio can't be stored losslessly as FLAC")
    if fmt in ("u8", "s16") or (info["bits"] and info["bits"] <= 16):
        return ["-sample_fmt", "s16"]
    return ["-sample_fmt", "s32", "-bits_per_raw_sample", str(info["bits"] or 24)]


def _pcm_md5(inputs: list[str], concat_list: str | None = None) -> str:
    """md5 of the decoded audio (as 32-bit PCM, which holds 16- and 24-bit samples exactly)."""
    src = ["-f", "concat", "-safe", "0", "-i", concat_list] if concat_list else ["-i", inputs[0]]
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *src, "-map", "0:a:0", "-c:a", "pcm_s32le",
                          "-f", "md5", "-"], check=True, capture_output=True, text=True).stdout
    return out.strip()


def safe_name(s: str) -> str:
    s = _BAD_CHARS.sub("-", s or "").strip().rstrip(".")
    return s[:150] or "Untitled"


def plan_split(image: dict, probe=_probe) -> list[dict]:
    """Where each track starts and ends, in samples of its source file."""
    sheet = image["sheet"]
    info = {}
    jobs = []
    tracks = sheet["tracks"]
    for i, t in enumerate(tracks):
        src = image["audio"][t["file"]]
        if src not in info:
            info[src] = probe(src)
        rate = info[src]["rate"]
        first_in_file = i == 0 or tracks[i - 1]["file"] != t["file"]
        start = 0 if first_in_file else frames_to_samples(t["start"], rate)
        nxt = tracks[i + 1] if i + 1 < len(tracks) and tracks[i + 1]["file"] == t["file"] else None
        end = frames_to_samples(nxt["start"], rate) if nxt else None
        if end is not None and end <= start:
            raise CueError(f"track {t['number']} ends before it starts")
        jobs.append({"track": t, "src": src, "start": start, "end": end, "info": info[src]})
    return jobs


def _tag(out: str, src: str, sheet: dict, t: dict, total: int, id3v23: bool = False):
    from mediafile import MediaFile
    s, mf = MediaFile(src), MediaFile(out)
    skip = {"title", "track", "tracktotal", "images", "art", "mb_trackid", "mb_releasetrackid", "isrc", "lyrics",
            "rg_track_gain", "rg_track_peak", "acoustid_id", "acoustid_fingerprint", "length", "bitrate",
            "format", "samplerate", "bitdepth", "channels", "bitrate_mode", "encoder_info", "encoder_settings"}
    for field in s.fields():
        if field in skip:
            continue
        try:
            v = getattr(s, field)
            if v not in (None, "", [], 0):
                setattr(mf, field, v)
        except Exception:
            pass
    al = sheet["album"]
    mf.title = t.get("title") or f"Track {t['number']}"
    if t.get("performer") or al.get("performer"):
        mf.artist = t.get("performer") or al.get("performer")
    if al.get("performer"):
        mf.albumartist = al["performer"]
    if al.get("title"):
        mf.album = al["title"]
    mf.track, mf.tracktotal = t["number"], total
    if al.get("disc"):
        mf.disc = al["disc"]
    if al.get("disctotal"):
        mf.disctotal = al["disctotal"]
    m = re.match(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", al.get("date") or "")
    if m:
        mf.year = int(m.group(1))
        if m.group(2):
            mf.month = int(m.group(2))
        if m.group(3):
            mf.day = int(m.group(3))
    if al.get("genre"):
        mf.genre = al["genre"]
    if t.get("songwriter") or t.get("composer"):
        mf.composer = t.get("songwriter") or t.get("composer")
    if t.get("isrc"):
        mf.isrc = t["isrc"]
    if al.get("catalog"):
        mf.barcode = al["catalog"]
    for src_key, field, holder in (("replaygain_track_gain", "rg_track_gain", t), ("replaygain_track_peak", "rg_track_peak", t),
                                   ("replaygain_album_gain", "rg_album_gain", al), ("replaygain_album_peak", "rg_album_peak", al)):
        m = re.match(r"\s*([-+]?\d+(?:\.\d+)?)", holder.get(src_key) or "")
        if m:
            setattr(mf, field, float(m.group(1)))
    if s.images:
        mf.images = s.images
    mf.save()


def split_image(image: dict, name_template: str = "{track:02d} - {title}", log=print) -> list[str]:
    """Write one FLAC per track next to the image and verify them. Returns the new paths; raises on
    any problem, after removing whatever it wrote. The image itself is never changed here."""
    jobs = plan_split(image)
    folder = os.path.dirname(jobs[0]["src"])
    total = len(jobs)
    written, partials = [], []
    try:
        for j in jobs:
            t = j["track"]
            name = safe_name(name_template.format(track=t["number"], title=t.get("title") or f"Track {t['number']}",
                                                  artist=t.get("performer") or image["sheet"]["album"].get("performer") or ""))
            final = os.path.join(folder, name + ".flac")
            if os.path.exists(final) and final not in image["audio"]:
                raise CueError(f"{os.path.basename(final)} already exists")
            tmp = final + ".partial"
            trim = f"atrim=start_sample={j['start']}" + (f":end_sample={j['end']}" if j["end"] is not None else "")
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", j["src"], "-map", "0:a:0", "-map_metadata", "-1",
                   "-af", trim + ",asetpts=N/SR/TB", "-c:a", "flac", "-compression_level", "8",
                   *_flac_args(j["info"]), "-f", "flac", tmp]
            partials.append(tmp)
            subprocess.run(cmd, check=True, capture_output=True)
            _tag(tmp, j["src"], image["sheet"], t, total)
            written.append((tmp, final))
        # every sample of every source file has to come back out of the new tracks, in order
        for src in dict.fromkeys(j["src"] for j in jobs):
            mine = [tmp for (tmp, _), j in zip(written, jobs) if j["src"] == src]
            lst = os.path.join(folder, ".music-tagger-concat.txt")
            with open(lst, "w") as fh:
                fh.write("".join("file '" + p.replace("'", "'\\''") + "'\n" for p in mine))
            try:
                ok = _pcm_md5([src]) == _pcm_md5(mine, lst)
            finally:
                os.remove(lst)
            if not ok:
                raise CueError(f"split tracks don't match {os.path.basename(src)} sample for sample")
        for tmp, final in written:
            os.replace(tmp, final)
        log(f"  split {os.path.basename(jobs[0]['src'])} into {total} tracks (verified sample-exact)")
        return [final for _, final in written]
    except Exception:
        for p in partials:
            if os.path.exists(p):
                os.remove(p)
        raise


def dispose_originals(image: dict, mode: str, archive_dir: str | None, rel_folder: str, log=print, today=None):
    """After a verified split: move the image and its cue sheet to archive_dir/<today>/rel_folder, or delete them."""
    paths = list(dict.fromkeys(p for p in image["audio"] if p))
    if image["cue"]:
        paths.append(image["cue"])
    if mode == "delete":
        for p in paths:
            os.remove(p)
        log(f"  deleted the image and cue sheet ({len(paths)} file(s))")
        return
    dest = os.path.join(archive_dir, (today or dt.date.today()).isoformat(), rel_folder)
    os.makedirs(dest, exist_ok=True)
    for p in paths:
        target = os.path.join(dest, os.path.basename(p))
        n = 1
        while os.path.exists(target):
            stem, ext = os.path.splitext(os.path.basename(p))
            target = os.path.join(dest, f"{stem} ({n}){ext}")
            n += 1
        shutil.move(p, target)
    log(f"  archived the image and cue sheet in {dest}")


def purge_archive(archive_dir: str | None, days: int | None, today=None, log=print) -> list[str]:
    """Delete archive_dir/YYYY-MM-DD folders more than `days` days old. Only folders named like a date
    are considered, so nothing else that lives in archive_dir is ever removed."""
    if days is None or not archive_dir or not os.path.isdir(archive_dir):
        return []
    today = today or dt.date.today()
    removed = []
    for name in sorted(os.listdir(archive_dir)):
        path = os.path.join(archive_dir, name)
        if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", name) and os.path.isdir(path)):
            continue
        try:
            day = dt.date.fromisoformat(name)
        except ValueError:
            continue
        if (today - day).days > days:
            shutil.rmtree(path)
            removed.append(name)
            log(f"  deleted archived cue images from {name} (older than {days} days)")
    return removed


def load_registry(state_dir: str) -> dict:
    """Folders whose tracks came from a cue split and haven't been filed yet: {absolute path: date}.
    `run` uses it to prefer MusicBrainz names for them, even on a later night."""
    path = os.path.join(state_dir, "cue-splits.json")
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}


def save_registry(state_dir: str, registry: dict):
    os.makedirs(state_dir, exist_ok=True)
    live = {k: v for k, v in registry.items() if os.path.isdir(k)}
    with open(os.path.join(state_dir, "cue-splits.json"), "w") as fh:
        json.dump(live, fh, indent=1)


def split_all(root: str, cfg: dict, archive_dir: str | None, dry_run: bool = False, skip=("_Incoming",), log=print,
              registry: dict | None = None) -> dict:
    """Split every whole-album image under root. Returns {'split': [folders], 'failed': {folder: why}}.
    Split folders are added to `registry` (see load_registry) when one is given."""
    result = {"split": [], "failed": {}}
    for dp, dns, _ in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip and not d.startswith("."))
        for image in find_images(dp):
            rel = os.path.relpath(dp, root)
            n = len(image["sheet"]["tracks"])
            if dry_run:
                log(f"{rel}: would split {os.path.basename(image['audio'][0])} into {n} tracks")
                continue
            log(f"{rel}: splitting into {n} tracks")
            try:
                split_image(image, cfg["name_template"], log)
                dispose_originals(image, cfg["originals"], archive_dir, rel, log)
                result["split"].append(rel)
                if registry is not None:
                    registry[os.path.abspath(dp)] = dt.date.today().isoformat()
            except Exception as e:
                detail = e.stderr.decode(errors="replace")[-300:] if isinstance(e, subprocess.CalledProcessError) else str(e)
                result["failed"][rel] = f"couldn't split the cue image: {detail}"
                log(f"  ERROR {detail}")
    return result
