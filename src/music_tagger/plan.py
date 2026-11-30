"""Dry run: turn scan results into proposed tag changes and new file paths, using the user's rules.
Writes nothing to music files.
"""
from __future__ import annotations

import collections
import json
import os
import re

from .rules import Rules

FEAT_IN_TITLE = re.compile(r"[(\[]\s*(feat\.?|ft\.?|featuring|with)\s", re.I)
FEAT_SPLIT = re.compile(r"\s+(feat\.?|ft\.?|featuring|with)\s+", re.I)
JOINERS = re.compile(r"^\s*(,|&|and|/|x|\+|feat\.?|ft\.?|featuring|with)\s*", re.I)
DUO_SPLIT = re.compile(r"\s+(&|and|\+|x|with)\s+|,\s*", re.I)
EMPTY = (None, "", 0, [], False)


def norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower().replace("&", "and"))


def most_common(values):
    vals = [v for v in values if v not in (None, "", 0)]
    return collections.Counter(vals).most_common(1)[0][0] if vals else None


def sanitize(s, limit=100) -> str:
    s = re.sub(r'[\\/:*?"<>|]', "_", str(s or "Unknown")).strip()
    s = re.sub(r"\s+", " ", s).rstrip(". ")
    return s[:limit].rstrip(". ") or "Unknown"


def effective_distance(c: dict, m: dict) -> float:
    """Distance used for decisions. With matching.partial_albums, the penalty for album tracks you
    don't have is left out (a folder with 1 song from a 12-track album can still match well), and so
    is the penalty for files already tagged with a different release ID of the same album."""
    d = c["distance"]
    if m.get("partial_albums", True):
        d -= c.get("penalties", {}).get("missing_tracks", 0)
        d -= c.get("penalties", {}).get("album_id", 0)
    return round(max(d, 0.0), 4)


def choose(cands: list, nfiles: int, m: dict, discs: int | None = None):
    """Pick the MusicBrainz release to use. Returns (release, confidence, reason_if_none)."""
    best, conf, why, _ = _choose(cands, nfiles, m, discs)
    return best, conf, why


def _choose(cands: list, nfiles: int, m: dict, discs: int | None = None):
    """choose(), plus the releases that tied with the pick. Among releases of the same album that score
    about the same, the one with as many tracks as there are files wins, then the one whose disc count
    fits the files (`discs`: how many discs the files say the album has), then the oldest."""
    if not cands:
        return None, None, "no MusicBrainz candidates", []
    ranked = sorted(cands, key=lambda c: effective_distance(c, m))
    top = ranked[0]
    top_d = effective_distance(top, m)
    if top_d > m["max_distance"]:
        return None, None, f"best MusicBrainz match is too different (distance {top_d})", []
    same_name = lambda c: norm(c.get("artist")) == norm(top.get("artist")) and norm(c.get("album")) == norm(top.get("album"))
    rivals = [c for c in ranked[1:] if c.get("releasegroup_id") != top.get("releasegroup_id") and not same_name(c)
              and effective_distance(c, m) - top_d < m["rival_margin"]]
    if rivals:
        r = rivals[0]
        return None, None, (f"two different albums match about equally ({top['artist']} - {top['album']} "
                            f"vs {r['artist']} - {r['album']})"), []
    tied = [c for c in ranked if (c.get("releasegroup_id") == top.get("releasegroup_id") or same_name(c))
            and effective_distance(c, m) - top_d <= 0.02]
    tied.sort(key=lambda c: (c["tracks"] != nfiles, discs is not None and (c.get("mediums") or 1) != discs,
                             c.get("year") or 9999))
    best = tied[0]
    partial = best["tracks"] > nfiles
    conf = "high" if top_d <= m["high_confidence"] and not partial else "medium"
    return best, conf, None, tied


def disc_count(files: list) -> int:
    """How many discs the files say their album has: 1 when they carry no disc numbers."""
    nums = {int(f.get("disc") or 0) for f in files} - {0}
    total = max((int(f.get("disctotal") or 0) for f in files), default=0)
    return max(len(nums), max(nums, default=0), total, 1)


PENALTY_NAMES = {"tracks": "track titles and lengths", "album": "album name", "artist": "artist name",
                 "unmatched_tracks": "files that aren't on the release", "missing_tracks": "missing tracks",
                 "media": "media type", "mediums": "disc count", "year": "year", "country": "country",
                 "label": "label", "catalognum": "catalog number", "albumdisambig": "edition"}


