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


def choose(cands: list, nfiles: int, m: dict):
    """Pick the MusicBrainz release to use. Returns (release, confidence, reason_if_none)."""
    if not cands:
        return None, None, "no MusicBrainz candidates"
    top = cands[0]
    if top["distance"] > m["max_distance"]:
        return None, None, f"best MusicBrainz match is too different (distance {top['distance']})"
    rivals = [c for c in cands[1:] if c.get("releasegroup_id") != top.get("releasegroup_id")
              and c["distance"] - top["distance"] < m["rival_margin"]]
    if rivals:
        r = rivals[0]
        return None, None, (f"two different albums match about equally ({top['artist']} - {top['album']} "
                            f"vs {r['artist']} - {r['album']})")
    tied = [c for c in cands if c.get("releasegroup_id") == top.get("releasegroup_id")
            and c["distance"] - top["distance"] <= 0.02]
    best = sorted(tied, key=lambda c: (c["tracks"] != nfiles, c.get("year") or 9999))[0]
    return best, ("high" if top["distance"] <= m["high_confidence"] else "medium"), None


def feat_title(title: str, credit: str | None, albumartist: str) -> str:
    """'Song' with track credit 'A feat. B' on an album by A -> 'Song (feat. B)'."""
    if not credit or norm(credit) == norm(albumartist) or FEAT_IN_TITLE.search(title or ""):
        return title
    if albumartist and albumartist.lower() in credit.lower():
        rest = re.sub(re.escape(albumartist), "", credit, count=1, flags=re.I)
    else:
        rest = credit
    rest = JOINERS.sub("", rest).strip(" ,&/")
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
    order = [(s, lists.get(s, [])) for s in g["sources"]]
    if file_genres:  # stacked or inconsistent existing tags: last resort
        order.append(("existing (mixed)", [x.strip() for fg in file_genres for x in re.split(r"[|;/]", fg)]))
    for source, values in order:
        for raw in values:
            main = rules.map_genre(raw)
            considered.append((source, raw, main))
            if main:
                return main, source, raw, considered
    if g["keep_unmapped_existing"] and len(file_genres) == 1:
        return file_genres[0], "existing (unmapped, kept)", file_genres[0], considered
    return None, None, None, considered


def render_path(template: str, fields: dict) -> str:
    parts = []
    for piece in template.split("/"):
        parts.append(sanitize(piece.format(**{k: sanitize(v, 120) if isinstance(v, str) else v for k, v in fields.items()}), 150))
    return os.path.join(*parts)


def plan_album(rules: Rules, rec: dict, root: str, taken: set, dest_root: str | None = None) -> dict:
    files = rec["files"]
    ov = rules.override(rec["dir"])
    a, c, fcfg = rules["artists"], rules["compilations"], rules["files"]
    fill_only = rules["fill_only"]
    best, conf, why_not = choose(rec.get("candidates", []), len(files), rules["matching"])
    flags = [why_not] if why_not else []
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
    elif file_aa and mb_aa and norm(file_aa) == norm(mb_aa):
        aa, aa_why = (mb_aa if a["spelling"] == "musicbrainz" else file_aa), "spelling"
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
    if spell(aa) != aa:
        aa, aa_why = spell(aa), "spelling override"

    if len({f.get("album") for f in files if f.get("album")}) > 1:
        flags.append("tracks disagree on the album name")
    album = ov.get("album") or pick(most_common(f.get("album") for f in files), (best or {}).get("album")) \
        or os.path.basename(rec["dir"])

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
        flags.append(f"{len(unmatched)} file(s) not matched to a MusicBrainz track")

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
        artist = spell(artist)
        new = {
            "title": title, "artist": artist, "albumartist": aa, "album": album, "year": year,
            "track": pick(f.get("track"), t.get("medium_index") or t.get("index")),
            "tracktotal": pick(f.get("tracktotal"), t.get("medium_total")),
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
    return {
        "dir": rec["dir"], "signature": rec.get("signature"),
        "new_dir": os.path.dirname(out_files[0]["new_path"]) if out_files else None,
        "match": f"{best['artist']} - {best['album']} ({best.get('year')})" if best else "",
        "release_id": (best or {}).get("album_id"),
        "distance": rec["candidates"][0]["distance"] if rec.get("candidates") else None,
        "confidence": conf or "none", "auto": auto, "compilation": bool(comp),
        "albumartist": aa, "albumartist_rule": aa_why, "genre": genre, "genre_from": f"{gsrc}: {graw}" if genre else "",
        "year": year, "year_note": year_note, "flags": flags, "files": out_files,
    }


def plan(rules: Rules, scan_jsonl: str, root: str, dest_root: str | None = None) -> dict:
    taken, albums = set(), []
    for line in open(scan_jsonl):
        rec = json.loads(line)
        if rules.override(rec["dir"]).get("skip"):
            continue
        albums.append(plan_album(rules, rec, root, taken, dest_root))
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
