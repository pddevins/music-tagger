"""Picking releases for albums that need review: choices, the choose command, notifications, the page."""
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from music_tagger import choices as CH, cli, notify as N, plan as P, rules as R, scan as S, serve as SV


def test_choices_act_like_overrides_but_the_rules_file_wins():
    r = R.Rules(dict(R.load(None).cfg, album_overrides={"Band/Pinned": {"musicbrainz_release": "from-rules"}}))
    ch = {"incoming:rip": {"action": "release", "release_id": "picked"}, "Band/Pinned": {"action": "release", "release_id": "x"},
          "Band/Mine": {"action": "keep_tags"}, "Band/Left": {"action": "leave", "signature": "s"}}
    inc = CH.with_choices(r, ch, "incoming:")["album_overrides"]
    assert inc["rip"] == {"musicbrainz_release": "picked"} and "Band/Mine" not in inc
    lib = CH.with_choices(r, ch, "")["album_overrides"]
    assert lib["Band/Pinned"] == {"musicbrainz_release": "from-rules"} and lib["Band/Mine"] == {"as_is": True}
    assert "rip" not in lib and "Band/Left" not in lib


def test_locate(tmp_path):
    lib, inc = tmp_path / "lib", tmp_path / "lib/_Incoming"
    (inc / "rip").mkdir(parents=True); (lib / "Band/Album").mkdir(parents=True)
    assert CH.locate(str(inc / "rip"), str(lib), str(inc)) == ("incoming:rip", str(inc), str(lib), "rip")
    assert CH.locate("incoming:rip", str(lib), str(inc))[0] == "incoming:rip"
    assert CH.locate(str(lib / "Band/Album"), str(lib), str(inc)) == ("Band/Album", str(lib), None, "Band/Album")
    assert CH.locate("Band/Album", str(lib), str(inc))[0] == "Band/Album"
    with pytest.raises(ValueError):
        CH.locate("/elsewhere/x", str(lib), str(inc))


def cand(id, year, media, mediums=1, country="US", distance=0.1229):
    return {"album_id": id, "artist": "Band", "album": "Album", "year": year, "media": media, "mediums": mediums,
            "country": country, "tracks": 2, "distance": distance, "penalties": {},
            "mapping": {"/in/1.flac": {"length": 100.0}, "/in/2.flac": {"length": 207.0}}}


REC = {"files": [{"path": "/in/1.flac", "length": 101.0}, {"path": "/in/2.flac", "length": 200.0}],
       "candidates": [cand("vinyl", 1999, '12" Vinyl', 3), cand("digital", 2016, "Digital Media"), cand("vinyl", 1999, '12" Vinyl', 3)]}


def test_summaries_and_button_labels():
    cs = CH.summarize(REC, {"release_id": "digital"}, {"partial_albums": True})
    assert [c["id"] for c in cs] == ["digital", "vinyl"]                     # the tool's pick first, no duplicates
    assert [c["label"] for c in cs] == ["2016 Digital", "1999 Vinyl x3"]
    assert (cs[0]["within_5s"], cs[0]["lengths_checked"], cs[0]["max_off"]) == (1, 2, 7.0)
    two_cds = {"files": [], "candidates": [cand("a", 2005, "CD", country="ZA"), cand("b", 2005, "CD", country="JP")]}
    assert [c["label"] for c in CH.summarize(two_cds, None, {})] == ["2005 CD ZA", "2005 CD JP"]


def test_review_item_keeps_yesterdays_button_codes():
    al = {"release_id": "digital", "albumartist": "Band", "album": "Album"}
    first = CH.review_item("incoming:rip", "/inc/rip", ["medium confidence"], "release", REC, al, {})
    assert first["title"] == "Band - Album" and len(first["nonces"]) == 2
    again = CH.review_item("incoming:rip", "/inc/rip", ["medium confidence"], "release", REC, al, {}, old=first)
    assert again["nonces"] == first["nonces"] and again["since"] == first["since"]
    plain = CH.review_item("x", "/inc/x", ["1 file(s) can't be read as audio"], "unreadable")
    assert plain["title"] == "x" and plain["nonces"] == {} and plain["candidates"] == []


def test_notification_buttons():
    item = CH.review_item("incoming:rip", "/inc/rip", ["medium confidence: matched Band - Album"], "release", REC,
                          {"release_id": "digital", "albumartist": "Band", "album": "Album"}, {})
    bad = CH.review_item("incoming:bad", "/inc/bad", ["1 file(s) can't be read as audio"], "unreadable")
    m = N.messages([item, bad], "https://music.example:8443/", "TOKEN")
    assert m[0]["title"] == "Music needs review: Band - Album"
    assert m[0]["click"] == "https://music.example:8443/?t=TOKEN#incoming%3Arip"
    labels = [a["label"] for a in m[0]["actions"]]
    assert labels == ["File: 2016 Digital", "File: 1999 Vinyl x3", "Review"]
    assert m[0]["actions"][0]["url"].startswith("https://music.example:8443/act/") and m[0]["actions"][0]["method"] == "POST"
    assert [a["label"] for a in m[1]["actions"]] == ["Review"]
    assert "actions" not in N.messages([item], None, None)[0]                 # no review page: text only
    many = N.messages([bad] * 7, "https://x", "T")
    assert len(many) == 1 and many[0]["title"] == "Music needs review: 7 albums" and many[0]["actions"][0]["action"] == "view"


