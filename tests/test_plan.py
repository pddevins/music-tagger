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


def test_partial_album_judged_on_its_songs():
    c = cand(0.36, tracks=11, penalties={"missing_tracks": 0.32, "tracks": 0.005, "data_source": 0.035})
    best, conf, why = choose([c], 1, {**M, "partial_albums": True})
    assert best is c and conf == "medium" and why is None
    assert choose([c], 1, {**M, "partial_albums": False})[0] is None


def test_choose_rejects_weak_match():
    assert choose([cand(0.4)], 2, M)[0] is None


def test_feat_title():
    assert feat_title("Song", "A feat. B", "A") == "Song (feat. B)"
    assert feat_title("Song", "A & B", "A") == "Song (feat. B)"
    assert feat_title("Song (feat. B)", "A feat. B", "A") == "Song (feat. B)"
    assert feat_title("Song", "A", "A") == "Song"
    assert feat_title("Song", "B", "A") == "Song (feat. B)"
    assert feat_title("Roxanne", "The Police", "Sting & The Police") == "Roxanne"      # duo member, not a guest
    assert feat_title("Fields of Gold", "Sting", "Sting & The Police") == "Fields of Gold"
    assert feat_title("Song", "Sting & Guest", "Sting & The Police") == "Song (feat. Guest)"
    assert feat_title("Anchor", "Beautiful Eulogy feat. Josh Garrels", "Josh Garrels") == "Anchor (feat. Beautiful Eulogy)"
    assert feat_title("Lean On", "Major Lazer & DJ Snake feat. MØ", "Major Lazer") == "Lean On (feat. DJ Snake & MØ)"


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


def test_guest_removed_from_album_artist(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", artist="Daktyl feat. Evan Mellows", albumartist="Daktyl feat. Evan Mellows",
               album="Forgettable - Single", title="Forgettable", track=1)]
    al = plan(r, _scan(tmp_path, files, []), "/lib")["albums"][0]
    tags = al["files"][0]["tags"]
    assert tags["albumartist"] == "Daktyl" and tags["artist"] == "Daktyl"
    assert tags["title"] == "Forgettable (feat. Evan Mellows)"


def test_ascii_punctuation_and_holiday_priority(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", album="Christmas", title="x", track=1)]
    mapping = {"/lib/In/Album/1.flac": t("I\u2019m Here", 1, artist="Wu\u2010Tang Clan")}
    rel = release(mapping, artist="Wu\u2010Tang Clan", artists=["Wu\u2010Tang Clan"], album="Christmas",
                  genres=["blues rock", "christmas music"])
    al = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]
    tags = al["files"][0]["tags"]
    assert tags["albumartist"] == "Wu-Tang Clan" and tags["artist"] == "Wu-Tang Clan"
    assert al["genre"] == "Christmas"