def release_desc(c: dict) -> str:
    """'2016, XW, Digital Media, definitive edition' or '1999, GB, 12" Vinyl, 3 discs'."""
    bits = [str(c.get("year") or ""), c.get("country") or "", c.get("media") or "",
            f"{c['mediums']} discs" if (c.get("mediums") or 1) > 1 else "", c.get("albumdisambig") or ""]
    return ", ".join(b for b in bits if b)


def review_reason(best: dict, tied: list, nfiles: int, discs: int, m: dict) -> str:
    """Why a medium-confidence album wasn't filed automatically, in a line short enough for a phone."""
    d = effective_distance(best, m)
    out = [f"medium confidence: matched {best['artist']} - {best['album']} ({release_desc(best)})"]
    if best["tracks"] > nfiles:
        out.append(f"only {nfiles} of its {best['tracks']} tracks are here")
    if d > m["high_confidence"]:
        # data_source is the same for every MusicBrainz release; partial_albums leaves the other two out of the score
        ignore = {"data_source", "source"} | ({"missing_tracks", "album_id"} if m.get("partial_albums", True) else set())
        pens = {k: v for k, v in (best.get("penalties") or {}).items() if k not in ignore}
        worst = max(pens, key=pens.get) if pens else None
        out.append(f"score {d:.3f}, needs {m['high_confidence']:g} or lower to file automatically"
                   + (f" (mostly {PENALTY_NAMES.get(worst, worst.replace('_', ' '))})" if worst else ""))
    if len(tied) > 1:
        if best["tracks"] == nfiles and any(c["tracks"] != nfiles for c in tied[1:]):
            basis = "its track count fits the files"
        elif any((c.get("mediums") or 1) != discs for c in tied[1:]) and (best.get("mediums") or 1) == discs:
            basis = "its disc count fits the files"
        else:
            basis = "it's the oldest"
        out.append(f"{len(tied)} releases of this album scored about the same; picked this one because {basis}")
    out.append("pin a release with album_overrides: musicbrainz_release if it's the wrong one")
    return "; ".join(out)


def feat_title(title: str, credit: str | None, albumartist: str) -> str:
    """'Song' with track credit 'A feat. B' on an album by A -> 'Song (feat. B)'. Album-artist members
    are never guests: 'Sting' on a 'Sting & The Police' album leaves the title alone."""
    if not credit or norm(credit) == norm(albumartist) or FEAT_IN_TITLE.search(title or ""):
        return title
    if albumartist and albumartist.lower() in credit.lower():
        rest = JOINERS.sub("", re.sub(re.escape(albumartist), "", credit, count=1, flags=re.I)).strip(" ,&/")
    else:
        parts = [p.strip() for p in re.split(r"\s+(?:feat\.?|ft\.?|featuring|with|&|and|x|\+)\s+|,\s*", credit, flags=re.I) if p and p.strip()]
        guests = [p for p in parts if not (albumartist and norm(p) and norm(p) in norm(albumartist))]
        rest = " & ".join(guests) if len(guests) < len(parts) else JOINERS.sub("", credit).strip(" ,&/")
    rest = re.sub(r"\s+(?:feat\.?|ft\.?|featuring)\s+", " & ", rest or "", flags=re.I)
    rest = re.sub(r"\s*(?:,|&|\band\b|/|\bx\b|\+|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b)\s*$", "", rest, flags=re.I).strip()
    return f"{title} (feat. {rest})" if rest else title


def first_artist(credit: str, mb_artists: list | None) -> str:
    if mb_artists:
        return mb_artists[0]
    return DUO_SPLIT.split(credit)[0].strip() if credit else credit


