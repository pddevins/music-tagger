"""The review page: albums that need review, their candidate releases, and buttons to file them.

Run it where it can reach the library (music-tagger serve LIBRARY --incoming ... --state ...). It shows
STATE/pending.json, and each button runs `music-tagger choose` for that album, one at a time, under the
same lock as the nightly run. Opening the page needs the secret in STATE/serve-token: notification links
carry it, and the page keeps it in a cookie. Notification buttons use one-off codes instead (POST /act/CODE).
Keep the page off the public internet: it moves files.
"""
from __future__ import annotations

import hmac
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .choices import load_pending, token as load_token

COOKIE = "music_tagger"


class Jobs:
    """Albums being filed from the page or a button, one at a time, in a background thread."""

    def __init__(self, cmd_base: list, ntfy: str | None = None):
        self.cmd_base, self.ntfy = cmd_base, ntfy
        self.status, self.lock, self.q = {}, threading.Lock(), queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def add(self, key: str, choice: dict, title: str) -> bool:
        with self.lock:
            if self.status.get(key, {}).get("state") in ("queued", "running"):
                return False
            self.status[key] = {"state": "queued", "title": title, "label": choice.get("label") or "",
                                "message": "Waiting its turn", "at": time.time()}
        self.q.put((key, choice, title))
        return True

    def snapshot(self) -> dict:
        with self.lock:
            return {k: dict(v) for k, v in self.status.items()}

    def _set(self, key, **kw):
        with self.lock:
            self.status[key].update(kw, at=time.time())

    def _worker(self):
        while True:
            key, choice, title = self.q.get()
            self._set(key, state="running", message="Filing (MusicBrainz allows 1 request a second, so this takes a minute)")
            res = self.run(key, choice)
            self._set(key, state="done" if res.get("ok") else "failed", message=res.get("message", ""))
            if self.ntfy:
                from .notify import publish
                publish(self.ntfy, ("Filed: " if res.get("ok") else "Couldn't file: ") + title, res.get("message", ""))

    def run(self, key: str, choice: dict) -> dict:
        args = {"release": ["--release", choice.get("release_id", ""), "--label", choice.get("label") or ""],
                "keep_tags": ["--keep-tags"], "leave": ["--leave"]}[choice["action"]]
        try:
            p = subprocess.run(self.cmd_base + [key] + args, capture_output=True, text=True, timeout=3600)
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": "Took over an hour, so it was stopped"}
        lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
        try:
            return json.loads(lines[-1])
        except (IndexError, ValueError):
            tail = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["no output"]
            return {"ok": False, "message": f"music-tagger choose failed: {tail[0][:300]}"}


def make_handler(state: str, secret: str, jobs: Jobs):
    class Handler(BaseHTTPRequestHandler):
        server_version = "music-tagger"

        def log_message(self, fmt, *args):  # quiet: the token is in some URLs
            pass

        def _send(self, code, body, ctype="text/plain; charset=utf-8", headers=()):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return COOKIE in c and hmac.compare_digest(c[COOKIE].value, secret)

        def _item(self, key):
            return load_pending(state).get(key)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/healthz":
                return self._send(200, "ok")
            if u.path == "/":
                t = parse_qs(u.query).get("t", [""])[0]
                if t and hmac.compare_digest(t, secret):  # first visit from a notification link: keep it in a cookie
                    cookie = f"{COOKIE}={secret}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"
                    return self._send(303, "", headers=[("Location", "/"), ("Set-Cookie", cookie)])
                if not self._authed():
                    return self._send(403, "Open the review page from the link in a music notification.")
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if u.path == "/api/state":
                if not self._authed():
                    return self._send(403, "{}", "application/json")
                items = sorted(load_pending(state).values(), key=lambda i: (i.get("since") or "", i["title"]))
                for i in items:
                    i.pop("nonces", None)
                return self._send(200, json.dumps({"items": items, "jobs": jobs.snapshot()}), "application/json")
            self._send(404, "not found")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path.startswith("/act/"):  # a notification button: the one-off code is the permission
                code = u.path[len("/act/"):]
                for key, item in load_pending(state).items():
                    choice = (item.get("nonces") or {}).get(code)
                    if choice and any(hmac.compare_digest(code, n) for n in item["nonces"]):
                        queued = jobs.add(key, choice, item["title"])
                        return self._send(202, f"Filing {item['title']} as {choice['label']}" if queued else "Already working on it")
                return self._send(410, "That button has expired: the album was already filed or left. Open the review page to see what's waiting.")
            if u.path == "/api/choose":
                if not self._authed() or self.headers.get("X-Music-Tagger") != "1":
                    return self._send(403, "{}", "application/json")
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10000)))
                except ValueError:
                    return self._send(400, "{}", "application/json")
                item = self._item(body.get("key"))
                action = body.get("action")
                if not item or action not in ("release", "keep_tags", "leave"):
                    return self._send(404, json.dumps({"message": "That album isn't waiting for review any more"}), "application/json")
                choice = {"action": action}
                if action == "release":
                    c = next((c for c in item["candidates"] if c["id"] == body.get("release_id")), None)
                    if not c:
                        return self._send(400, json.dumps({"message": "Unknown release"}), "application/json")
                    choice.update(release_id=c["id"], label=c["label"])
                else:
                    choice["label"] = {"keep_tags": "your own tags", "leave": "left alone"}[action]
                jobs.add(item["key"], choice, item["title"])
                return self._send(202, "{}", "application/json")
            self._send(404, "not found")

    return Handler


