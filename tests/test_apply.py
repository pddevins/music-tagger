"""apply + undo on real (generated) audio files. Needs ffmpeg; skipped otherwise."""
import json
import shutil
import subprocess

import pytest

from music_tagger import rules as R
from music_tagger.apply import apply_plan, undo

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def make(path, fmt):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    *(["-c:a", "flac"] if fmt == "flac" else ["-c:a", "libmp3lame", "-q:a", "9"]),
                    "-metadata", "title=old title", "-metadata", "artist=old artist", str(path)], check=True)


@pytest.mark.parametrize("fmt", ["flac", "mp3"])
def test_apply_then_undo(tmp_path, fmt):
    from mediafile import MediaFile
    src = tmp_path / "lib" / "In" / f"a.{fmt}"
    make(src, fmt)
    (src.parent / "cover.jpg").write_bytes(_jpeg())
    dst = tmp_path / "lib" / "Artist" / "Album" / f"01 New.{fmt}"
    plan = {"albums": [{"dir": "In", "auto": True, "release_id": None, "new_dir": str(dst.parent), "files": [{
        "path": str(src), "new_path": str(dst),
        "changes": {"title": ["old title", "New"], "artist": ["old artist", "Artist"], "albumartist": [None, "Artist"],
                    "album": [None, "Album"], "track": [None, 1], "comp": [False, True], "genre": [None, "Rock"]}}]}]}
    r = R.load(None)
    log = tmp_path / "undo.jsonl"
    stats = apply_plan(plan, r, str(log), log=lambda *_: None)
    assert stats["errors"] == 0 and stats["moved"] == 1 and stats["art_embedded"] == 1
    mf = MediaFile(str(dst))
    assert (mf.title, mf.artist, mf.albumartist, mf.album, mf.track, mf.comp, mf.genre) == ("New", "Artist", "Artist", "Album", 1, True, "Rock")
    assert mf.images and (dst.parent / "cover.jpg").exists() and not src.parent.exists()
    if fmt == "mp3":
        from mutagen.id3 import ID3
        assert ID3(str(dst)).version[1] == 3
    stats = undo(str(log), r, log=lambda *_: None)
    assert stats["errors"] == 0 and src.exists() and not dst.exists()
    mf = MediaFile(str(src))
    assert (mf.title, mf.artist) == ("old title", "old artist") and not mf.images


def test_copy_mode_leaves_original_untouched(tmp_path):
    from mediafile import MediaFile
    src = tmp_path / "lib" / "a.flac"
    make(src, "flac")
    before = src.read_bytes()
    dst = tmp_path / "out" / "A" / "01 New.flac"
    r = R.load(None)
    r.cfg["files"]["mode"] = "copy"
    r.cfg["files"]["embed_art"] = False
    plan = {"albums": [{"dir": ".", "auto": True, "new_dir": str(dst.parent), "files": [
        {"path": str(src), "new_path": str(dst), "changes": {"title": ["old title", "New"]}}]}]}
    apply_plan(plan, r, str(tmp_path / "u.jsonl"), log=lambda *_: None)
    assert src.read_bytes() == before and MediaFile(str(dst)).title == "New"


def test_refuses_to_overwrite(tmp_path):
    src, dst = tmp_path / "a.flac", tmp_path / "b.flac"
    make(src, "flac"); make(dst, "flac")
    plan = {"albums": [{"dir": ".", "auto": True, "new_dir": str(tmp_path), "files": [
        {"path": str(src), "new_path": str(dst), "changes": {}}]}]}
    stats = apply_plan(plan, R.load(None), str(tmp_path / "u.jsonl"), log=lambda *_: None)
    assert stats["errors"] == 1 and src.exists()


def _jpeg():
    import io
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (1000, 800), (200, 30, 30)).save(buf, "JPEG"); return buf.getvalue()


def test_cover_sources_in_order(tmp_path, monkeypatch):
    from music_tagger import apply as A
    calls = []
    def fake_get(url):
        calls.append(url)
        if "release-group" in url:
            return b"RG-ART"
        raise OSError("404")
    monkeypatch.setattr(A, "_get", fake_get)
    al = {"release_id": "r1", "releasegroup_id": "g1", "albumartist": "A", "album": "B"}
    assert A.find_cover(str(tmp_path), al, {}, lambda *_: None) == b"RG-ART"
    assert calls[0].endswith("/release/r1/front-1200") and calls[1].endswith("/release-group/g1/front-1200")
    (tmp_path / "cover.jpg").write_bytes(b"FOLDER")
    assert A.find_cover(str(tmp_path), al, {}, lambda *_: None) == b"FOLDER"


def test_itunes_cover_matching(monkeypatch):
    from music_tagger import apply as A
    payload = json.dumps({"results": [
        {"artistName": "Someone Else", "collectionName": "Celtic Heart", "artworkUrl100": "https://x/other/100x100bb.jpg"},
        {"artistName": "Marcille Wallis", "collectionName": "Celtic Heart", "artworkUrl100": "https://x/right/100x100bb.jpg"},
        {"artistName": "Marcille Wallis", "collectionName": "Celtic Heart", "artworkUrl100": "https://x/dupe/100x100bb.jpg"}]}).encode()
    got = []
    def fake_get(url):
        if "itunes.apple.com/search" in url:
            return payload
        got.append(url); return b"ART"
    monkeypatch.setattr(A, "_get", fake_get)
    assert A.itunes_cover("Marcille Wallis", "Celtic Heart", lambda *_: None) == b"ART"
    assert got == ["https://x/right/1200x1200bb.jpg"]
    assert A.itunes_cover("Nobody", "Nothing", lambda *_: None) is None


def test_extras_and_artwork_folders_move_with_the_album(tmp_path):
    from music_tagger.apply import _move_extras
    src, dst = tmp_path / "in" / "rip", tmp_path / "lib" / "A" / "Album"
    (src / "Covers").mkdir(parents=True); dst.mkdir(parents=True)
    (src / "Front.jpg").write_bytes(b"j"); (src / "Covers" / "booklet.jpg").write_bytes(b"j")
    (src / "Covers" / "notes.pdf").write_bytes(b"p")
    (src / "Mixed").mkdir(); (src / "Mixed" / "bonus.flac").write_bytes(b"a"); (src / "Mixed" / "x.jpg").write_bytes(b"j")
    (src / "Empty").mkdir()
    exts = [".jpg", ".jpeg", ".png", ".gif", ".pdf", ".cue", ".log"]
    _move_extras(str(src), str(dst), exts, log=lambda *_: None)
    assert sorted(p.name for p in dst.iterdir()) == ["Covers", "Front.jpg"]
    assert sorted(p.name for p in (dst / "Covers").iterdir()) == ["booklet.jpg", "notes.pdf"]
    assert sorted(p.name for p in src.iterdir()) == ["Empty", "Mixed"]     # audio and empty folders stay
