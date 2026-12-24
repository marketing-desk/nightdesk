"""Posts as files a person can read. Nothing here talks to the posting service; publisher.py does."""
from __future__ import annotations
import json, shutil
from . import db

KEPT = ("ready", "waiting", "scheduled", "published", "failed")
STATUS = dict(ready="written, not at Zernio yet", waiting="on hold at Zernio until you approve it", scheduled="approved, waiting for its time", published="live",
              failed="did not go live", rejected="turned down")


def page(post, draft) -> str:
    lines = [f"# {draft.get('hook', '')}", "",
             f"- When: {post['local_time']} ({post['scheduled_at']})", f"- Where: {post['platform']} @{post['account']}",
             f"- Show: {post['show']}, pillar: {post['pillar']}, format: {post['format']}",
             f"- Brand post: {'yes' if post['brand'] else 'no'}",
             f"- Status: {STATUS.get(post['status'], post['status'])}" + (f" ({post['url']})" if post["url"] else ""), "",
             f"Idea: {draft.get('premise', '')}", ""]
    for i, c in enumerate(draft.get("clips") or [], 1):
        lines += [f"## Clip {i} ({c['seconds']} s)", f"Says: {c['say']}", f"Doing: {c['doing']}", f"Room: {c['setting']}", ""]
    for i, s in enumerate(draft.get("slides") or [], 1):
        lines += [f"## Slide {i}", f"Text: {s['text']}", f"Picture: {s['image']}", ""]
    pin = draft.get("pin") or {}
    if pin.get("title"):
        lines += ["## Pin", f"Title: {pin['title']}", f"Description: {pin['description']}", f"Overlay: {pin['overlay']}", f"Picture: {pin['image']}",
                  f"Board: {pin['board']}", f"Link: {pin['link_path']}", ""]
    if draft.get("caption"):
        lines += ["## Caption", draft["caption"], "", " ".join("#" + h.lstrip("#") for h in draft.get("hashtags") or []), ""]
    if draft.get("comment_prompt"):
        lines += [f"Question for the comments: {draft['comment_prompt']}", ""]
    return "\n".join(lines)


def week_posts(con, week: str, statuses=KEPT) -> list:
    q = ",".join("?" * len(statuses))
    return con.execute(f"SELECT * FROM posts WHERE week=? AND status IN ({q}) ORDER BY scheduled_at, id", (week, *statuses)).fetchall()


def write(con, desk, week: str) -> dict:
    """Rebuilds the week's folder from the database, so it always matches it."""
    folder = desk.outbox / week
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    rows, calendar = week_posts(con, week), []
    for p in rows:
        draft = json.loads(p["draft"])
        stamp = db.when(p["scheduled_at"]).strftime("%m%d-%H%M")
        name = f"{stamp}-{p['platform']}-{p['show']}-{p['id']}.md"
        (folder / name).write_text(page(p, draft))
        calendar.append(dict(id=p["id"], at=p["scheduled_at"], local=p["local_time"], platform=p["platform"], account=p["account"], show=p["show"],
                             pillar=p["pillar"], format=p["format"], brand=bool(p["brand"]), status=p["status"], idea=p["idea_id"],
                             repost_of=p["lead_post"], hook=draft.get("hook"), file=name))
    (folder / "calendar.json").write_text(json.dumps(calendar, indent=1, ensure_ascii=False))
    return dict(folder=str(folder), posts=len(rows))


def refresh(con, desk) -> dict:
    """Rewrites the folder of every week that has a post at the posting service or live."""
    weeks = [r["week"] for r in con.execute("SELECT DISTINCT week FROM posts WHERE external_id IS NOT NULL AND week IS NOT NULL")]
    return dict(weeks=sorted(weeks), posts=sum(write(con, desk, w)["posts"] for w in weeks))


def decided(con, post_id, decision, by, note, now):
    con.execute("INSERT INTO approvals VALUES(?,?,?,?,?) ON CONFLICT(post_id) DO UPDATE SET decision=excluded.decision, by=excluded.by, at=excluded.at, note=excluded.note",
                (post_id, decision, by, db.iso(now), note))


def reject(con, post_ids, by, now, note="") -> int:
    """Turns down drafts that are not at the posting service yet, and their copies on other platforms, so nothing is made for them."""
    n = 0
    with con:
        for pid in post_ids:
            for r in con.execute("SELECT id FROM posts WHERE (id=? OR lead_post=?) AND status='ready'", (pid, pid)).fetchall():
                decided(con, r["id"], "rejected", by, note, now)
                con.execute("UPDATE posts SET status='rejected' WHERE id=?", (r["id"],))
                n += 1
    return n