def genre_for(rules: Rules, rec: dict, best: dict | None, files: list):
    """Pick one main genre for the album. Returns (genre, source, raw, considered)."""
    g = rules["genres"]
    considered = []
    file_genres = sorted({f.get("genre") for f in files if f.get("genre")})
    lists = {
        "existing": [file_genres[0]] if len(file_genres) == 1 and "|" not in file_genres[0] and ";" not in file_genres[0] else [],
        "musicbrainz": (best or {}).get("genres") or [],
        "lastfm_album": [t for t, w in rec.get("lastfm_album", []) if w >= g["min_lastfm_weight"]],
        "lastfm_artist": [t for t, w in (rec.get("lastfm_artist_mb") or rec.get("lastfm_artist") or []) if w >= g["min_lastfm_weight"]],
    }
    if g["use_release_type"] and best:  # MusicBrainz release types: "soundtrack", "live", ...
        types = [t for t in (best.get("albumtypes") or []) if t not in ("album", "single", "ep", "compilation", "other")]
        lists["release_type"] = types
        if "release_type" not in g["sources"]:
            g = {**g, "sources": ["release_type"] + list(g["sources"])}
    order = [(s, lists.get(s, [])) for s in g["sources"]]
    if file_genres:  # stacked or inconsistent existing tags: last resort
        order.append(("existing (mixed)", [x.strip() for fg in file_genres for x in re.split(r"[|;/]", fg)]))
    mapped = {}
    for source, values in order:
        mapped[source] = []
        for raw in values:
            main = rules.map_genre(raw)
            considered.append((source, raw, main))
            if main:
                mapped[source].append((main, raw))
    # Priority genres (Holiday, Soundtrack, ...) win, in the order listed, if any album-level
    # source mentions them. Artist-level tags don't count: an artist's Christmas album shouldn't
    # make all of their albums Christmas.
    for pg in g["priority"]:
        for source, _ in order:
            if source == "lastfm_artist":
                continue
            for main, raw in mapped[source]:
                if main == pg:
                    return main, source, raw, considered
    fallback = g["fallback"]
    for source, _ in order:  # first real genre, skipping fallback genres such as Soundtrack
        for main, raw in mapped[source]:
            if main not in fallback:
                return main, source, raw, considered
    for pg in fallback:
        for source, _ in order:
            for main, raw in mapped[source]:
                if main == pg:
                    return main, source, raw, considered
    if g["keep_unmapped_existing"] and len(file_genres) == 1:
        return file_genres[0], "existing (unmapped, kept)", file_genres[0], considered
    return None, None, None, considered


def render_path(template: str, fields: dict) -> str:
    parts = []
    for piece in template.split("/"):
        parts.append(sanitize(piece.format(**{k: sanitize(v, 120) if isinstance(v, str) else v for k, v in fields.items()}), 150))
    return os.path.join(*parts)


def lengths_match(files: list, best: dict, tolerance: float) -> bool:
    """True when every file is mapped to a MusicBrainz track whose length is within `tolerance` seconds."""
    mapping = best.get("mapping") or {}
    for f in files:
        t = mapping.get(f["path"])
        if not t or t.get("length") is None or f.get("length") is None:
            return False
        if abs(float(t["length"]) - float(f["length"])) > tolerance:
            return False
    return bool(files)


