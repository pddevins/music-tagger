"""The user's choices for albums that need review, and the list of albums waiting for one.

STATE/choices.json   album key -> what the user picked on the review page or a notification button:
                     {"action": "release", "release_id": ..., "label": ...}  file it as this MusicBrainz release
                     {"action": "keep_tags"}                                  file it with its own tags (as_is)
                     {"action": "leave", "signature": ...}                    stop listing it until it changes
STATE/pending.json   album key -> the review item the page shows (reason, candidate releases, button nonces)

An album key is its folder relative to the library, or "incoming:" + its folder relative to the incoming
folder. Choices act like album_overrides, except that a pin in the rules file always wins.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import secrets

from . import rules as rules_mod
from .plan import effective_distance, release_desc

INCOMING = "incoming:"


def _load(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}


def _save(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def load_choices(state):
    return _load(os.path.join(state, "choices.json"))


def save_choices(state, data):
    _save(os.path.join(state, "choices.json"), data)


def load_pending(state):
    return _load(os.path.join(state, "pending.json"))


def save_pending(state, data):
    _save(os.path.join(state, "pending.json"), data)


@contextlib.contextmanager
def state_lock(state):
    """One writer at a time: the nightly run, and albums filed from the review page, wait for each other."""
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def token(state) -> str:
    """The review page's secret, created on first use (STATE/serve-token)."""
    path = os.path.join(state, "serve-token")
    if not os.path.exists(path):
        os.makedirs(state, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24))
    return open(path).read().strip()


def locate(folder: str, library: str, incoming: str | None):
    """An album folder (absolute path, or an album key) -> (key, root, dest, rel)."""
    if folder.startswith(INCOMING):
        if not incoming:
            raise ValueError("that album is in the incoming folder: pass --incoming")
        rel = folder[len(INCOMING):]
        return folder, incoming, library, rel
    path = os.path.abspath(folder if os.path.isabs(folder) else os.path.join(library, folder))
    for root, prefix, dest in ((incoming, INCOMING, library), (library, "", None)):
        if root and (path + os.sep).startswith(os.path.abspath(root) + os.sep) and path != os.path.abspath(root):
            rel = os.path.relpath(path, root)
            return prefix + rel, root, dest, rel
    raise ValueError(f"{folder} isn't inside the library or the incoming folder")


def with_choices(rules, choices: dict, prefix: str):
    """The rules, plus the user's release and keep-tags choices as album_overrides for one root."""
    ov = dict(rules["album_overrides"])
    for key, c in choices.items():
        if prefix == "" and key.startswith(INCOMING) or not key.startswith(prefix):
            continue
        rel = key[len(prefix):]
        if c.get("action") == "release":
            base = {"musicbrainz_release": c["release_id"]}
        elif c.get("action") == "keep_tags":
            base = {"as_is": True}
        else:
            continue
        ov[rel] = {**base, **ov.get(rel, {})}  # a pin in the rules file wins
    return rules_mod.Rules({**rules.cfg, "album_overrides": ov})


def is_chosen(choice: dict | None, al: dict) -> bool:
    """The user picked how to file this album, and the plan follows that pick."""
    if not choice or al.get("lookup_failed"):
        return False
    if choice.get("action") == "keep_tags":
        return al.get("confidence") == "kept as-is"
    return choice.get("action") == "release" and al.get("release_id") == choice.get("release_id")


MEDIA_SHORT = {"digital media": "Digital", '12" vinyl': "Vinyl", '7" vinyl': '7"', '10" vinyl': '10"', "vinyl": "Vinyl",
               "cd": "CD", "enhanced cd": "CD", "hdcd": "HDCD", "sacd": "SACD", "hybrid sacd": "SACD", "cassette": "Tape",
               "dualdisc": "DualDisc", "blu-ray": "Blu-ray", "dvd": "DVD", "copy control cd": "CD"}


def short_label(c: dict) -> str:
    """'2016 Digital', '1999 Vinyl x3': short enough for a notification button."""
    media = c.get("media") or ""
    media = MEDIA_SHORT.get(media.lower(), media.split(" ")[0] if media else "")
    n = c.get("mediums") or 1
    return " ".join(b for b in [str(c.get("year") or ""), media + (f" x{n}" if n > 1 else "")] if b) or "this release"


def summarize(rec: dict, al: dict | None, matching: dict) -> list[dict]:
    """The candidate releases for one album, as the review page and the notification buttons show them."""
    lengths = {f["path"]: f.get("length") for f in rec.get("files", [])}
    out, seen = [], set()
    for c in rec.get("candidates", []):
        if c.get("album_id") in seen:
            continue
        seen.add(c.get("album_id"))
        off = [abs(lengths[p] - t["length"]) for p, t in (c.get("mapping") or {}).items()
               if lengths.get(p) and t.get("length")]
        out.append({
            "id": c.get("album_id"), "artist": c.get("artist"), "album": c.get("album"), "desc": release_desc(c),
            "label": short_label(c), "tracks": c.get("tracks"), "mediums": c.get("mediums") or 1,
            "distance": effective_distance(c, matching), "files": len(rec.get("files", [])),
            "lengths_checked": len(off), "within_5s": sum(1 for d in off if d <= 5),
            "max_off": round(max(off), 1) if off else None,
            "picked": bool(al and al.get("release_id") == c.get("album_id")),
        })
    out.sort(key=lambda c: not c["picked"])
    labels = [c["label"] for c in out]
    for c in out:  # two CDs from the same year: tell them apart by country
        if labels.count(c["label"]) > 1:
            country = next((x for x in rec.get("candidates", []) if x.get("album_id") == c["id"]), {}).get("country")
            c["label"] = f"{c['label']} {country}" if country else c["label"]
    return out


def review_item(key: str, folder: str, why: list, kind: str, rec: dict | None = None, al: dict | None = None,
                matching: dict | None = None, old: dict | None = None) -> dict:
    """One entry of review.json and pending.json. `old` is the same album's entry from an earlier night:
    its button nonces are kept, so yesterday's notification buttons still work."""
    cands = summarize(rec, al, matching or {}) if rec and kind == "release" else []
    title = (f"{al['albumartist']} - {al['album']}" if al and al.get("album") and al.get("albumartist")
             else os.path.basename(folder.rstrip("/")))
    old_by_release = {v.get("release_id"): n for n, v in ((old or {}).get("nonces") or {}).items()}
    nonces = {}
    for c in cands[:2]:
        n = old_by_release.get(c["id"]) or secrets.token_urlsafe(16)
        nonces[n] = {"action": "release", "release_id": c["id"], "label": c["label"]}
    return {"key": key, "folder": folder, "why": why, "kind": kind, "title": title, "candidates": cands,
            "files": len((rec or {}).get("files", [])) or None, "nonces": nonces,
            "since": (old or {}).get("since") or dt.date.today().isoformat()}
