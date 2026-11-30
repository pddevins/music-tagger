"""music-tagger command line.

  music-tagger scan    LIBRARY            read tags + find MusicBrainz matches (read-only)
  music-tagger plan    SCAN.jsonl         apply the user's rules, write plan.json + report (read-only)
  music-tagger apply   PLAN.json --yes    write tags, embed art, organize files (logs an undo file)
  music-tagger undo    UNDO.jsonl --yes   put tags and paths back from an undo log
  music-tagger run     LIBRARY            nightly mode: only new or changed albums, optional auto-apply
  music-tagger mirror  SOURCE DEST        keep a converted copy (e.g. MP3 V0 for an iPod) in sync
  music-tagger split-cue FOLDER           split whole-album images (one file + .cue) into tracks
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
    from .apply import apply_plan
    from .plan import plan
    from .report import write_report
    from .scan import album_dirs, album_signature, scan
    r = _rules(a.rules)
    os.makedirs(a.state, exist_ok=True)
    sig_path = os.path.join(a.state, "signatures.json")
    sigs = json.load(open(sig_path)) if os.path.exists(sig_path) else {}
    run_dir = base = os.path.join(a.state, "runs", time.strftime("%Y%m%d-%H%M%S"))
    n = 2
    while os.path.exists(run_dir):  # two runs in the same second
        run_dir, n = f"{base}-{n}", n + 1
    os.makedirs(run_dir)
    review, applied = [], {}

    def process(root, dest, key_prefix):
        failed = {}
        if r["cue"]["split"]:
            from .cue import split_all
            failed = split_all(root, r["cue"], _archive_dir(r, a.state), registry=cue_registry)["failed"]
            for rel, why in failed.items():
                review.append({"folder": os.path.join(root, rel), "why": [why]})
        todo = []
        for folder, files in album_dirs(root):
            key = key_prefix + os.path.relpath(folder, root)
            if os.path.relpath(folder, root) not in failed and sigs.get(key) != album_signature(files):
                todo.append(os.path.relpath(folder, root))
        if not todo:
            return
        scan_path = os.path.join(run_dir, f"scan-{key_prefix.strip(':') or 'library'}.jsonl")
        unreadable = {}
        scan(root, scan_path, a.state, todo, not a.no_fingerprint, not a.no_lastfm, r["album_overrides"], failed=unreadable)
        for rel, why in unreadable.items():
            review.append({"folder": os.path.join(root, rel), "why": [why]})
        if not os.path.exists(scan_path):
            return
        root_abs = os.path.abspath(root)
        cue_dirs = {os.path.relpath(k, root_abs) for k in cue_registry if k.startswith(root_abs + os.sep)}
        p = plan(r, scan_path, root, dest, cue_dirs)
        name = key_prefix.strip(":") or "library"
        json.dump(p, open(os.path.join(run_dir, f"plan-{name}.json"), "w"), indent=1)
        write_report(p, os.path.join(run_dir, f"report-{name}"))
        if a.apply:
            stats = apply_plan(p, r, os.path.join(a.state, "undo.jsonl"), auto_only=True)
            applied[name] = stats
        for al in p["albums"]:
            done = a.apply and al["auto"]
            if not done and (al["flags"] or not al["auto"]):
                review.append({"folder": os.path.join(root, al["dir"]), "why": al["flags"] or [
                    al.get("review_reason") or f"{al['confidence']} confidence"]})
            if done:
                stuck = [f for f in al["files"] if f["new_path"] != f["path"] and os.path.exists(f["path"])
                         and os.path.exists(f["new_path"]) and r["files"]["mode"] == "move"]
                if not stuck:
                    cue_registry.pop(os.path.join(root_abs, al["dir"]), None)
                if stuck:
                    review.append({"folder": os.path.join(root, al["dir"]), "why": [
                        f"{len(stuck)} file(s) not filed because the library already has a file with the same name, "
                        f"e.g. {os.path.relpath(stuck[0]['new_path'], dest or root)}: keep one copy and delete the other"]})
            # Remember the album only once it's settled. A failed lookup is retried, and a new rip that
            # wasn't filed stays on the list (and in the notification) until it is.
            if al.get("lookup_failed") or (dest is not None and not done):
                continue
            target = al["new_dir"] if done else os.path.join(root, al["dir"])
            files = [f for f in sorted(os.listdir(target)) if os.path.isfile(os.path.join(target, f))] if os.path.isdir(target) else []
            audio = [os.path.join(target, f) for f in files if os.path.splitext(f)[1].lower() in (".flac", ".mp3", ".m4a", ".ogg", ".opus")]
            if audio:
                k = os.path.relpath(target, a.library) if target.startswith(os.path.abspath(a.library)) else key_prefix + al["dir"]
                sigs[k] = album_signature(audio)

    from .cue import load_registry, save_registry
    cue_registry = load_registry(a.state)
    purged = []
    if r["cue"]["originals"] == "archive":
        from .cue import purge_archive
        purged = purge_archive(_archive_dir(r, a.state), r["cue"]["archive_days"])
    if a.incoming and os.path.isdir(a.incoming):
        process(a.incoming, a.library, "incoming:")
    process(a.library, None, "")
    json.dump(sigs, open(sig_path, "w"), indent=1)
    save_registry(a.state, cue_registry)
    json.dump(review, open(os.path.join(a.state, "review.json"), "w"), indent=1)
    print(json.dumps({"applied": applied, "needs_review": len(review), "cue_archive_purged": purged}, indent=2))
    for item in review:
        print(f"review: {item['folder']}: {'; '.join(item['why'])}")
    print(f"needs_review: {len(review)}")
    print(f"details: {run_dir}")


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

    s = sub.add_parser("check-rules", help="validate a rules file")
    s.add_argument("rules", nargs="?"); s.set_defaults(func=cmd_check)

    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