def plan_album(rules: Rules, rec: dict, root: str, taken: set, dest_root: str | None = None, from_cue: bool = False) -> dict:
    files = rec["files"]
    ov = rules.override(rec["dir"])
    if ov.get("as_is"):
        return plan_as_is(rules, rec, root, taken, dest_root, ov)
    a, c, fcfg = rules["artists"], rules["compilations"], rules["files"]
    fill_only = rules["fill_only"] and not ov.get("replace_tags")
    discs = disc_count(files)
    best, conf, why_not, tied = _choose(rec.get("candidates", []), len(files), rules["matching"], discs)
    if rec.get("lookup_failed"):
        why_not = (f"{rec.get('error') or 'MusicBrainz lookup failed'}. MusicBrainz is probably down or busy: "
                   "nothing was changed, and the next run tries again")
    flags = [why_not] if why_not else []
    notes = []
    if best and best["tracks"] > len(files):
        notes.append(f"partial album: {len(files)} of {best['tracks']} tracks")
    if from_cue and best:
        # The titles came from a ripper's cue sheet, not from the user: MusicBrainz's are preferred, and
        # a cue image's track lengths are the disc's own table of contents, so matching lengths are
        # strong evidence even when the title spellings differ.
        cue = rules["cue"]
        if cue["prefer_musicbrainz"]:
            fill_only = False
            notes.append("split from a cue image: titles and album name come from MusicBrainz")
        tol = cue["length_tolerance"]
        if conf == "medium" and tol is not None and best["tracks"] == len(files) and lengths_match(files, best, tol):
            conf = "high"
            notes.append(f"split from a cue image: every track is within {tol:g} s of MusicBrainz, so counted as high confidence")
    mapping = (best or {}).get("mapping", {})
    pick = (lambda mine, theirs: mine if (fill_only and mine not in EMPTY) else (theirs if theirs not in EMPTY else mine))
    spell = (lambda n: rules.spell(n))

    comp = ov.get("compilation")
    file_aa = most_common(f.get("albumartist") for f in files)
    if comp is None:
        comp = bool(best and best.get("va")) or norm(file_aa) in (norm(c["album_artist"]), "variousartists", "various")

    mb_aa = (best or {}).get("artist")
    if ov.get("albumartist"):
        aa, aa_why = ov["albumartist"], "album exception"
    elif comp:
        aa, aa_why = c["album_artist"], "compilation"
    elif file_aa and mb_aa and norm(spell(file_aa)) == norm(spell(mb_aa)) and norm(file_aa) != norm(mb_aa):
        aa, aa_why = spell(file_aa), "spelling override"
    elif file_aa and mb_aa and norm(file_aa) == norm(mb_aa):
        aa, aa_why = (mb_aa if a["spelling"] == "musicbrainz" else file_aa), "spelling"
    elif file_aa and mb_aa and a["featured_artists"] in ("title", "drop") and FEAT_SPLIT.search(mb_aa) \
            and norm(FEAT_SPLIT.split(mb_aa)[0]) == norm(file_aa):
        aa, aa_why = file_aa, "guest credit removed from Album Artist"
    elif file_aa and fill_only:
        aa, aa_why = file_aa, "kept"
        if mb_aa:
            flags.append(f"Album Artist '{file_aa}' differs from MusicBrainz '{mb_aa}' (kept yours)")
    elif mb_aa:
        aa, aa_why = mb_aa, "from MusicBrainz"
    else:
        fa = most_common(f.get("artist") for f in files) or ""
        aa = FEAT_SPLIT.split(fa)[0].strip() or "Unknown Artist"
        aa_why = "from Artist (no match)"
        if not file_aa:
            flags.append("no Album Artist and no MusicBrainz match; used the Artist tag")
    if not comp and not ov.get("albumartist") and a["duo_credits"] == "first" and DUO_SPLIT.search(aa or ""):
        aa, aa_why = first_artist(aa, (best or {}).get("artists")), "first credited artist"
    if not comp and not ov.get("albumartist") and a["featured_artists"] in ("title", "drop") and FEAT_SPLIT.search(aa or ""):
        aa, aa_why = FEAT_SPLIT.split(aa)[0].strip(), "guest credit removed from Album Artist"
    aa = rules.text(aa)
    if spell(aa) != aa:
        aa, aa_why = spell(aa), "spelling override"

    if fill_only and not ov.get("album") and len({f.get("album") for f in files if f.get("album")}) > 1:
        flags.append("tracks disagree on the album name")
    album = rules.text(ov.get("album")) or pick(most_common(f.get("album") for f in files), (best or {}).get("album")) \
        or os.path.basename(rec["dir"])
    album = rules.text(album)

    file_year = most_common(f.get("year") for f in files)
    mb_year = best and (best.get("original_year") or best.get("year"))
    year = ov.get("year") or (mb_year if rules["year"] == "original" and mb_year else pick(file_year, mb_year))
    year_note = f"original release {mb_year}" if mb_year and file_year and mb_year != file_year else ""

    genre, gsrc, graw, considered = (ov.get("genre"), "album exception", ov.get("genre"), []) if ov.get("genre") \
        else genre_for(rules, rec, best, files) if rules["genres"]["enabled"] else (None, None, None, [])
    if rules["genres"]["enabled"] and not genre:
        tried = ", ".join(sorted({r for _, r, _ in considered})[:8])
        flags.append(f"no genre matched your list (tried: {tried})" if tried else "no genre information found")

    disctotal = (best or {}).get("mediums") or most_common(f.get("disctotal") for f in files) or 1
    unmatched = [f["path"] for f in files if best and f["path"] not in mapping]
    if unmatched:
        msg = f"{len(unmatched)} file(s) not on the MusicBrainz release; they get the album's tags and keep their own titles"
        (notes if len(unmatched) * 2 <= len(files) else flags).append(msg)

    # Track count per disc: the larger of MusicBrainz's count, the files present and the highest
    # track number, so bonus tracks don't end up with "11 of 10" or an empty total.
    disc_tracks = collections.defaultdict(int)
    for f in files:
        t = mapping.get(f["path"]) or {}
        dn = pick(f.get("disc"), t.get("medium")) or 1
        disc_tracks[dn] = max(disc_tracks[dn], t.get("medium_total") or 0,
                              sum(1 for g in files if (pick(g.get("disc"), (mapping.get(g["path"]) or {}).get("medium")) or 1) == dn),
                              int(pick(f.get("track"), t.get("medium_index")) or 0))
    out_files = []
    for f in files:
        t = mapping.get(f["path"]) or {}
        title = pick(f.get("title"), t.get("title")) or os.path.splitext(os.path.basename(f["path"]))[0]
        credit = t.get("artist_credit") or t.get("artist") or f.get("artist")
        if ov.get("artist"):
            artist = ov["artist"]
        elif comp:
            if c["track_artist"] == "album_artist":
                artist = aa
                title = feat_title(title, credit, "")
            else:
                fa = f.get("artist") or t.get("artist") or ""
                artist = t["artist"] if a["spelling"] == "musicbrainz" and t.get("artist") and norm(t["artist"]) == norm(fa) else fa
        elif a["artist_equals_album_artist"]:
            artist = aa
            if a["featured_artists"] == "title":
                title = feat_title(title, credit, aa)
        else:
            fa = f.get("artist")
            mb_ta = t.get("artist")
            if fa and mb_ta and norm(fa) == norm(mb_ta) and a["spelling"] == "musicbrainz":
                artist = mb_ta
            else:
                artist = pick(fa, mb_ta) or aa
            if a["featured_artists"] == "title" and FEAT_SPLIT.search(artist or "") and norm(FEAT_SPLIT.split(artist)[0]) == norm(aa):
                title = feat_title(title, artist, aa)
                artist = aa
            elif a["featured_artists"] == "drop" and FEAT_SPLIT.search(artist or ""):
                artist = FEAT_SPLIT.split(artist)[0].strip()
        artist = spell(rules.text(artist))
        title = rules.text(title)
        new = {
            "title": title, "artist": artist, "albumartist": aa, "album": album, "year": year,
            "track": pick(f.get("track"), t.get("medium_index") or t.get("index")),
            "tracktotal": pick(f.get("tracktotal"), disc_tracks.get(pick(f.get("disc"), t.get("medium")) or 1)),
            "disc": pick(f.get("disc"), t.get("medium")) or 1,
            "disctotal": pick(f.get("disctotal"), disctotal),
        }
        if rules["genres"]["enabled"]:
            own = None if rules["genres"]["one_per_album"] else rules.map_genre(f.get("genre"))
            new["genre"] = own or genre or f.get("genre")
        if c["set_compilation_flag"]:
            new["comp"] = bool(comp)
        if best:
            new["mb_albumid"] = pick(f.get("mb_albumid"), best.get("album_id"))
            new["mb_trackid"] = pick(f.get("mb_trackid"), t.get("track_id"))
        if ov.get("performers_to_comment") and (t.get("artist_credit") or f.get("artist")):
            performer = t.get("artist_credit") or f.get("artist")
            if norm(performer) != norm(artist):
                new["comments"] = f"Performed by {performer}"
        changes = {}
        for k, v in new.items():
            old = f.get(k)
            if k == "comp":
                old = bool(old)
            if (old in EMPTY and v in EMPTY) or old == v or (isinstance(v, int) and str(old) == str(v)):
                continue
            changes[k] = [old, v]
        ext = os.path.splitext(f["path"])[1].lower()
        new_path = f["path"]
        if fcfg["organize"]:
            dest = dest_root or fcfg["destination"] or root
            dt = int(new["disctotal"] or 1)
            fields = {**new, "disc_track": (f"{int(new['disc'])}-{int(new['track'] or 0):02d}" if dt > 1 else f"{int(new['track'] or 0):02d}"),
                      "track": f"{int(new['track'] or 0):02d}", "genre": new.get("genre") or "Unknown", "year": new["year"] or ""}
            rel = render_path(fcfg["path_template"], fields)
            new_path = os.path.join(dest, rel + ext)
            stem, n = new_path[:-len(ext)], 2
            while new_path.lower() in taken:
                new_path = f"{stem} ({n}){ext}"; n += 1
        taken.add(new_path.lower())
        out_files.append({"path": f["path"], "new_path": new_path, "changes": changes, "tags": new})
    auto_level = rules["matching"]["auto_apply"]
    auto = not flags and (auto_level == "medium" and conf in ("high", "medium") or auto_level == "high" and conf == "high")
    why_review = review_reason(best, tied, len(files), discs, rules["matching"]) if best and conf == "medium" else None
    return {
        "dir": rec["dir"], "signature": rec.get("signature"),
        "new_dir": os.path.dirname(out_files[0]["new_path"]) if out_files else None,
        "match": f"{best['artist']} - {best['album']} ({best.get('year')})" if best else "",
        "release_id": (best or {}).get("album_id"), "releasegroup_id": (best or {}).get("releasegroup_id"), "album": album,
        "distance": effective_distance(best, rules["matching"]) if best else (rec["candidates"][0]["distance"] if rec.get("candidates") else None),
        "confidence": conf or "none", "auto": auto, "compilation": bool(comp),
        "albumartist": aa, "albumartist_rule": aa_why, "genre": genre, "genre_from": f"{gsrc}: {graw}" if genre else "",
        "year": year, "year_note": year_note, "flags": flags, "notes": notes, "files": out_files,
        "review_reason": why_review, "lookup_failed": bool(rec.get("lookup_failed")),
    }


