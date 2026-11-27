import pytest

from music_tagger import rules as R


def test_defaults_load():
    r = R.load(None)
    assert r["fill_only"] is True
    assert r.map_genre("Alternative Metal") == "Metal"
    assert r.map_genre("Hip-Hop") == "Hip Hop"
    assert r.map_genre("90s") is None


def test_unknown_option_is_rejected(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("artists:\n  artist_equals_albumartist: true\n")
    with pytest.raises(R.RulesError, match="unknown option 'artists.artist_equals_albumartist'"):
        R.load(p)


def test_bad_choice_is_rejected(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("year: newest\n")
    with pytest.raises(R.RulesError, match="year"):
        R.load(p)


def test_map_target_must_be_a_main_genre(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("genres:\n  main_genres: [Rock]\n  map: [[\"metal\", Metal]]\n")
    with pytest.raises(R.RulesError, match="isn't in genres.main_genres"):
        R.load(p)


def test_example_profile(tmp_path):
    r = R.load("examples/one-artist-everywhere.yaml")
    assert r.map_genre("Black Metal") == "Heavy Metal"
    assert r.map_genre("Darkwave") == "Rock"
    assert r.map_genre("Gothic Rock") == "Rock"
    assert r.map_genre("Dirty South") == "Rap"
    assert r.map_genre("West Coast Hip Hop") == "Hip Hop"
    assert r.map_genre("Hip-Hop/Rap") is None        # ambiguous on purpose
    assert r.map_genre("Classic Rock") == "Classic Rock"
    assert r.map_genre("Pop Punk") == "Punk"
    assert r.spell("Tool") == "TOOL"


def test_example_config_is_valid():
    R.load("config/rules.example.yaml")


def test_default_classical_map():
    r = R.load(None)
    assert r.map_genre("Opera") == "Classical"
    assert r.map_genre("Baroque") == "Classical"
    assert r.map_genre("chamber pop") == "Pop"      # "chamber" alone must not mean Classical
