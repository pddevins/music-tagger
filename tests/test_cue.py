"""cue: parsing, finding images, sample-exact splitting, verification, archiving. Splitting needs ffmpeg."""
import os
import shutil
import subprocess

import pytest

from music_tagger import cue as C
from music_tagger import rules as R

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

SHEET = '''REM GENRE "Industrial"
REM DATE 2020-10-30
REM DISC 1/1
REM REPLAYGAIN_ALBUM_GAIN -8.00 dB
PERFORMER "Band"
TITLE "Album"
FILE "Band - Album.wav" WAVE
  TRACK 01 AUDIO
    TITLE "One"
    REM REPLAYGAIN_TRACK_GAIN -7.91 dB
    REM REPLAYGAIN_TRACK_PEAK 0.998657
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Two: Part/II"
    PERFORMER "Band feat. Guest"
    SONGWRITER "Writer"
    INDEX 00 00:01:00
    INDEX 01 00:01:37
  TRACK 03 AUDIO
    TITLE "Three"
    ISRC USABC2000001
    INDEX 01 00:02:74
'''


def test_parse_times_and_fields():
    assert C.parse_time("06:29:28") == (6 * 60 + 29) * 75 + 28
    assert C.frames_to_samples(75, 44100) == 44100 and C.frames_to_samples(1, 44100) == 588
    assert C.frames_to_samples(1, 96000) == 1280
    with pytest.raises(C.CueError):
        C.parse_time("01:60:00")
    s = C.parse_cue(SHEET.replace("\n", "\r\n"))
    assert s["files"] == ["Band - Album.wav"]
    assert s["album"] == {"genre": "Industrial", "date": "2020-10-30", "disc": 1, "disctotal": 1,
                          "replaygain_album_gain": "-8.00 dB", "performer": "Band", "title": "Album"}
    t1, t2, t3 = s["tracks"]
    assert t2["start"] == 1 * 75 + 37 and t2["performer"] == "Band feat. Guest" and t2["songwriter"] == "Writer"
    assert t3["isrc"] == "USABC2000001" and t1["replaygain_track_peak"] == "0.998657"


def test_track_in_second_file_and_data_tracks():
    s = C.parse_cue('FILE "a.flac" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n TRACK 02 AUDIO\n  INDEX 00 00:10:00\n'
                    'FILE "b.flac" WAVE\n  INDEX 01 00:00:00\n TRACK 03 MODE1/2352\n  INDEX 01 00:20:00\n')
    assert [(t["number"], t["file"]) for t in s["tracks"]] == [(1, 0), (2, 1)]


def make_audio(path, seconds, rate=44100, codec="flac", extra=()):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=d={seconds}:r={rate}:a=0.3",
                    "-ac", "2", *extra, "-c:a", codec, str(path)], check=True)


def pcm(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-c:a", "pcm_s32le", "-f", "s32le", "-"],
                          check=True, capture_output=True).stdout