def _fake_pipeline(monkeypatch, release_id="digital", errors=0):
    def fake_scan(root, out, state, only, *a, overrides=None, failed=None, **k):
        rel = only[0]
        open(out, "w").write(json.dumps({"dir": rel, "files": [], "candidates": []}) + "\n")
    monkeypatch.setattr(S, "scan", fake_scan)
    def fake_plan(rules, scan_path, root, dest, cue_dirs=()):
        rel = json.loads(open(scan_path).readline())["dir"]
        pinned = rules.override(rel).get("musicbrainz_release")
        return {"root": dest or root, "summary": {}, "albums": [{
            "dir": rel, "auto": False, "flags": [], "confidence": "medium", "notes": [],
            "files": [{"path": os.path.join(root, rel, "01.flac"), "new_path": os.path.join(dest or root, "Band/Album/01 One.flac"),
                       "changes": {}}],
            "release_id": pinned or release_id, "match": "Band - Album (2016)", "albumartist": "Band", "album": "Album",
            "new_dir": os.path.join(dest or root, "Band/Album")}]}
    monkeypatch.setattr(P, "plan", fake_plan)
    applied = []
    def fake_apply(p, rules, log, only_dirs=None, auto_only=False, log_fn=None):
        for al in p["albums"]:
            if (only_dirs and al["dir"] in only_dirs) or (auto_only and al["auto"]):
                applied.append(al["dir"])
                os.makedirs(al["new_dir"], exist_ok=True)
                for f in al["files"]:
                    os.rename(f["path"], f["new_path"])
        return {"errors": errors}
    monkeypatch.setattr("music_tagger.apply.apply_plan", fake_apply)
    monkeypatch.setattr("music_tagger.report.write_report", lambda *a, **k: None)
    return applied


def _dirs(tmp_path):
    lib, inc, state = tmp_path / "lib", tmp_path / "inc", tmp_path / "state"
    (inc / "rip").mkdir(parents=True); lib.mkdir()
    (inc / "rip/01.flac").write_text("x")
    return lib, inc, state


def _choose(lib, inc, state, *args):
    return ["choose", str(inc / "rip"), "--library", str(lib), "--incoming", str(inc), "--state", str(state),
            "--no-fingerprint", "--no-lastfm", *args]


def test_choose_files_the_album_and_moves_the_choice(tmp_path, monkeypatch, capsys):
    lib, inc, state = _dirs(tmp_path)
    applied = _fake_pipeline(monkeypatch)
    CH.save_pending(str(state), {"incoming:rip": {"key": "incoming:rip", "folder": str(inc / "rip")}})
    with pytest.raises(SystemExit) as e:
        cli.main(_choose(lib, inc, state, "--release", "digital", "--label", "2016 Digital"))
    assert e.value.code == 0 and applied == ["rip"]
    res = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert res["ok"] and res["new_key"] == "Band/Album" and "as Band - Album (2016) (2016 Digital), 1 track" in res["message"]
    assert CH.load_choices(str(state)) == {"Band/Album": {"action": "release", "release_id": "digital", "label": "2016 Digital",
                                                          "at": CH.load_choices(str(state))["Band/Album"]["at"]}}
    assert CH.load_pending(str(state)) == {}
    assert "Band/Album" in json.load(open(state / "signatures.json"))


def test_choose_refuses_when_musicbrainz_returns_another_release(tmp_path, monkeypatch, capsys):
    lib, inc, state = _dirs(tmp_path)
    applied = _fake_pipeline(monkeypatch, release_id="something-else")
    monkeypatch.setattr(P, "plan", (lambda orig: lambda *a, **k: {**orig(*a, **k), "albums": [
        {**orig(*a, **k)["albums"][0], "release_id": "something-else"}]})(P.plan))
    with pytest.raises(SystemExit) as e:
        cli.main(_choose(lib, inc, state, "--release", "digital"))
    assert e.value.code == 1 and applied == []
    assert "MusicBrainz didn't return release digital" in capsys.readouterr().out
    assert CH.load_choices(str(state))["incoming:rip"]["release_id"] == "digital"   # kept for the nightly run


def test_leave_hides_the_album_until_it_changes(tmp_path, monkeypatch, capsys):
    lib, inc, state = _dirs(tmp_path)
    _fake_pipeline(monkeypatch)
    with pytest.raises(SystemExit):
        cli.main(_choose(lib, inc, state, "--leave"))
    run = ["run", str(lib), "--incoming", str(inc), "--state", str(state), "--no-fingerprint", "--no-lastfm"]
    cli.main(run)
    assert "needs_review: 0" in capsys.readouterr().out
    (inc / "rip/02.flac").write_text("new track")
    cli.main(run)
    assert "needs_review: 1" in capsys.readouterr().out


