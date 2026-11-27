import json

from music_tagger import rules as R
from music_tagger.plan import choose, feat_title, plan, sanitize

M = {"max_distance": 0.25, "high_confidence": 0.12, "rival_margin": 0.05}


def cand(distance, rg="rg1", year=2000, tracks=2, **kw):
    return {"distance": distance, "releasegroup_id": rg, "year": year, "tracks": tracks, "artist": "A",
            "album": "X", **kw}


def test_choose_prefers_original_release_on_ties():
    best, conf, why = choose([cand(0.1, year=2010), cand(0.1, year=1996), cand(0.11, year=2009)], 2, M)
    assert best["year"] == 1996 and conf == "high" and why is None


def test_choose_flags_rival_albums():
    best, conf, why = choose([cand(0.1), cand(0.12, rg="rg2", album="Other")], 2, M)
    assert best is None and "two different albums" in why


def test_choose_rejects_weak_match():
    assert choose([cand(0.4)], 2, M)[0] is None


def test_feat_title():
    assert feat_title("Song", "A feat. B", "A") == "Song (feat. B)"
    assert feat_title("Song", "A & B", "A") == "Song (feat. B)"
    assert feat_title("Song (feat. B)", "A feat. B", "A") == "Song (feat. B)"
    assert feat_title("Song", "A", "A") == "Song"
    assert feat_title("Song", "B", "A") == "Song (feat. B)"


def test_sanitize():
    assert sanitize("AC/DC: Live?") == "AC_DC_ Live_"
    assert sanitize("Trailing...") == "Trailing"


def _scan(tmp_path, files, candidates, **extra):
    rec = {"dir": "In/Album", "signature": "x", "files": files, "candidates": candidates,
           "lastfm_album": [], "lastfm_artist": [], **extra}
    p = tmp_path / "scan.jsonl"
    p.write_text(json.dumps(rec) + "\n")
    return str(p)


def f(path, **tags):
    base = {"path": path, "artist": None, "albumartist": None, "album": None, "title": None, "track": None,
            "tracktotal": None, "disc": None, "disctotal": None, "year": None, "genre": None, "comp": False}
    return {**base, **tags}


def release(mapping, **kw):
    r = {"distance": 0.05, "releasegroup_id": "rg", "year": 2012, "original_year": 1994, "tracks": len(mapping),
         "artist": "Rage Against the Machine", "album": "Evil Empire", "album_id": "rel-1", "va": False,
         "mediums": 1, "genres": ["alternative metal", "rock"], "artists": ["Rage Against the Machine"],
         "mapping": mapping}
    r.update(kw)
    return r


def t(title, n, artist="Rage Against the Machine", credit=None):
    return {"title": title, "artist": artist, "artist_credit": credit or artist, "medium": 1, "medium_index": n,
            "medium_total": 2, "track_id": f"rec-{n}"}


def test_one_artist_everywhere(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", artist="Rage Against The Machine", album="Evil Empire", title="People Of The Sun"),
             f("/lib/In/Album/2.flac", artist="Rage Against The Machine feat. Guest", album="Evil Empire", title="Bulls")]
    mapping = {"/lib/In/Album/1.flac": t("People of the Sun", 1),
               "/lib/In/Album/2.flac": t("Bulls on Parade", 2, credit="Rage Against the Machine feat. Guest")}
    p = plan(r, _scan(tmp_path, files, [release(mapping)]), "/lib")
    al = p["albums"][0]
    one, two = al["files"]
    assert al["albumartist"] == "Rage Against the Machine"          # MusicBrainz capitalization
    assert al["genre"] == "Heavy Metal"                              # "alternative metal" rolls up
    assert one["tags"]["title"] == "People Of The Sun"               # fill_only keeps existing titles
    assert one["tags"]["artist"] == "Rage Against the Machine"
    assert two["tags"]["artist"] == "Rage Against the Machine"       # Artist = Album Artist
    assert two["tags"]["title"] == "Bulls (feat. Guest)"             # guest moved to the title
    assert one["tags"]["year"] == 1994 or one["tags"]["year"] == 2012
    assert one["new_path"] == "/lib/Rage Against the Machine/Evil Empire/01 People Of The Sun.flac"
    assert al["auto"] is True


def test_compilation_keeps_performers(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", artist="Blue Swede", albumartist="Various Artists", album="Mix", title="Hooked")]
    mapping = {"/lib/In/Album/1.flac": t("Hooked", 1, artist="Blue Swede")}
    rel = release(mapping, artist="Various Artists", va=True, album="Mix", genres=["soundtrack"])
    al = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]
    tags = al["files"][0]["tags"]
    assert al["compilation"] and tags["albumartist"] == "Various Artists" and tags["artist"] == "Blue Swede"
    assert tags["comp"] is True and al["genre"] == "Soundtrack"


def test_no_match_still_applies_rules_and_flags(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.mp3", artist="tool", album="Undertow", title="Sober", genre="Alternative Metal", track=1)]
    al = plan(r, _scan(tmp_path, files, []), "/lib")["albums"][0]
    assert al["albumartist"] == "TOOL" and al["files"][0]["tags"]["artist"] == "TOOL"
    assert al["genre"] == "Heavy Metal"
    assert al["auto"] is False and any("no MusicBrainz" in x for x in al["flags"])


def test_album_override(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    r.cfg["album_overrides"] = {"In/Album": {"albumartist": "Big Movie", "artist": "Big Movie", "compilation": False,
                                             "performers_to_comment": True}}
    files = [f("/lib/In/Album/1.mp3", artist="Singer A", albumartist="Cast", album="Big Movie OST", title="Song", track=1)]
    al = plan(r, _scan(tmp_path, files, []), "/lib")["albums"][0]
    tags = al["files"][0]["tags"]
    assert tags["artist"] == "Big Movie" and tags["albumartist"] == "Big Movie" and tags["comp"] is False
    assert tags["comments"] == "Performed by Singer A"