def test_priority_must_be_a_main_genre(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("genres:\n  priority: [Opera]\n")
    import pytest
    with pytest.raises(R.RulesError, match="genres.priority"):
        R.load(p)


def test_release_type_soundtrack(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", album="Mix", title="x", track=1, albumartist="Various Artists", artist="B")]
    mapping = {"/lib/In/Album/1.flac": t("x", 1, artist="B")}
    rel = release(mapping, artist="Various Artists", va=True, album="Mix", genres=["classic rock"],
                  albumtypes=["album", "compilation", "soundtrack"])
    assert plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["genre"] == "Soundtrack"
    r.cfg["genres"]["use_release_type"] = False
    assert plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["genre"] == "Classic Rock"


def test_priority_order_christmas_beats_soundtrack(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", album="A Charlie Brown Christmas", title="x", track=1)]
    mapping = {"/lib/In/Album/1.flac": t("x", 1, artist="Vince Guaraldi Trio")}
    rel = release(mapping, artist="Vince Guaraldi Trio", artists=["Vince Guaraldi Trio"],
                  genres=["jazz", "christmas music"], albumtypes=["album", "soundtrack"])
    assert plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["genre"] == "Christmas"


def test_soundtrack_as_fallback_only(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    r.cfg["genres"]["priority"] = ["Christmas"]
    r.cfg["genres"]["fallback"] = ["Soundtrack"]
    files = [f("/lib/In/Album/1.flac", album="KPop", title="x", track=1)]
    mapping = {"/lib/In/Album/1.flac": t("x", 1)}
    rel = release(mapping, genres=["k-pop"], albumtypes=["album", "soundtrack"])
    assert plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["genre"] == "Pop"
    rel = release(mapping, genres=[], albumtypes=["album", "soundtrack"])
    assert plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["genre"] == "Soundtrack"


def test_as_is_keeps_every_tag(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    r.cfg["album_overrides"] = {"In/Album": {"as_is": True, "why": "custom mix"}}
    files = [f("/lib/In/Album/a.mp3", artist="Sting", albumartist="Sting", album="Mix A", title="One", track=2),
             f("/lib/In/Album/b.mp3", artist="Sting", albumartist="Sting", album="Mix B", title="Two", track=7)]
    al = plan(r, _scan(tmp_path, files, [release({})]), "/lib")["albums"][0]
    assert all(not x["changes"] for x in al["files"])
    assert [x["new_path"] for x in al["files"]] == ["/lib/Sting/Album/a.mp3", "/lib/Sting/Album/b.mp3"]
    assert not al["flags"]


def test_bonus_track_gets_album_tags_and_consistent_total(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f(f"/lib/In/Album/{n}.flac", title=f"Song {n}", track=n, album="PHM") for n in (1, 2, 3)]
    mapping = {"/lib/In/Album/1.flac": t("Song 1", 1), "/lib/In/Album/2.flac": t("Song 2", 2)}
    al = plan(r, _scan(tmp_path, files, [release(mapping)]), "/lib")["albums"][0]
    bonus = al["files"][2]["tags"]
    assert bonus["title"] == "Song 3" and bonus["albumartist"] == "Rage Against the Machine" and bonus["genre"] == "Heavy Metal"
    assert {x["tags"]["tracktotal"] for x in al["files"]} == {3}
    assert not al["flags"] and any("not on the MusicBrainz release" in n for n in al["notes"])


def test_spelling_override_matches_musicbrainz_rename(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    r.spelling["ye"] = "Kanye West"
    files = [f("/lib/In/Album/1.flac", artist="Kanye West", albumartist="Kanye West", album="MBDTF", title="x", track=1)]
    rel = release({"/lib/In/Album/1.flac": t("x", 1, artist="Ye")}, artist="Ye", artists=["Ye"], genres=["hip hop"])
    al = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]
    assert al["albumartist"] == "Kanye West" and al["files"][0]["tags"]["artist"] == "Kanye West" and not al["flags"]


def test_genre_tree_walks_up_to_a_main_genre():
    r = R.load("examples/one-artist-everywhere.yaml")
    r.tree_parent = {"zydeco": "cajun", "cajun": "folk", "folk": None, "bebop": "jazz", "jazz": None}
    assert r.map_genre("zydeco") == "Folk"
    assert r.map_genre("bebop") is None            # Jazz isn't in this profile's list
    r.cfg["genres"]["main_genres"].append("Jazz")
    assert r.map_genre("bebop") == "Jazz"


def test_replace_tags_override(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", artist="Sting", albumartist="Sting", album="Greatest Hits' 2000",
               title="Fields Of Gold", track=12, year=2000)]
    mapping = {"/lib/In/Album/1.flac": {**t("Fields of Gold", 3, artist="Sting"), "medium_total": 14}}
    rel = release(mapping, artist="Sting", artists=["Sting"], album="Fields of Gold: The Best of Sting 1984\u20131994",
                  year=1994, original_year=1994, genres=["pop rock"], tracks=14)
    keep = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["files"][0]["tags"]
    assert keep["album"] == "Greatest Hits' 2000" and keep["track"] == 12
    r.cfg["album_overrides"] = {"In/Album": {"replace_tags": True}}
    new = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]["files"][0]["tags"]
    assert new["album"] == "Fields of Gold: The Best of Sting 1984-1994" and new["track"] == 3
    assert new["title"] == "Fields of Gold" and new["year"] == 1994 and new["tracktotal"] == 14


def test_apply_reports_moved_override_keys():
    from music_tagger.cli import moved_override_keys
    r = R.load(None)
    r.cfg["album_overrides"] = {"Old/Folder": {"genre": "Rock"}}
    plan_ = {"root": "/lib", "albums": [{"dir": "Old/Folder", "new_dir": "/lib/Artist/Album"}]}
    assert moved_override_keys(plan_, r) == ["album_overrides: rename key 'Old/Folder' to 'Artist/Album' in your rules file"]


def test_same_named_release_groups_are_not_rivals():
    a = cand(0.1, rg="rg1", artist="System of a Down", album="Toxicity", year=2001)
    b = cand(0.11, rg="rg2", artist="System of a Down", album="Toxicity", year=2001)
    best, conf, why = choose([a, b], 2, M)
    assert best is not None and why is None


def test_guest_in_musicbrainz_album_artist_is_not_a_conflict(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    files = [f("/lib/In/Album/1.flac", artist="Daktyl", albumartist="Daktyl", album="Forgettable", title="Forgettable (feat. Evan Mellows)", track=1)]
    rel = release({"/lib/In/Album/1.flac": t("Forgettable", 1, artist="Daktyl feat. Evan Mellows")},
                  artist="Daktyl feat. Evan Mellows", artists=["Daktyl", "Evan Mellows"], album="Forgettable", genres=["electronic"])
    al = plan(r, _scan(tmp_path, files, [rel]), "/lib")["albums"][0]
    assert al["albumartist"] == "Daktyl" and not al["flags"]
    assert al["files"][0]["tags"]["title"] == "Forgettable (feat. Evan Mellows)"


def test_item_genre_reads_beets_lists():
    from music_tagger.scan import item_genre
    class It(dict):
        def get(self, k, d=None): return dict.get(self, k, d)
    assert item_genre(It(genres=["Alternative"])) == "Alternative"
    assert item_genre(It(genres=["Rock", "Pop"])) == "Rock; Pop"
    assert item_genre(It(genre="Jazz")) == "Jazz"
    assert item_genre(It()) is None


def _cue_album(tmp_path, second_length=223.4):
    files = [f("/lib/In/Album/1.flac", artist="Puscifer", albumartist="Puscifer", album="'C' Is for", title="Polar Bear", length=242.3),
             f("/lib/In/Album/2.flac", artist="Puscifer", albumartist="Puscifer", album="'C' Is for",
               title="The Mission 'M Is for Milla Mix'", length=second_length)]
    mapping = {"/lib/In/Album/1.flac": {**t("Polar Bear", 1, artist="Puscifer"), "length": 242.0},
               "/lib/In/Album/2.flac": {**t("The Mission (M Is for Milla mix)", 2, artist="Puscifer"), "length": 223.0}}
    rel = release(mapping, distance=0.1303, artist="Puscifer", album='"C" Is for (Please Insert Sophomoric Genitalia Reference HERE) E.P.',
                  artists=["Puscifer"])
    return _scan(tmp_path, files, [rel])


def test_cue_split_album_takes_musicbrainz_names_and_trusts_lengths(tmp_path):
    r = R.load(None)
    scan_path = _cue_album(tmp_path)
    plain = plan(r, scan_path, "/lib")["albums"][0]
    assert plain["confidence"] == "medium" and plain["files"][1]["tags"]["title"] == "The Mission 'M Is for Milla Mix'"
    al = plan(r, scan_path, "/lib", cue_dirs={"In/Album"})["albums"][0]
    assert al["confidence"] == "high" and al["auto"] is True
    assert al["files"][1]["tags"]["title"] == "The Mission (M Is for Milla mix)"
    assert al["files"][0]["tags"]["album"] == '"C" Is for (Please Insert Sophomoric Genitalia Reference HERE) E.P.'
    assert any("cue image" in n for n in al["notes"])


def test_cue_split_album_with_a_wrong_length_stays_medium(tmp_path):
    al = plan(R.load(None), _cue_album(tmp_path, second_length=231.0), "/lib", cue_dirs={"In/Album"})["albums"][0]
    assert al["confidence"] == "medium" and al["auto"] is False
    assert al["files"][1]["tags"]["title"] == "The Mission (M Is for Milla mix)"    # names still from MusicBrainz


def test_cue_options_can_be_turned_off(tmp_path):
    r = R.load(None)
    r.cfg["cue"].update(prefer_musicbrainz=False, length_tolerance=None)
    al = plan(r, _cue_album(tmp_path), "/lib", cue_dirs={"In/Album"})["albums"][0]
    assert al["confidence"] == "medium" and al["files"][1]["tags"]["title"] == "The Mission 'M Is for Milla Mix'"


def test_tied_releases_prefer_the_one_whose_disc_count_fits():
    """A digital rip with no disc numbers isn't filed as the 3-LP vinyl just because the vinyl is older."""
    from music_tagger.plan import disc_count
    digital = cand(0.12, year=2016, tracks=25, mediums=1, media="Digital Media")
    vinyl = cand(0.12, year=1999, tracks=25, mediums=3, media='12" Vinyl')
    assert choose([digital, vinyl], 25, M, discs=1)[0] is digital
    assert choose([digital, vinyl], 25, M, discs=3)[0] is vinyl
    assert choose([digital, vinyl], 25, M)[0] is vinyl              # no disc info: oldest, as before
    short = cand(0.12, year=1990, tracks=24, mediums=1)
    assert choose([short, vinyl], 25, M, discs=1)[0] is vinyl         # track count still comes first
    assert disc_count([{"disc": None}, {"disc": 0}]) == 1
    assert disc_count([{"disc": 1}, {"disc": 2}]) == 2
    assert disc_count([{"disc": 2, "disctotal": None}]) == 2          # one file from disc 2
    assert disc_count([{"disc": 1, "disctotal": 3}]) == 3


def test_review_reason_says_what_matched_and_why_it_stopped():
    from music_tagger.plan import _choose, review_reason
    vinyl = cand(0.1229, year=1999, tracks=25, mediums=3, media='12" Vinyl', country="GB",
                 penalties={"tracks": 0.1059, "data_source": 0.0169})
    digital = cand(0.1229, year=2016, tracks=25, mediums=1, media="Digital Media", country="XW",
                   albumdisambig="definitive edition", penalties={"tracks": 0.1059, "data_source": 0.0169})
    best, conf, _, tied = _choose([vinyl, digital], 25, M, discs=1)
    why = review_reason(best, tied, 25, 1, M)
    assert conf == "medium" and best is digital
    assert why.startswith("medium confidence: matched A - X (2016, XW, Digital Media, definitive edition)")
    assert "score 0.123, needs 0.12 or lower to file automatically (mostly track titles and lengths)" in why
    assert "2 releases of this album scored about the same; picked this one because its disc count fits the files" in why
    best, _, _, tied = _choose([vinyl, digital], 25, M, discs=3)
    assert "(1999, GB, 12\" Vinyl, 3 discs)" in review_reason(best, tied, 25, 3, M)
    part = cand(0.05, tracks=12, penalties={"missing_tracks": 0.3})
    best, conf, _, tied = _choose([part], 10, M)
    why = review_reason(best, tied, 10, 1, M)
    assert conf == "medium" and "only 10 of its 12 tracks are here" in why and "score" not in why and "tied" not in why


def test_plan_puts_the_review_reason_on_medium_albums(tmp_path):
    files = [f("/in/01.flac", title="One", track=1), f("/in/02.flac", title="Two", track=2)]
    rel = release({"/in/01.flac": t("One", 1), "/in/02.flac": t("Two", 2)}, distance=0.15, penalties={"tracks": 0.15})
    al = plan(R.load(None), _scan(tmp_path, files, [rel]), "/in")["albums"][0]
    assert al["confidence"] == "medium" and "mostly track titles and lengths" in al["review_reason"]
    rel["distance"] = 0.05
    assert plan(R.load(None), _scan(tmp_path, files, [rel]), "/in")["albums"][0]["review_reason"] is None


def test_musicbrainz_outage_is_flagged_not_called_unmatched(tmp_path):
    files = [f("/in/01.flac", title="One", track=1)]
    al = plan(R.load(None), _scan(tmp_path, files, [], lookup_failed=True,
                                  error="MusicBrainz lookup failed (502 Server Error: Bad Gateway)"), "/in")["albums"][0]
    assert al["lookup_failed"] and not al["auto"]
    assert al["flags"][0].startswith("MusicBrainz lookup failed (502 Server Error: Bad Gateway). MusicBrainz is probably down")
    assert "no MusicBrainz candidates" not in al["flags"]


def test_short_error():
    from music_tagger.scan import _short_error
    assert _short_error("Error in 'MusicBrainz.album_for_id': 502 Server Error: Bad Gateway for url: https://x") == "502 Server Error: Bad Gateway"
    assert _short_error("Error in 'MusicBrainz.album_for_id': HTTPConnectionPool(host='x', port=9): Max retries exceeded") == "couldn't connect"
    assert _short_error("Error searching MusicBrainz: 503 Server Error: Service Unavailable for url: y") == "503 Server Error: Service Unavailable"