@needs_ffmpeg
@pytest.mark.parametrize("codec,extra,bits", [("pcm_s16le", (), 16), ("flac", ("-sample_fmt", "s32", "-bits_per_raw_sample", "24"), 24)])
def test_split_is_sample_exact(tmp_path, codec, extra, bits):
    from mediafile import MediaFile
    album = tmp_path / "lib" / "Band - Album"
    album.mkdir(parents=True)
    # the cue names a .wav; the image may have been compressed to .flac since
    image = album / ("Band - Album.wav" if codec.startswith("pcm") else "Band - Album.flac")
    make_audio(image, 4, codec=codec, extra=extra)
    (album / "Band - Album.cue").write_text(SHEET)
    before = pcm(image)

    registry = {}
    res = C.split_all(str(tmp_path / "lib"), R.load(None)["cue"], str(tmp_path / "archive"), log=lambda *_: None, registry=registry)
    assert res == {"split": ["Band - Album"], "failed": {}}
    assert list(registry) == [str(album)]
    C.save_registry(str(tmp_path / "state"), {**registry, "/gone/folder": "2026-01-01"})
    assert list(C.load_registry(str(tmp_path / "state"))) == [str(album)]
    names = sorted(os.listdir(album))
    assert names == ["01 - One.flac", "02 - Two- Part-II.flac", "03 - Three.flac"]
    assert b"".join(pcm(album / n) for n in names) == before
    starts = [0, (1 * 75 + 37) * 588, (2 * 75 + 74) * 588]
    lengths = [len(pcm(album / n)) // 8 for n in names]
    assert lengths[:2] == [starts[1] - starts[0], starts[2] - starts[1]]

    two = MediaFile(str(album / names[1]))
    assert (two.title, two.artist, two.albumartist, two.album) == ("Two: Part/II", "Band feat. Guest", "Band", "Album")
    assert (two.track, two.tracktotal, two.disc, two.year, two.month, two.genre) == (2, 3, 1, 2020, 10, "Industrial")
    assert two.composer == "Writer" and two.bitdepth == bits
    one = MediaFile(str(album / names[0]))
    assert one.rg_track_gain == pytest.approx(-7.91) and one.rg_album_gain == pytest.approx(-8.0)
    assert MediaFile(str(album / names[2])).isrc == "USABC2000001"
    import datetime as dt
    day = dt.date.today().isoformat()
    assert sorted(os.listdir(tmp_path / "archive" / day / "Band - Album")) == sorted([image.name, "Band - Album.cue"])


@needs_ffmpeg
def test_embedded_cuesheet_and_delete(tmp_path):
    from mutagen.flac import FLAC
    image = tmp_path / "Album.flac"
    make_audio(image, 3)
    f = FLAC(str(image)); f["CUESHEET"] = SHEET; f.save()
    found = C.find_images(str(tmp_path))
    assert len(found) == 1 and found[0]["cue"] is None
    cfg = dict(R.load(None)["cue"], originals="delete")
    C.split_all(str(tmp_path), cfg, None, log=lambda *_: None)
    assert sorted(os.listdir(tmp_path)) == ["01 - One.flac", "02 - Two- Part-II.flac", "03 - Three.flac"]


def test_per_track_cue_sheets_are_left_alone(tmp_path):
    for n in ("01 One.flac", "02 Two.flac"):
        (tmp_path / n).write_bytes(b"")
    (tmp_path / "album.cue").write_text('FILE "01 One.flac" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
                                        'FILE "02 Two.flac" WAVE\n TRACK 02 AUDIO\n  INDEX 01 00:00:00\n')
    assert C.find_images(str(tmp_path)) == []


def test_missing_image_is_not_an_image(tmp_path):
    (tmp_path / "x.cue").write_text(SHEET)
    (tmp_path / "other.flac").write_bytes(b"")
    (tmp_path / "another.flac").write_bytes(b"")
    assert C.find_images(str(tmp_path)) == []


@needs_ffmpeg
def test_failed_verification_keeps_the_image(tmp_path, monkeypatch):
    image = tmp_path / "Band - Album.flac"
    make_audio(image, 4)
    (tmp_path / "Band - Album.cue").write_text(SHEET)
    calls = iter(["a", "b"])
    monkeypatch.setattr(C, "_pcm_md5", lambda *a, **k: next(calls))
    res = C.split_all(str(tmp_path), R.load(None)["cue"], str(tmp_path / "archive"), log=lambda *_: None)
    assert "Band - Album" not in res["split"] and "." in res["failed"]
    assert sorted(os.listdir(tmp_path)) == ["Band - Album.cue", "Band - Album.flac"]


def test_purge_archive_only_removes_old_dated_folders(tmp_path):
    import datetime as dt
    today = dt.date(2026, 12, 31)
    for name in ("2026-11-30", "2026-12-01", "2026-12-31", "not-a-date", "2026-13-45"):
        (tmp_path / name / "Album").mkdir(parents=True)
        (tmp_path / name / "Album" / "image.flac").write_bytes(b"x")
    (tmp_path / "2026-01-01").write_text("a file, not a folder")
    removed = C.purge_archive(str(tmp_path), 30, today=today, log=lambda *_: None)
    assert removed == ["2026-11-30"]
    assert sorted(os.listdir(tmp_path)) == ["2026-01-01", "2026-12-01", "2026-12-31", "2026-13-45", "not-a-date"]
    assert C.purge_archive(str(tmp_path), None, today=today) == []
    assert C.purge_archive(str(tmp_path / "missing"), 30, today=today) == []


def test_rules_validate_cue_options():
    assert R.load(None)["cue"]["split"] is True
    with pytest.raises(R.RulesError):
        R.Rules(dict(R.load(None).cfg, cue={"split": True, "name_template": "x", "originals": "keep", "archive_dir": None, "archive_days": None}))
    for bad in ("3", -1, True):
        with pytest.raises(R.RulesError):
            R.Rules(dict(R.load(None).cfg, cue=dict(R.load(None)["cue"], length_tolerance=bad)))
    for bad in (0, -5, "30", True, 1.5):
        with pytest.raises(R.RulesError):
            R.Rules(dict(R.load(None).cfg, cue=dict(R.load(None)["cue"], archive_days=bad)))
    assert R.Rules(dict(R.load(None).cfg, cue=dict(R.load(None)["cue"], archive_days=30)))["cue"]["archive_days"] == 30


def test_run_flags_files_that_clash_with_the_library(tmp_path, monkeypatch, capsys):
    """A new rip whose file names are already taken in the library is flagged for review, not just logged."""
    import json
    from music_tagger import cli, plan as P, scan as S
    lib, inc = tmp_path / "lib", tmp_path / "inc"
    (lib / "Band/Album").mkdir(parents=True); (inc / "rip").mkdir(parents=True)
    (lib / "Band/Album/01 One.flac").write_bytes(b"old")
    (inc / "rip/01 - One.flac").write_bytes(b"new")
    monkeypatch.setattr(S, "scan", lambda root, out, *a, **k: open(out, "w").write("{}\n"))
    def fake_plan(rules, scan_path, root, dest, cue_dirs=()):
        if dest is None:
            return {"root": root, "albums": [], "summary": {}}
        src = os.path.join(root, "rip/01 - One.flac")
        return {"root": root, "summary": {}, "albums": [{"dir": "rip", "auto": True, "flags": [], "confidence": "high",
                "new_dir": str(lib / "Band/Album"), "files": [{"path": src, "new_path": str(lib / "Band/Album/01 One.flac"), "changes": {}}]}]}
    monkeypatch.setattr(P, "plan", fake_plan)
    monkeypatch.setattr("music_tagger.report.write_report", lambda *a, **k: None)
    monkeypatch.setattr("music_tagger.apply.apply_plan", lambda *a, **k: {"errors": 1})
    cli.main(["run", str(lib), "--incoming", str(inc), "--apply", "--state", str(tmp_path / "state"), "--no-lastfm", "--no-fingerprint"])
    review = json.load(open(tmp_path / "state/review.json"))
    assert len(review) == 1 and "already has a file with the same name" in review[0]["why"][0]
    assert "needs_review: 1" in capsys.readouterr().out


def test_run_flags_unreadable_files_and_keeps_going(tmp_path, monkeypatch, capsys):
    """A zero-filled or truncated file sends its album to review; the other albums are still processed."""
    import json
    from music_tagger import cli, plan as P, scan as S
    lib, inc = tmp_path / "lib", tmp_path / "inc"
    lib.mkdir(); (inc / "bad").mkdir(parents=True); (inc / "good").mkdir()
    (inc / "bad/01 - One.flac").write_bytes(b"\0" * 4096)
    (inc / "good/01 - One.flac").write_bytes(b"x")
    class FakeScanner:
        def __init__(self, *a): pass
        def scan_album(self, root, folder, files, release_id=None):
            if folder.endswith("bad"):
                raise S.UnreadableFiles([("01 - One.flac", ValueError("not a valid FLAC file"))])
            return {"dir": os.path.relpath(folder, root), "files": [], "candidates": [], "error": None}
    monkeypatch.setattr(S, "Scanner", FakeScanner)
    planned = []
    def fake_plan(rules, scan_path, root, dest, cue_dirs=()):
        planned.extend(json.loads(l)["dir"] for l in open(scan_path))
        return {"root": root, "albums": [], "summary": {}}
    monkeypatch.setattr(P, "plan", fake_plan)
    monkeypatch.setattr("music_tagger.report.write_report", lambda *a, **k: None)
    cli.main(["run", str(lib), "--incoming", str(inc), "--state", str(tmp_path / "state"), "--no-lastfm", "--no-fingerprint"])
    assert planned == ["good"]
    review = json.load(open(tmp_path / "state/review.json"))
    assert [r["folder"] for r in review] == [str(inc / "bad")]
    assert "can't be read as audio (01 - One.flac)" in review[0]["why"][0]
    assert "needs_review: 1" in capsys.readouterr().out


def test_scan_album_reports_unreadable_files(tmp_path):
    pytest.importorskip("beets")
    from music_tagger import scan as S
    (tmp_path / "01 - One.flac").write_bytes(b"\0" * 4096)
    with pytest.raises(S.UnreadableFiles, match=r"1 file\(s\) can't be read as audio \(01 - One.flac\)"):
        S.Scanner.scan_album(None, str(tmp_path.parent), str(tmp_path), [str(tmp_path / "01 - One.flac")])
