"""ntfy notifications for albums that need review.

One notification per album (one summary when there are more than MAX_EACH). When the review page is set
up (--review-url), tapping a notification opens the page at that album, and an album with candidate
releases gets up to 2 buttons, "File: 2016 Digital", that file it as that release without opening anything.
"""
from __future__ import annotations

import json
import os
import urllib.request

MAX_EACH = 5


def publish(topic_url: str, title: str, message: str, click: str | None = None, actions=(), priority: int = 2) -> bool:
    """Send one notification. topic_url is like https://ntfy.sh/your-topic. Set NTFY_TOKEN for a
    server that needs an access token. Best effort: a failure is printed, never raised."""
    base, topic = topic_url.rstrip("/").rsplit("/", 1)
    body = {"topic": topic, "title": title[:250], "message": message[:3500], "priority": priority}
    if click:
        body["click"] = click
    if actions:
        body["actions"] = list(actions)[:3]
    req = urllib.request.Request(base, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if os.environ.get("NTFY_TOKEN"):
        req.add_header("Authorization", f"Bearer {os.environ['NTFY_TOKEN']}")
    try:
        urllib.request.urlopen(req, timeout=20).read()
        return True
    except Exception as e:
        print(f"ntfy: couldn't send '{title}': {e}")
        return False


def page_link(review_url: str, token: str, key: str | None = None) -> str:
    from urllib.parse import quote
    return f"{review_url.rstrip('/')}/?t={token}" + (f"#{quote(key, safe='')}" if key else "")


def messages(items: list, review_url: str | None, token: str | None) -> list[dict]:
    """The notifications for these review items, as publish() keyword arguments."""
    if not items:
        return []
    if len(items) > MAX_EACH:
        lines = [f"{it['title']}: {it['why'][0].split(';')[0]}" for it in items[:10]]
        if len(items) > 10:
            lines.append(f"and {len(items) - 10} more")
        out = {"title": f"Music needs review: {len(items)} albums", "message": "\n".join(lines)}
        if review_url:
            out["click"] = page_link(review_url, token)
            out["actions"] = [{"action": "view", "label": "Open review page", "url": out["click"], "clear": True}]
        return [out]
    out = []
    for it in items:
        msg = {"title": f"Music needs review: {it['title']}", "message": "; ".join(it["why"])}
        if review_url:
            msg["click"] = page_link(review_url, token, it["key"])
            acts = [{"action": "http", "label": f"File: {n['label']}", "url": f"{review_url.rstrip('/')}/act/{nonce}",
                     "method": "POST", "clear": True} for nonce, n in (it.get("nonces") or {}).items()][:2]
            acts.append({"action": "view", "label": "Review", "url": msg["click"]})
            msg["actions"] = acts
        out.append(msg)
    return out


def notify_review(state: str, topic_url: str, review_url: str | None = None) -> int:
    """Send the last run's review items (STATE/review.json). Returns how many notifications were sent."""
    from .choices import token
    path = os.path.join(state, "review.json")
    items = json.load(open(path)) if os.path.exists(path) else []
    sent = 0
    for m in messages(items, review_url, token(state) if review_url else None):
        sent += publish(topic_url, **m)
    return sent