class DualStackServer(ThreadingHTTPServer):
    """--listen [::]:PORT answers on IPv6 and IPv4."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def serve(a):
    secret = load_token(a.state)
    cmd = [sys.executable, "-m", "music_tagger.cli", "choose", "--library", a.library, "--state", a.state]
    cmd += (["--incoming", a.incoming] if a.incoming else []) + (["--rules", a.rules] if a.rules else [])
    cmd += (["--no-fingerprint"] if a.no_fingerprint else []) + (["--no-lastfm"] if a.no_lastfm else [])
    jobs = Jobs(cmd, a.ntfy)
    host, _, port = a.listen.rpartition(":")
    host = host.strip("[]") or "127.0.0.1"
    httpd = (DualStackServer if ":" in host else ThreadingHTTPServer)((host, int(port)), make_handler(a.state, secret, jobs))
    print(f"review page on {a.listen}")
    if a.url:
        print(f"open it from: {a.url.rstrip('/')}/?t=<STATE/serve-token>")
    httpd.serve_forever()


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Music review</title>
<style>
:root{--bg:#f6f6f4;--card:#fff;--fg:#1d1d1f;--muted:#6b6b70;--line:#e3e3e0;--accent:#2f6fde;--on-accent:#fff;--good:#1f8a4c;--bad:#c0392b;--pick:#fff6d6}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1e1e21;--fg:#ececef;--muted:#9a9aa2;--line:#323236;--accent:#6ea0ff;--on-accent:#0b1a33;--good:#4cc27e;--bad:#ff7b6b;--pick:#3a3320}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:16px}h1{font-size:20px;margin:8px 0 4px}.sub{color:var(--muted);margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin:0 0 14px}
.card h2{font-size:17px;margin:0}.folder{color:var(--muted);font-size:12px;word-break:break-all;margin:2px 0 8px}.folder span{white-space:nowrap;word-break:normal}
.why{margin:0 0 10px}.rel{display:flex;gap:12px;align-items:flex-start;border-top:1px solid var(--line);padding:10px 0}
.rel.picked{background:var(--pick);margin:0 -14px;padding:10px 14px}
.rel img{width:64px;height:64px;border-radius:6px;object-fit:cover;background:var(--line);flex:none}
.rel .info{flex:1;min-width:0}.rel .t{font-weight:600}.rel .d{color:var(--muted);font-size:13px}
.badge{display:inline-block;font-size:11px;font-weight:600;padding:1px 6px;border-radius:9px;background:var(--accent);color:var(--on-accent);margin-left:6px;vertical-align:1px}
button{font:inherit;border:1px solid var(--accent);background:var(--accent);color:var(--on-accent);border-radius:8px;padding:7px 12px;cursor:pointer}
button.alt{background:transparent;color:var(--accent)}button:disabled{opacity:.5;cursor:default}
.actions{display:flex;gap:8px;flex-wrap:wrap;border-top:1px solid var(--line);padding-top:10px;margin-top:2px}
.status{font-size:13px;margin-top:8px}.status.failed{color:var(--bad)}.status.done{color:var(--good)}
a{color:var(--accent)}.empty{color:var(--muted);text-align:center;padding:40px 0}
.recent{font-size:13px;color:var(--muted)}.recent p{margin:4px 0}
</style></head><body><main>
<h1>Music review</h1><p class="sub" id="sub">Loading…</p>
<div id="items"></div><div class="recent" id="recent"></div>
</main><script>
const $=(t,a={},...kids)=>{const e=document.createElement(t);for(const[k,v]of Object.entries(a)){if(k=="class")e.className=v;else if(k.startsWith("on"))e[k]=v;else e.setAttribute(k,v)}for(const c of kids)if(c!=null)e.append(c);return e};
let jobs={},timer=null;
async function load(){
  const r=await fetch("/api/state",{cache:"no-store"});if(!r.ok){document.getElementById("sub").textContent="Open this page from the link in a music notification.";return}
  const s=await r.json();jobs=s.jobs;render(s.items);
  const busy=Object.values(jobs).some(j=>j.state=="queued"||j.state=="running");
  clearTimeout(timer);if(busy)timer=setTimeout(load,3000);
}
async function choose(item,action,release){
  if(action=="leave"&&!confirm("Stop listing "+item.title+" for review? It comes back if the folder changes."))return;
  const r=await fetch("/api/choose",{method:"POST",headers:{"Content-Type":"application/json","X-Music-Tagger":"1"},
    body:JSON.stringify({key:item.key,action,release_id:release&&release.id})});
  if(!r.ok){const m=await r.json().catch(()=>({}));alert(m.message||"That didn't work: reload the page and try again.")}
  load();
}
function lengths(c){
  if(!c.lengths_checked)return "";
  return `Lengths: ${c.within_5s} of ${c.lengths_checked} within 5 s`+(c.max_off!=null?` (most off: ${c.max_off} s)`:"");
}
function render(items){
  document.getElementById("sub").textContent=items.length?`${items.length} album${items.length>1?"s":""} waiting for a decision. Filing is logged, so music-tagger undo can put it back.`:"";
  const box=document.getElementById("items");box.replaceChildren();
  if(!items.length)box.append($("p",{class:"empty"},"Nothing needs review."));
  for(const it of items){
    const job=jobs[it.key],busy=job&&(job.state=="queued"||job.state=="running");
    const card=$("section",{class:"card",id:it.key});
    card.append($("h2",{},it.title),$("div",{class:"folder"},it.folder,it.since?$("span",{},` · since ${it.since}`):null),$("p",{class:"why"},it.why.join("; ")));
    for(const c of it.candidates){
      const img=$("img",{src:`https://coverartarchive.org/release/${c.id}/front-250`,alt:"",loading:"lazy"});img.onerror=()=>img.style.visibility="hidden";
      const t=$("div",{class:"t"},c.desc||"Release");if(c.picked)t.append($("span",{class:"badge"},"tool's pick"));
      const name=`${c.artist} - ${c.album}`;
      const info=$("div",{class:"info"},t,name!=it.title?$("div",{class:"d"},name):null,
        $("div",{class:"d"},`${c.tracks} tracks for your ${c.files} files`+(c.mediums>1?` · ${c.mediums} discs`:"")+` · score ${c.distance.toFixed(3)}`),
        $("div",{class:"d"},lengths(c)),$("div",{class:"d"},$("a",{href:`https://musicbrainz.org/release/${c.id}`,target:"_blank",rel:"noopener"},"See it on MusicBrainz")));
      const b=$("button",{onclick:()=>choose(it,"release",c)},"File as this");b.disabled=busy;
      card.append($("div",{class:"rel"+(c.picked?" picked":"")},img,info,b));
    }
    const acts=$("div",{class:"actions"});
    if(it.kind=="release"||it.kind=="other"){const k=$("button",{class:"alt",onclick:()=>choose(it,"keep_tags")},"File with my own tags");k.disabled=busy;acts.append(k)}
    const l=$("button",{class:"alt",onclick:()=>choose(it,"leave")},"Leave it");l.disabled=busy;acts.append(l);
    card.append(acts);
    if(job)card.append($("div",{class:"status "+job.state},`${job.label?job.label+": ":""}${job.message}`));
    box.append(card);
  }
  const done=Object.entries(jobs).filter(([k,j])=>(j.state=="done"||j.state=="failed")&&!items.some(i=>i.key==k));
  const rec=document.getElementById("recent");rec.replaceChildren();
  if(done.length){rec.append($("h2",{},"Just now"));for(const[,j]of done)rec.append($("p",{class:"status "+j.state},`${j.title}: ${j.message}`))}
  if(location.hash){const el=document.getElementById(decodeURIComponent(location.hash.slice(1)));if(el&&!render.scrolled){el.scrollIntoView();render.scrolled=true}}
}
load();
</script></body></html>
"""