def plan_as_is(rules: Rules, rec: dict, root: str, taken: set, dest_root, ov) -> dict:
    """album_overrides[...].as_is: keep every tag exactly as it is; only move the folder (as a whole,
    with its own file names) under its Album Artist in the destination."""
    files = rec["files"]
    aa = rules.spell(ov.get("albumartist") or most_common(f.get("albumartist") for f in files)
                     or most_common(f.get("artist") for f in files) or "Unknown Artist")
    dest = dest_root or rules["files"]["destination"] or root
    new_dir = os.path.join(dest, sanitize(aa), sanitize(os.path.basename(rec["dir"]))) if rules["files"]["organize"] \
        else os.path.join(root, rec["dir"])
    out = []
    for f in files:
        p = os.path.join(new_dir, os.path.basename(f["path"]))
        taken.add(p.lower())
        out.append({"path": f["path"], "new_path": p, "changes": {}, "tags": {}})
    return {"dir": rec["dir"], "signature": rec.get("signature"), "new_dir": new_dir, "match": "", "release_id": None, "releasegroup_id": None,
            "album": most_common(f.get("album") for f in files),
            "distance": None, "confidence": "kept as-is", "auto": True, "compilation": False, "albumartist": aa,
            "albumartist_rule": "kept as-is", "genre": most_common(f.get("genre") for f in files), "genre_from": "kept as-is",
            "year": most_common(f.get("year") for f in files), "year_note": "", "flags": [],
            "notes": [ov.get("why") or "kept as-is by album exception"], "files": out}


