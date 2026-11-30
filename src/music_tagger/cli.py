"""music-tagger command line.

  music-tagger scan    LIBRARY            read tags + find MusicBrainz matches (read-only)
  music-tagger plan    SCAN.jsonl         apply the user's rules, write plan.json + report (read-only)
  music-tagger apply   PLAN.json --yes    write tags, embed art, organize files (logs an undo file)
  music-tagger undo    UNDO.jsonl --yes   put tags and paths back from an undo log
  music-tagger run     LIBRARY            nightly mode: only new or changed albums, optional auto-apply
  music-tagger mirror  SOURCE DEST        keep a converted copy (e.g. MP3 V0 for an iPod) in sync
  music-tagger split-cue FOLDER           split whole-album images (one file + .cue) into tracks
  music-tagger serve   LIBRARY            review page: pick a release for albums that need review
  music-tagger notify  --ntfy URL         send review items to ntfy, with buttons for simple picks
  music-tagger choose  FOLDER             file one album as a release you pick (what the page runs)
  music-tagger check-rules [RULES]        validate a rules file and print the effective settings
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import rules as rules_mod


def _rules(path):
    try:
        return rules_mod.load(path)
    except rules_mod.RulesError as e:
        sys.exit(f"rules file problem: {e}")


def cmd_scan(a):
    from .scan import scan
    r = _rules(a.rules)
    n = scan(a.library, a.out, a.state, a.only or None, not a.no_fingerprint, not a.no_lastfm, r["album_overrides"])
    print(f"scanned {n} album(s) into {a.out}")


def cmd_plan(a):
    from .plan import plan
    from .report import write_report
    r = _rules(a.rules)
    p = plan(r, a.scan, a.library, a.dest)
    json.dump(p, open(a.out, "w"), indent=1)
    report = write_report(p, a.report or os.path.join(os.path.dirname(os.path.abspath(a.out)), "report"))
    print(json.dumps(p["summary"], indent=2))
    print(f"plan: {a.out}\nreport: {report}")


def cmd_apply(a):
    from .apply import apply_plan
    if not a.yes:
        sys.exit("apply changes files. Review the report first, back up the library, then re-run with --yes.")
    r = _rules(a.rules)
    p = json.load(open(a.plan))
    log = a.undo_log or os.path.join(os.path.dirname(os.path.abspath(a.plan)), f"undo-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    stats = apply_plan(p, r, log, set(a.only) if a.only else None, a.auto_only)
    print(json.dumps(stats, indent=2))
    print(f"undo log: {log}")
    for line in moved_override_keys(p, r):
        print(line)
    sys.exit(1 if stats["errors"] else 0)


def moved_override_keys(plan: dict, rules) -> list[str]:
    """album_overrides are keyed by folder; after organizing, tell the user the new keys."""
    out = []
    for al in plan["albums"]:
        if al["dir"] in rules["album_overrides"] and al.get("new_dir"):
            new_key = os.path.relpath(al["new_dir"], plan["root"])
            if new_key != al["dir"]:
                out.append(f"album_overrides: rename key '{al['dir']}' to '{new_key}' in your rules file")
    return out


def cmd_undo(a):
    from .apply import undo
    if not a.yes:
        sys.exit("undo changes files back. Re-run with --yes.")
    stats = undo(a.log, _rules(a.rules))
    print(json.dumps(stats, indent=2))
    sys.exit(1 if stats["errors"] else 0)


def cmd_run(a):
    """Nightly: scan albums that are new or changed since the last run, plan them, and (with --apply)
    apply the ones that are confident and need no review. Prints `needs_review: N` for notifications."""
    from .choices import state_lock
    os.makedirs(a.state, exist_ok=True)
    with state_lock(a.state):
        _run(a)


def _audio_in(folder):
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    return [os.path.join(folder, f) for f in names if os.path.isfile(os.path.join(folder, f))
            and os.path.splitext(f)[1].lower() in (".flac", ".mp3", ".m4a", ".ogg", ".opus")]


def _run(a):
    from .apply import apply_plan
    from .choices import (INCOMING, is_chosen, load_choices, load_pending, review_item, save_choices,
                          save_pending, with_choices)
    from .plan import plan
    from .report import write_report
    from .scan import album_dirs, album_signature, scan
    r = _rules(a.rules)
    sig_path = os.path.join(a.state, "signatures.json")
    sigs = json.load(open(sig_path)) if os.path.exists(sig_path) else {}
    run_dir = base = os.path.join(a.state, "runs", time.strftime("%Y%m%d-%H%M%S"))
    n = 2
    while os.path.exists(run_dir):  # two runs in the same second
        run_dir, n = f"{base}-{n}", n + 1
    os.makedirs(run_dir)
    review, applied, scanned = [], {}, set()
    choices, pending = load_choices(a.state), load_pending(a.state)

    def lib_key(target):
        return os.path.relpath(target, a.library) if os.path.abspath(target).startswith(os.path.abspath(a.library) + os.sep) else None

    def flag(key, folder, why, kind, rec=None, al=None):
        review.append(review_item(key, folder, why, kind, rec, al, r["matching"], pending.get(key)))

    def process(root, dest, key_prefix):
        rr = with_choices(r, choices, key_prefix)
        failed = {}
        if rr["cue"]["split"]:
            from .cue import split_all
            failed = split_all(root, rr["cue"], _archive_dir(rr, a.state), registry=cue_registry)["failed"]
            for rel, why in failed.items():
                scanned.add(key_prefix + rel)
                flag(key_prefix + rel, os.path.join(root, rel), [why], "cue")
        todo = []
        for folder, files in album_dirs(root):
            rel = os.path.relpath(folder, root)
            if rel not in failed and sigs.get(key_prefix + rel) != album_signature(files):
                todo.append(rel)
                scanned.add(key_prefix + rel)
        if not todo:
            return
        scan_path = os.path.join(run_dir, f"scan-{key_prefix.strip(':') or 'library'}.jsonl")
        unreadable = {}
        scan(root, scan_path, a.state, todo, not a.no_fingerprint, not a.no_lastfm, rr["album_overrides"], failed=unreadable)
        for rel, why in unreadable.items():
            flag(key_prefix + rel, os.path.join(root, rel), [why], "unreadable")
        if not os.path.exists(scan_path):
            return
        recs = {}
        for line in open(scan_path):
            rec = json.loads(line)
            recs[rec.get("dir")] = rec
        root_abs = os.path.abspath(root)
        cue_dirs = {os.path.relpath(k, root_abs) for k in cue_registry if k.startswith(root_abs + os.sep)}
        p = plan(rr, scan_path, root, dest, cue_dirs)
        for al in p["albums"]:  # the user already picked how to file these
            if is_chosen(choices.get(key_prefix + al["dir"]), al):
                al["auto"] = True
                al["notes"].append("filed as you chose on the review page")
        name = key_prefix.strip(":") or "library"
        json.dump(p, open(os.path.join(run_dir, f"plan-{name}.json"), "w"), indent=1)
        write_report(p, os.path.join(run_dir, f"report-{name}"))
        if a.apply:
            stats = apply_plan(p, rr, os.path.join(a.state, "undo.jsonl"), auto_only=True)
            applied[name] = stats
        for al in p["albums"]:
            key = key_prefix + al["dir"]
            folder = os.path.join(root, al["dir"])
            done = a.apply and al["auto"]
            choice = choices.get(key) or {}
            left = choice.get("action") == "leave" and choice.get("signature") == album_signature(_audio_in(folder) or [folder])
            if not done and not left and (al["flags"] or not al["auto"]):
                kind = "lookup" if al.get("lookup_failed") else "release" if recs.get(al["dir"], {}).get("candidates") else "other"
                flag(key, folder, al["flags"] or [al.get("review_reason") or f"{al['confidence']} confidence"], kind,
                     recs.get(al["dir"]), al)
            if done:
                stuck = [f for f in al["files"] if f["new_path"] != f["path"] and os.path.exists(f["path"])
                         and os.path.exists(f["new_path"]) and rr["files"]["mode"] == "move"]
                if not stuck:
                    cue_registry.pop(os.path.join(root_abs, al["dir"]), None)
                    new_key = lib_key(al["new_dir"]) if al.get("new_dir") else None
                    if key in choices and new_key and new_key != key:  # the choice moves with the album
                        choices[new_key] = choices.pop(key)
                if stuck:
                    flag(key, folder, [
                        f"{len(stuck)} file(s) not filed because the library already has a file with the same name, "
                        f"e.g. {os.path.relpath(stuck[0]['new_path'], dest or root)}: keep one copy and delete the other"], "clash")
            # Remember the album only once it's settled. A failed lookup is retried, and a new rip that
            # wasn't filed stays on the list (and in the notification) until it is or you leave it.
            if al.get("lookup_failed") or (dest is not None and not done and not left):
                continue
            target = al["new_dir"] if done else folder
            audio = _audio_in(target)
            if audio:
                sigs[lib_key(target) or key] = album_signature(audio)

    from .cue import load_registry, save_registry
    cue_registry = load_registry(a.state)
    purged = []
    if r["cue"]["originals"] == "archive":
        from .cue import purge_archive
        purged = purge_archive(_archive_dir(r, a.state), r["cue"]["archive_days"])
    if a.incoming and os.path.isdir(a.incoming):
        process(a.incoming, a.library, INCOMING)
    process(a.library, None, "")
    json.dump(sigs, open(sig_path, "w"), indent=1)
    save_registry(a.state, cue_registry)
    # pending.json: everything still waiting for a decision, including albums listed on earlier nights
    for key in scanned:
        pending.pop(key, None)
    pending.update({item["key"]: item for item in review})
    for key in [k for k, v in pending.items() if not os.path.isdir(v["folder"])]:
        del pending[key]
    for key in [k for k, c in choices.items() if c.get("action") == "leave" and k not in pending
                and not os.path.isdir(os.path.join(a.incoming or "", k[len(INCOMING):]) if k.startswith(INCOMING)
                                      else os.path.join(a.library, k))]:
        del choices[key]
    save_pending(a.state, pending)
    save_choices(a.state, choices)
    json.dump(review, open(os.path.join(a.state, "review.json"), "w"), indent=1)
    print(json.dumps({"applied": applied, "needs_review": len(review), "cue_archive_purged": purged}, indent=2))
    for item in review:
        print(f"review: {item['folder']}: {'; '.join(item['why'])}")
    print(f"needs_review: {len(review)}")
    print(f"details: {run_dir}")


def cmd_choose(a):
    """File one album the way the user picked (a MusicBrainz release, or its own tags), or leave it
    off the review list. The review page and notification buttons run this; it works by hand too."""
    from .choices import state_lock
    os.makedirs(a.state, exist_ok=True)
    with state_lock(a.state):
        res = choose_album(a)
    print(res["message"], file=sys.stderr)
    print(json.dumps(res))  # last line: the review page reads it
    sys.exit(0 if res["ok"] else 1)


def choose_album(a) -> dict:
    from .apply import apply_plan
    from .choices import load_choices, load_pending, locate, save_choices, save_pending, with_choices
    from .cue import load_registry, save_registry
    from .plan import plan
    from .scan import album_signature, scan
    r = _rules(a.rules)
    try:
        key, root, dest, rel = locate(a.folder, a.library, a.incoming)
    except ValueError as e:
        return {"ok": False, "message": str(e)}
    folder = os.path.join(root, rel)
    if not os.path.isdir(folder):
        return {"ok": False, "message": f"{folder} isn't there (it may have been filed or moved already)"}
    choices, pending = load_choices(a.state), load_pending(a.state)
    if a.leave:
        choices[key] = {"action": "leave", "signature": album_signature(_audio_in(folder) or [folder]),
                        "at": time.strftime("%Y-%m-%d %H:%M")}
        pending.pop(key, None)
        save_choices(a.state, choices); save_pending(a.state, pending)
        return {"ok": True, "message": f"Left {rel} alone: it won't be listed for review until it changes", "key": key}
    choice = ({"action": "release", "release_id": a.release, "label": a.label or a.release} if a.release
              else {"action": "keep_tags", "label": "your own tags"})
    choice["at"] = time.strftime("%Y-%m-%d %H:%M")
    choices[key] = choice
    save_choices(a.state, choices)  # kept even if filing fails now, so the nightly run files it later
    rr = with_choices(r, choices, key[:len(key) - len(rel)])
    run_dir = os.path.join(a.state, "runs", time.strftime("%Y%m%d-%H%M%S") + "-choose")
    os.makedirs(run_dir, exist_ok=True)
    scan_path = os.path.join(run_dir, "scan.jsonl")
    failed = {}
    scan(root, scan_path, a.state, [rel], not a.no_fingerprint, not a.no_lastfm, rr["album_overrides"], failed=failed)
    if failed:
        return {"ok": False, "message": failed[rel], "key": key}
    if not os.path.exists(scan_path):
        return {"ok": False, "message": f"{rel} has no music files to file", "key": key}
    registry = load_registry(a.state)
    root_abs = os.path.abspath(root)
    cue_dirs = {os.path.relpath(k, root_abs) for k in registry if k.startswith(root_abs + os.sep)}
    p = plan(rr, scan_path, root, dest, cue_dirs)
    json.dump(p, open(os.path.join(run_dir, "plan.json"), "w"), indent=1)
    al = next((x for x in p["albums"] if x["dir"] == rel), None)
    if al is None:
        return {"ok": False, "message": f"{rel} is skipped by your rules (album_overrides: skip)", "key": key}
    if al.get("lookup_failed"):
        return {"ok": False, "message": f"{al['flags'][0]}. Your choice is saved, so the nightly run files it", "key": key}
    if choice["action"] == "release" and al["release_id"] != a.release:
        why = (f"your rules file pins {rel} to release {al['release_id']}" if r.override(rel).get("musicbrainz_release")
               else f"MusicBrainz didn't return release {a.release} for these files")
        return {"ok": False, "message": f"Not filed: {why}", "key": key}
    stats = apply_plan(p, rr, os.path.join(a.state, "undo.jsonl"), only_dirs={rel})
    if stats["errors"]:
        return {"ok": False, "message": f"{stats['errors']} file(s) couldn't be filed (a file with the same name may "
                                        f"already be in the library). Details are in {run_dir}", "key": key}
    new_dir = al.get("new_dir") or folder
    new_key = (os.path.relpath(new_dir, a.library)
               if os.path.abspath(new_dir).startswith(os.path.abspath(a.library) + os.sep) else key)
    choices.pop(key, None)
    choices[new_key] = choice
    pending.pop(key, None)
    registry.pop(os.path.join(root_abs, rel), None)
    sig_path = os.path.join(a.state, "signatures.json")
    sigs = json.load(open(sig_path)) if os.path.exists(sig_path) else {}
    sigs.pop(key, None)
    if _audio_in(new_dir):
        sigs[new_key] = album_signature(_audio_in(new_dir))
    json.dump(sigs, open(sig_path, "w"), indent=1)
    save_choices(a.state, choices); save_pending(a.state, pending); save_registry(a.state, registry)
    what = al["match"] if choice["action"] == "release" else "your own tags"
    return {"ok": True, "key": key, "new_key": new_key, "filed_to": new_dir, "tracks": len(al["files"]),
            "message": f"Filed {al.get('albumartist') or ''} - {al.get('album') or rel} as {what} "
                       f"({choice['label']}), {len(al['files'])} track{'s' if len(al['files']) != 1 else ''}"}


def cmd_serve(a):
    from .serve import serve
    serve(a)


def cmd_notify(a):
    from .notify import notify_review
    n = notify_review(a.state, a.ntfy, a.review_url)
    print(f"sent {n} notification(s)")


def _archive_dir(r, state):
    return r["cue"]["archive_dir"] or os.path.join(state, "cue-originals")


def cmd_split_cue(a):
    from .cue import split_all
    r = _rules(a.rules)
    cfg = dict(r["cue"])
    if a.delete_originals:
        cfg["originals"] = "delete"
    from .cue import load_registry, save_registry
    registry = load_registry(a.state)
    res = split_all(a.folder, cfg, _archive_dir(r, a.state), dry_run=a.dry_run, skip=(), registry=registry)
    if not a.dry_run:
        save_registry(a.state, registry)
        print(json.dumps(res, indent=2))
    sys.exit(1 if res["failed"] else 0)


def cmd_mirror(a):
    from .mirror import mirror
    r = _rules(a.rules)
    stats = mirror(a.source, a.dest, r["mirror"], a.state)
    print(json.dumps(stats, indent=2))
    if stats.get("import_list"):
        print(f"import list: {stats['import_list']}")
    sys.exit(1 if stats["errors"] else 0)


def cmd_check(a):
    r = _rules(a.rules)
    print(json.dumps(r.cfg, indent=2, default=str))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="music-tagger", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--rules", help="rules file (YAML or JSON); defaults apply for anything left out")
    netopts = argparse.ArgumentParser(add_help=False)
    netopts.add_argument("--no-fingerprint", action="store_true", help="skip AcoustID audio fingerprints")
    netopts.add_argument("--no-lastfm", action="store_true", help="skip Last.fm genre lookups")
    netopts.add_argument("--state", default=os.path.expanduser("~/.local/state/music-tagger"), help="working/state directory")

    s = sub.add_parser("scan", parents=[common, netopts], help="read-only MusicBrainz scan")
    s.add_argument("library"); s.add_argument("--out", default="scan.jsonl")
    s.add_argument("--only", nargs="*", help="only these album folders (relative to LIBRARY)")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("plan", parents=[common], help="dry run: proposed changes + HTML report")
    s.add_argument("scan"); s.add_argument("--library", required=True, help="the folder that was scanned")
    s.add_argument("--dest", help="organize files into this folder instead of the library itself")
    s.add_argument("--out", default="plan.json"); s.add_argument("--report", help="report folder (default: next to the plan)")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("apply", parents=[common], help="apply a reviewed plan")
    s.add_argument("plan"); s.add_argument("--yes", action="store_true")
    s.add_argument("--only", nargs="*", help="only these album folders (as listed in the plan)")
    s.add_argument("--auto-only", action="store_true", help="only albums that are confident and need no review")
    s.add_argument("--undo-log")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("undo", parents=[common], help="reverse an apply from its undo log")
    s.add_argument("log"); s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_undo)

    s = sub.add_parser("run", parents=[common, netopts], help="nightly: new/changed albums only")
    s.add_argument("library"); s.add_argument("--incoming", help="folder of new rips to tag and file into LIBRARY")
    s.add_argument("--apply", action="store_true", help="apply confident albums automatically")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("mirror", parents=[common], help="keep a converted copy of the library in sync")
    s.add_argument("source"); s.add_argument("dest")
    s.add_argument("--state", default=os.path.expanduser("~/.local/state/music-tagger"), help="working/state directory")
    s.set_defaults(func=cmd_mirror)

    s = sub.add_parser("split-cue", parents=[common], help="split whole-album images (one file + .cue) into tracks")
    s.add_argument("folder")
    s.add_argument("--dry-run", action="store_true", help="only list the images that would be split")
    s.add_argument("--delete-originals", action="store_true", help="delete each image after a verified split instead of archiving it")
    s.add_argument("--state", default=os.path.expanduser("~/.local/state/music-tagger"), help="working/state directory")
    s.set_defaults(func=cmd_split_cue)

    s = sub.add_parser("choose", parents=[common, netopts], help="file one album as a release you pick, or leave it off the review list")
    s.add_argument("folder", help="the album folder, as a review line shows it")
    s.add_argument("--library", required=True); s.add_argument("--incoming", help="the incoming folder, if the album is in it")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--release", metavar="MBID", help="file it as this MusicBrainz release")
    g.add_argument("--keep-tags", action="store_true", help="file it with its own tags (like album_overrides: as_is)")
    g.add_argument("--leave", action="store_true", help="stop listing it for review until it changes")
    s.add_argument("--label", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_choose)

    s = sub.add_parser("serve", parents=[common, netopts], help="review page: pick a release for albums that need review")
    s.add_argument("library"); s.add_argument("--incoming", help="the incoming folder `run` uses")
    s.add_argument("--listen", default="127.0.0.1:8765", help="address:port to listen on (default 127.0.0.1:8765)")
    s.add_argument("--url", help="the page's address as your phone reaches it, for links in notifications")
    s.add_argument("--ntfy", help="ntfy topic URL: confirm each album filed from the page or a button")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("notify", help="send the last run's review items to ntfy, with buttons to pick a release")
    s.add_argument("--state", default=os.path.expanduser("~/.local/state/music-tagger"), help="working/state directory")
    s.add_argument("--ntfy", required=True, help="ntfy topic URL, e.g. https://ntfy.sh/your-topic")
    s.add_argument("--review-url", help="the review page's address (music-tagger serve --url); adds links and buttons")
    s.set_defaults(func=cmd_notify)

    s = sub.add_parser("check-rules", help="validate a rules file")
    s.add_argument("rules", nargs="?"); s.set_defaults(func=cmd_check)

    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
