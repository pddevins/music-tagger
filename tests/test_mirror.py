"""mirror: convert, copy, update, delete, playlists, import lists. Needs ffmpeg with libmp3lame."""
import io
import os
import shutil
import subprocess

import pytest

from music_tagger import rules as R
from music_tagger.mirror import mirror

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def make(path, fmt, title, art=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:a", "flac"] if fmt == "flac" else ["-c:a", "libmp3lame", "-q:a", "9"]
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", *codec,
                    "-metadata", f"title={title}", "-metadata", "artist=Band", "-metadata", "album=Album", str(path)], check=True)
    if art:
        from mediafile import Image, ImageType, MediaFile
        from PIL import Image as P
        buf = io.BytesIO(); P.new("RGB", (1400, 1400), (10, 90, 200)).save(buf, "JPEG", progressive=True)
        mf = MediaFile(str(path)); mf.images = [Image(buf.getvalue(), type=ImageType.front)]; mf.comp = True; mf.save()


def test_mirror_end_to_end(tmp_path):
    from mediafile import MediaFile
    from PIL import Image as P
    src, dst, state = tmp_path / "src", tmp_path / "dst", tmp_path / "state"
    make(src / "Band/Album/01 One.flac", "flac", "One")
    make(src / "Band/Album/02 Two.mp3", "mp3", "Two")
    (src / "Playlists").mkdir()
    (src / "Playlists/Mix.m3u8").write_text("#EXTM3U\n../Band/Album/01 One.flac\n../Band/Album/02 Two.mp3\n")
    (src / "_Incoming").mkdir(); make(src / "_Incoming/rip.flac", "flac", "Rip", art=False)
    cfg = R.load(None)["mirror"]

    s = mirror(str(src), str(dst), cfg, str(state), log=lambda *_: None)
    assert (s["converted"], s["copied"], s["errors"]) == (1, 1, 0)
    one = dst / "Band/Album/01 One.mp3"
    mf = MediaFile(str(one))
    assert (mf.title, mf.artist, mf.album, mf.comp) == ("One", "Band", "Album", True)
    from mutagen.id3 import ID3
    assert ID3(str(one)).version[1] == 3
    art = P.open(io.BytesIO(mf.images[0].data))
    assert max(art.size) == 600 and not art.info.get("progressive")
    assert max(P.open(io.BytesIO(MediaFile(str(dst / "Band/Album/02 Two.mp3")).images[0].data)).size) == 600
    assert (dst / "Playlists/Mix.m3u8").read_text().splitlines()[1] == "../Band/Album/01 One.mp3"
    assert not (dst / "_Incoming").exists()
    lists = os.listdir(dst / "_Import lists")
    assert len(lists) == 1 and "(2 songs)" in lists[0]

    s = mirror(str(src), str(dst), cfg, str(state), log=lambda *_: None)
    assert (s["converted"], s["copied"], s["unchanged"]) == (0, 0, 2)

    mf = MediaFile(str(src / "Band/Album/01 One.flac")); mf.title = "One (retagged)"; mf.save()
    (src / "Band/Album/02 Two.mp3").unlink()
    (dst / "notes.txt").write_text("mine")
    s = mirror(str(src), str(dst), cfg, str(state), log=lambda *_: None)
    assert s["converted"] == 1 and s["removed"] == 1 and s["not_managed"] == 1
    assert MediaFile(str(one)).title == "One (retagged)"
    assert not (dst / "Band/Album/02 Two.mp3").exists() and (dst / "notes.txt").exists()