def plan(rules: Rules, scan_jsonl: str, root: str, dest_root: str | None = None, cue_dirs=()) -> dict:
    """cue_dirs: album folders (relative to root) whose tracks were split from a cue image."""
    taken, albums = set(), []
    cue_dirs = set(cue_dirs or ())
    for line in open(scan_jsonl):
        rec = json.loads(line)
        if rules.override(rec["dir"]).get("skip"):
            continue
        albums.append(plan_album(rules, rec, root, taken, dest_root, from_cue=rec["dir"] in cue_dirs))
    fields = collections.Counter(k for al in albums for f in al["files"] for k in f["changes"])
    summary = {
        "albums": len(albums), "tracks": sum(len(al["files"]) for al in albums),
        "confidence": dict(collections.Counter(al["confidence"] for al in albums)),
        "albums_needing_review": sum(1 for al in albums if al["flags"]),
        "tracks_with_tag_changes": sum(1 for al in albums for f in al["files"] if f["changes"]),
        "files_moving": sum(1 for al in albums for f in al["files"] if f["new_path"] != f["path"]),
        "field_changes": dict(fields.most_common()),
        "genres": dict(collections.Counter(al["genre"] or "(none)" for al in albums).most_common()),
        "compilations": sum(1 for al in albums if al["compilation"]),
        "year_differs_from_original": sum(1 for al in albums if al["year_note"]),
    }
    return {"root": dest_root or rules["files"]["destination"] or root, "source": root, "summary": summary, "albums": albums}
