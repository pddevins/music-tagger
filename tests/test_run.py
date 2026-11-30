"""run: which albums are remembered (skipped next night) and which are tried again."""
import json
import os

from music_tagger import cli, plan as P, scan as S


def _setup(tmp_path, monkeypatch, albums_for):
    lib, inc = tmp_path / "lib", tmp_path / "inc"
    for d in (lib / "Band/Old", inc / "new-rip"):
        d.mkdir(parents=True)
        (d / "01 - One.flac").write_bytes(b"x")
    monkeypatch.setattr(S, "scan", lambda root, out, *a, **k: open(out, "w").write("{}\n"))
    monkeypatch.setattr(P, "plan", lambda rules, scan_path, root, dest, cue_dirs=():
                        {"root": root, "summary": {}, "albums": albums_for(root, dest)})
    monkeypatch.setattr("music_tagger.report.write_report", lambda *a, **k: None)
    monkeypatch.setattr("music_tagger.apply.apply_plan", lambda *a, **k: {"errors": 0})
    args = ["run", str(lib), "--incoming", str(inc), "--apply", "--state", str(tmp_path / "state"), "--no-lastfm", "--no-fingerprint"]
    return lib, inc, args


def _album(d, **kw):
    return {"dir": d, "auto": False, "flags": [], "confidence": "medium", "new_dir": None, "files": [],
            "review_reason": f"medium confidence: matched {d}", **kw}


def test_unfiled_rips_and_failed_lookups_are_tried_again(tmp_path, monkeypatch, capsys):
    def albums_for(root, dest):
        if dest is not None:                    # _Incoming: a new rip that needs review
            return [_album("new-rip")]
        return [_album("Band/Old", lookup_failed=True, flags=["MusicBrainz lookup failed (couldn't connect)"])]
    lib, inc, args = _setup(tmp_path, monkeypatch, albums_for)
    cli.main(args)
    out = capsys.readouterr().out
    assert "review: " + str(inc / "new-rip") + ": medium confidence: matched new-rip" in out
    assert "MusicBrainz lookup failed" in out and "needs_review: 2" in out
    assert json.load(open(tmp_path / "state/signatures.json")) == {}
    cli.main(args)                              # so both come up again the next night
    assert "needs_review: 2" in capsys.readouterr().out


def test_library_album_in_review_is_reported_once(tmp_path, monkeypatch, capsys):
    lib, inc, args = _setup(tmp_path, monkeypatch, lambda root, dest: [] if dest is not None else [_album("Band/Old")])
    os.remove(inc / "new-rip/01 - One.flac")
    cli.main(args)
    assert "needs_review: 1" in capsys.readouterr().out
    assert list(json.load(open(tmp_path / "state/signatures.json"))) == ["Band/Old"]
    cli.main(args)
    assert "needs_review: 0" in capsys.readouterr().out
