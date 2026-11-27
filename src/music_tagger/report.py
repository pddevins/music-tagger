"""Human-readable dry-run report (one self-contained HTML file, plus CSVs for spreadsheets)."""
from __future__ import annotations

import collections
import csv
import html
import os

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#d2d2d7;--warn:#b25000;--ok:#1a7f37;--chip:#f2f2f5}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#f2f2f2;--mut:#a1a1a6;--line:#3a3a3c;--warn:#ff9f43;--ok:#3fb950;--chip:#2a2a2d}}
body{font:15px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--fg);max-width:1100px;margin:2rem auto;padding:0 1rem}
h1{font-size:1.6rem;margin:0 0 .25rem}h2{font-size:1.15rem;margin:2rem 0 .5rem;border-bottom:1px solid var(--line);padding-bottom:.25rem}
.mut{color:var(--mut)}.warn{color:var(--warn)}.ok{color:var(--ok)}
.stats{display:flex;flex-wrap:wrap;gap:.5rem;margin:1rem 0}.stat{background:var(--chip);border-radius:8px;padding:.5rem .8rem}
.stat b{display:block;font-size:1.3rem}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:left;padding:.3rem .5rem;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-weight:600}details{margin:.3rem 0;border:1px solid var(--line);border-radius:8px;padding:.4rem .7rem}
summary{cursor:pointer}code{font-size:12.5px}.old{color:var(--mut);text-decoration:line-through}
"""


def _e(v):
    return html.escape("" if v is None else str(v))


def write_report(plan: dict, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    albums = plan["albums"]
    s = plan["summary"]
    with open(os.path.join(out_dir, "albums.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["folder", "new folder", "match", "confidence", "auto-apply", "compilation", "album artist",
                    "genre", "genre from", "year", "year note", "needs review"])
        for a in albums:
            w.writerow([a["dir"], a["new_dir"], a["match"], a["confidence"], a["auto"], a["compilation"], a["albumartist"],
                        a["genre"], a["genre_from"], a["year"], a["year_note"], " | ".join(a["flags"])])
    with open(os.path.join(out_dir, "changes.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "field", "old", "new"])
        for a in albums:
            for f in a["files"]:
                for k, (o, n) in f["changes"].items():
                    w.writerow([f["path"], k, o, n])
                if f["new_path"] != f["path"]:
                    w.writerow([f["path"], "path", f["path"], f["new_path"]])
    gmap = collections.Counter((a["genre_from"] or "(nothing matched)", a["genre"] or "(none)") for a in albums)

    rows = []
    rows.append(f"<h1>Music tag cleanup: dry run</h1><p class=mut>{_e(plan['root'])}. Nothing has been changed yet.</p>")
    rows.append("<div class=stats>" + "".join(
        f"<div class=stat><b>{_e(v)}</b>{_e(k)}</div>" for k, v in [
            ("albums", s["albums"]), ("tracks", s["tracks"]), ("need review", s["albums_needing_review"]),
            ("tracks with tag changes", s["tracks_with_tag_changes"]), ("files moving", s["files_moving"]),
            ("compilations", s["compilations"])]) + "</div>")
    rows.append("<p>Match confidence: " + ", ".join(f"{_e(k)} {v}" for k, v in s["confidence"].items()) +
                ". Fields changing: " + ", ".join(f"{_e(k)} {v}" for k, v in s["field_changes"].items()) + ".</p>")
    if s["year_differs_from_original"]:
        rows.append(f"<p class=mut>{s['year_differs_from_original']} albums carry a reissue year that differs from the original "
                    "release year. They're kept as they are; set <code>year: original</code> to use the original year.</p>")

    review = [a for a in albums if a["flags"]]
    rows.append(f"<h2>Needs review ({len(review)})</h2>")
    if review:
        rows.append("<table><tr><th>Folder</th><th>Why</th><th>Best guess</th></tr>" + "".join(
            f"<tr><td>{_e(a['dir'])}</td><td class=warn>{'<br>'.join(_e(x) for x in a['flags'])}</td>"
            f"<td>{_e(a['match']) or '<span class=mut>no match</span>'}</td></tr>" for a in review) + "</table>")
    else:
        rows.append("<p class=ok>Nothing needs review.</p>")

    rows.append("<h2>Genre decisions</h2><table><tr><th>Decided from</th><th>Main genre</th><th>Albums</th></tr>" + "".join(
        f"<tr><td>{_e(src)}</td><td>{_e(g)}</td><td>{n}</td></tr>" for (src, g), n in sorted(gmap.items(), key=lambda x: (x[0][1], x[0][0]))) + "</table>")

    rows.append("<h2>Every album</h2>")
    for a in sorted(albums, key=lambda a: a["new_dir"] or ""):
        nchg = sum(1 for f in a["files"] if f["changes"] or f["new_path"] != f["path"])
        head = (f"<b>{_e(os.path.relpath(a['new_dir'], plan['root']) if a['new_dir'] and a['new_dir'].startswith(plan['root']) else a['new_dir'])}</b> "
                f"<span class=mut>· {_e(a['genre'] or 'no genre')} · {_e(a['year'])} · {a['confidence']} confidence · "
                f"{nchg}/{len(a['files'])} tracks change</span>" + (" <span class=warn>· review</span>" if a["flags"] else ""))
        body = [f"<p class=mut>Was <code>{_e(a['dir'])}</code>. Match: {_e(a['match']) or 'none'}. "
                f"Album artist: {_e(a['albumartist'])} ({_e(a['albumartist_rule'])}). Genre from {_e(a['genre_from']) or '-'}."
                f"{' ' + _e('; '.join(a.get('notes', []))).capitalize() + '.' if a.get('notes') else ''}</p>"]
        body.append("<table><tr><th>Track</th><th>Changes</th></tr>")
        for f in a["files"]:
            ch = [f"{_e(k)}: <span class=old>{_e(o)}</span> → {_e(n)}" for k, (o, n) in f["changes"].items()]
            if f["new_path"] != f["path"]:
                ch.append(f"file: {_e(os.path.basename(f['new_path']))}")
            body.append(f"<tr><td>{_e(os.path.basename(f['path']))}</td><td>{'<br>'.join(ch) or '<span class=mut>no change</span>'}</td></tr>")
        body.append("</table>")
        rows.append(f"<details><summary>{head}</summary>{''.join(body)}</details>")

    path = os.path.join(out_dir, "report.html")
    with open(path, "w") as fh:
        fh.write(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                 f"<title>Music tag cleanup: dry run</title><style>{CSS}</style>{''.join(rows)}")
    return path