def test_nightly_run_files_an_album_you_already_chose(tmp_path, monkeypatch, capsys):
    lib, inc, state = _dirs(tmp_path)
    applied = _fake_pipeline(monkeypatch)
    CH.save_choices(str(state), {"incoming:rip": {"action": "release", "release_id": "digital", "label": "2016 Digital"}})
    cli.main(["run", str(lib), "--incoming", str(inc), "--apply", "--state", str(state), "--no-fingerprint", "--no-lastfm"])
    assert applied == ["rip"] and "needs_review: 0" in capsys.readouterr().out
    assert list(CH.load_choices(str(state))) == ["Band/Album"]


def test_run_keeps_pending_items_and_writes_buttons(tmp_path, monkeypatch, capsys):
    lib, inc, state = _dirs(tmp_path)
    _fake_pipeline(monkeypatch)
    run = ["run", str(lib), "--incoming", str(inc), "--state", str(state), "--no-fingerprint", "--no-lastfm"]
    cli.main(run)
    pending = CH.load_pending(str(state))
    assert list(pending) == ["incoming:rip"] and pending["incoming:rip"]["title"] == "Band - Album"
    review = json.load(open(state / "review.json"))
    assert review[0]["key"] == "incoming:rip" and review[0]["why"] == ["medium confidence"]
    (inc / "rip/01.flac").unlink(); (inc / "rip").rmdir()
    cli.main(run)
    assert CH.load_pending(str(state)) == {}


@pytest.fixture
def server(tmp_path):
    state = str(tmp_path / "state")
    CH.save_pending(state, {"incoming:rip": CH.review_item(
        "incoming:rip", "/inc/rip", ["medium confidence"], "release", REC,
        {"release_id": "digital", "albumartist": "Band", "album": "Album"}, {})})
    ran = []

    class FakeJobs(SV.Jobs):
        def run(self, key, choice):
            ran.append((key, choice))
            return {"ok": True, "message": "Filed"}
    jobs = FakeJobs([], None)
    secret = CH.token(state)
    httpd = SV.ThreadingHTTPServer(("127.0.0.1", 0), SV.make_handler(state, secret, jobs))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", secret, state, ran, jobs
    httpd.shutdown()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _req(url, method="GET", data=None, headers=None):
    opener = urllib.request.build_opener(NoRedirect)
    try:
        r = opener.open(urllib.request.Request(url, data=data, method=method, headers=headers or {}), timeout=5)
        return r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers


def _wait(jobs, key):
    import time
    for _ in range(100):
        if jobs.snapshot().get(key, {}).get("state") in ("done", "failed"):
            return
        time.sleep(0.02)


def test_page_needs_the_secret(server):
    base, secret, state, ran, jobs = server
    assert _req(base + "/")[0] == 403 and _req(base + "/?t=wrong")[0] == 403
    code, _, h = _req(base + f"/?t={secret}")
    assert code == 303 and h["Location"] == "/" and "HttpOnly" in h["Set-Cookie"] and "SameSite=Lax" in h["Set-Cookie"]
    cookie = {"Cookie": f"{SV.COOKIE}={secret}"}
    code, body, _ = _req(base + "/", headers=cookie)
    assert code == 200 and "Music review" in body
    state_json = json.loads(_req(base + "/api/state", headers=cookie)[1])
    assert state_json["items"][0]["key"] == "incoming:rip" and "nonces" not in state_json["items"][0]


def test_page_buttons_queue_a_choice(server):
    base, secret, state, ran, jobs = server
    body = json.dumps({"key": "incoming:rip", "action": "release", "release_id": "vinyl"}).encode()
    cookie = {"Cookie": f"{SV.COOKIE}={secret}", "Content-Type": "application/json"}
    assert _req(base + "/api/choose", "POST", body, cookie)[0] == 403          # no header: could be another site's form
    assert _req(base + "/api/choose", "POST", body, {"X-Music-Tagger": "1"})[0] == 403   # no cookie
    assert _req(base + "/api/choose", "POST", body, {**cookie, "X-Music-Tagger": "1"})[0] == 202
    _wait(jobs, "incoming:rip")
    assert ran == [("incoming:rip", {"action": "release", "release_id": "vinyl", "label": "1999 Vinyl x3"})]


def test_notification_button_codes(server):
    base, secret, state, ran, jobs = server
    code = next(n for n, c in CH.load_pending(state)["incoming:rip"]["nonces"].items() if c["release_id"] == "digital")
    status, text, _ = _req(base + f"/act/{code}", "POST", b"")
    assert status == 202 and text == "Filing Band - Album as 2016 Digital"
    _wait(jobs, "incoming:rip")
    assert ran[0][1]["release_id"] == "digital"
    assert _req(base + "/act/not-a-code", "POST", b"")[0] == 410
