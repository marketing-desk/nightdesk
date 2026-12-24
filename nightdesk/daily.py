"""The daily run: what the desk does by itself. A timer starts it once a day; it never approves anything.

In order: read back answers and numbers, pause an account that is in trouble, give missed posts a new time, move the pillar shares every two weeks, write next week's posts,
look up the facts of any post still unchecked, make pictures and video for what is coming up, and put finished posts on hold at the posting service. One step failing does not stop the next.
It sleeps until a show's first account is connected, so nothing is written or made for accounts that do not exist."""
from __future__ import annotations
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from . import config, db, facts, llm, mix, outbox, planner, producer, publisher, schedule, signals, stops

REVIEW_DAYS = 14
PATIENCE_DAYS = 10      # nothing new is written or made while a post has waited this long for an answer
STILL_RUNS = 2          # days on which a post's pictures are tried before it is left for a person


def review(con, desk, now, dry=False) -> dict:
    """Moves each show's pillar shares from its own results and the outside trends."""
    data, report = signals.latest(con), {}
    for key, show in desk.shows.items():
        rows = db.pillars(con, key, ("active", "trial", "retired"))
        live = [p for p in rows if p["status"] != "retired"]
        stats = mix.stats(con, key, show["lead"], now, desk.mix["window_days"])
        new, changes = mix.review(live, stats, {p["key"]: signals.direction(data, p) for p in live}, desk.mix, now)
        used = {t for p in rows for t in p["themes"]}
        room = desk.mix["max_trials"] - sum(p["status"] == "trial" for p in new)
        trials = [] if show.get("brand_account") else signals.trial_candidates(data, used, set(desk.never_themes), max(0, room))
        if not dry:
            mix.apply(con, key, new, changes, now)
            with con:
                for t in trials:
                    con.execute("INSERT OR IGNORE INTO pillars(show,key,title,about,share,status,themes,since) VALUES(?,?,?,?,?,?,?,?)",
                                (key, f"trial-{t['id']}", t["theme"], t["definition"], 0.0, "trial", json.dumps([t["id"]]), db.iso(now)))
                    con.execute("INSERT INTO pillar_history(at,show,key,old_share,new_share,old_status,new_status,reason) VALUES(?,?,?,?,?,?,?,?)",
                                (db.iso(now), key, f"trial-{t['id']}", 0, 0, "", "trial",
                                 f"trial started: {t['strength']} outside, breakouts from {t.get('breakout_accounts', 0)} accounts"))
        report[key] = dict(posts_with_results=sum(map(len, stats.values())), changes=changes, trials_started=[t["theme"] for t in trials],
                           shares={p["key"]: p["share"] for p in new if p["status"] == "active"})
    return report


def review_due(con, now) -> bool:
    last = db.get_state(con, "last_review")
    if last and now - db.when(last) < timedelta(days=REVIEW_DAYS):
        return False
    first = con.execute("SELECT MIN(p.scheduled_at) FROM posts p JOIN results r ON r.post_id=p.id WHERE p.status='published'").fetchone()[0]
    return bool(first) and now - db.when(first) >= timedelta(days=REVIEW_DAYS)      # two weeks of results before the first one


def unanswered(con, now) -> list:
    """Posts first put on hold so long ago that nobody seems to be looking."""
    return [r["id"] for r in con.execute("SELECT id FROM posts WHERE status IN ('waiting','ready') ORDER BY id")
            if (since := db.get_state(con, f"offered:{r['id']}")) and now - db.when(since) > timedelta(days=PATIENCE_DAYS)]


def unchecked(con, now, shows=None) -> list:
    """Kept posts still ahead whose facts nobody has looked up: written before there was a check, or the look-up broke off."""
    return [p for p in con.execute("SELECT * FROM posts WHERE status='ready' AND lead_post IS NULL AND facts IS NULL AND scheduled_at>=? ORDER BY scheduled_at, id", (db.iso(now),))
            if shows is None or p["show"] in shows]


def check_facts(con, desk, posts, now, ask=llm.ask, workers=4) -> list:
    """Looks up the facts of kept posts. A wrong one is corrected by the writer, or the post is turned down. If something was already made from it, a person decides."""
    zone, rows = ZoneInfo(desk.timezone), []

    def one(post):
        try:
            return facts.check(desk, json.loads(post["draft"]), db.when(post["scheduled_at"]).astimezone(zone).strftime("%A %d %B %Y"))
        except llm.ModelError as e:
            return e

    with ThreadPoolExecutor(workers) as pool:
        found = list(pool.map(one, posts))
    for post, f in zip(posts, found):
        pid, row = post["id"], dict(post=post["id"], hook=json.loads(post["draft"]).get("hook"))
        rows.append(row)
        if isinstance(f, llm.ModelError):
            row["failed"] = f"the look-up broke off and is tried again on the next run: {f}"
            continue
        row["claims"] = len(f["claims"])
        if f["passed"]:
            facts.save(con, pid, f)
            row["facts"] = "checked"
            continue
        row["because"] = [p["detail"] for p in f["problems"]]
        if (desk.media / post["week"] / str(pid) / "production.json").exists() or db.get_state(con, f"video_spent:{pid}"):
            facts.save(con, pid, f)
            row["facts"] = "did not check out, and its pictures or video are already made; a person decides"
            db.note(con, "facts", "ESCALATE", f"post {pid} is made but a fact in it did not check out: {'; '.join(row['because'])[:400]}", now)
            continue
        try:
            fixed = planner.mend(con, desk, post, f["problems"], ask)
        except llm.ModelError as e:
            row["failed"] = f"the correction broke off and is tried again on the next run: {e}"
            continue
        if not fixed:
            facts.save(con, pid, f)
            outbox.reject(con, [pid], "facts", now, "; ".join(row["because"])[:300])
            db.note(con, "facts", "ESCALATE", f"post {pid} was turned down: {'; '.join(row['because'])[:400]}", now)
        row["facts"] = "corrected" if fixed else "turned down"
        outbox.write(con, desk, post["week"])       # the readable copy follows the new words
    return rows


def make(con, desk, shows, clock, produce=producer.produce) -> list:
    """Pictures and video for the posts of the coming days, soonest first. Video stays inside the week's credit limit and is never paid for twice."""
    rows, start = [], clock()
    for post in con.execute("SELECT * FROM posts WHERE status='ready' AND lead_post IS NULL AND scheduled_at>=? AND scheduled_at<=? ORDER BY scheduled_at, id",
                            (db.iso(start + timedelta(minutes=publisher.LEAD_MINUTES)), db.iso(start + timedelta(days=desk.daily["make_days"])))).fetchall():
        if post["show"] not in shows or not publisher.files(con, desk, post)[1]:
            continue
        now, pid, extra = clock(), post["id"], {}
        if why := facts.why_not(con, post):
            rows.append(dict(post=pid, waiting=why))
            continue
        if post["format"] == "talking_clip":
            limit = float(desk.daily["video_credits_per_week"])
            left = limit - float(db.get_state(con, producer.week_key(now), 0))
            spent = float(db.get_state(con, f"video_spent:{pid}", 0))
            if spent:
                rows.append(dict(post=pid, waiting=f"{spent:.0f} credits are spent on this video and a clip still failed its checks; a person decides whether to pay again"))
                continue
            if left <= 0:
                rows.append(dict(post=pid, waiting=f"the video limit is {limit:.0f} credits a week" + (" and it is used up" if limit else ", so no video is made")))
                continue
            extra = dict(cap=min(left, {**producer.VIDEO, **(desk.produce.get("video") or {})}["credits_per_post"]))
        else:
            tried = db.get_state(con, f"still_runs:{pid}", 0)
            if tried >= STILL_RUNS:
                rows.append(dict(post=pid, waiting=f"its pictures failed their checks on {tried} days; a person decides what to do"))
                continue
            with con:
                db.set_state(con, f"still_runs:{pid}", tried + 1)
        try:
            rows.append(produce(con, desk, pid, now, **extra))
        except (producer.ProduceError, llm.ModelError) as e:
            rows.append(dict(post=pid, failed=str(e)))
    return rows


def in_words(result) -> str:
    """What went wrong in a step, for a person."""
    rows = result if isinstance(result, list) else [result]
    return "; ".join((f"post {r['post']}: " if r.get("post") else "") + str(r["failed"]) for r in rows if isinstance(r, dict) and r.get("failed"))[:600]


def run(con, desk, service, clock=lambda: datetime.now(timezone.utc), plan=planner.plan_show, produce=producer.produce, send_alerts=None) -> dict:
    """Runs the day's steps and keeps the report. service is None when there is no key yet. send_alerts: the email sender, which only the command line passes."""
    started, steps, failed = clock(), {}, []

    def step(name, do):
        try:
            steps[name] = do()
        except Exception as e:          # whatever goes wrong in one step, the others still run and the reason is kept
            steps[name] = dict(failed=f"{type(e).__name__}: {e}"[:400])
        found = [r for r in (steps[name] if isinstance(steps[name], list) else [steps[name]]) if isinstance(r, dict) and r.get("failed")]
        if found:
            failed.append(name)
        return not found

    def finish(**more):
        for name in steps:              # one alert for as long as a step keeps going wrong
            if name in failed:
                stops.alert(con, f"step:{name}", f"The daily run's step \"{name}\" had a problem: {in_words(steps[name])}", clock())
            elif name != "paused":
                stops.clear(con, f"step:{name}")
        told = stops.tell(con, send_alerts)
        more.update(alerts=[a["text"] for a in stops.alerts(con)], **({"alerts_not_told": told["failed"]} if told.get("failed") else {}))
        report = dict(more, steps=steps, failed=failed)
        with con:
            con.execute("INSERT INTO runs(lane,started_at,finished_at,status,detail) VALUES('daily',?,?,?,?)",
                        (db.iso(started), db.iso(clock()), "failed" if failed else "asleep" if "asleep" in more else "done", json.dumps(report, ensure_ascii=False, default=str)))
        for name in failed:
            db.note(con, "daily", "ESCALATE", f"the daily run's step \"{name}\" had a problem: {json.dumps(steps[name], ensure_ascii=False, default=str)[:500]}", clock())
        return report

    if service is None:
        return finish(asleep="no ZERNIO_API_KEY yet")
    if not step("accounts", lambda: publisher.connections(desk, service)["accounts"]):
        return finish()
    stops.connections(con, steps["accounts"], clock())
    leads = {(k, s["lead"]) for k, s in desk.shows.items()}
    shows = [r["show"] for r in steps["accounts"] if r["connected"] and (r["show"], r["platform"]) in leads]
    step("answers", lambda: publisher.follow(con, desk, service, clock()))
    step("numbers", lambda: publisher.collect(con, service, clock()))
    step("stops", lambda: stops.check(con, desk, clock()))
    if not shows:
        return finish(asleep="no show has its first account connected yet")
    step("missed", lambda: publisher.move_missed(con, desk, service, clock()))
    if review_due(con, clock()):
        if step("review", lambda: review(con, desk, clock())):
            with con:
                db.set_state(con, "last_review", db.iso(clock()))
    old = unanswered(con, clock())
    shows = [k for k in shows if not stops.stopped(con, k, desk.shows[k]["lead"])]
    if not old:
        stops.clear(con, "unanswered")
    if old:
        steps["paused"] = f"nothing new is written or made: posts {old} have waited over {PATIENCE_DAYS} days for an answer"
        stops.alert(con, "unanswered", steps["paused"][0].upper() + steps["paused"][1:] + ".", clock())
    elif not shows:
        steps["paused"] = "nothing new is written or made: the first account of every connected show is paused"
    else:
        today = clock().astimezone(ZoneInfo(desk.timezone)).date()
        if today.weekday() >= config.DAYS.index(desk.daily["plan_from"]):
            week = schedule.monday(today) + timedelta(days=7)

            def write():
                data = signals.latest(con)
                if not data:
                    data = signals.fetch(desk)
                    signals.save(con, data, "trend-engine", clock())
                return [dict(plan(con, desk, key, week, data, clock()), signals_as_of=data.get("as_of")) for key in shows]
            step("plan", write)
        step("facts", lambda: check_facts(con, desk, unchecked(con, clock(), shows), clock()))
        step("make", lambda: make(con, desk, shows, clock, produce))
    step("send", lambda: publisher.send(con, desk, service, clock(), really=True)["posts"])
    step("outbox", lambda: outbox.refresh(con, desk))
    return finish(waiting_for_you=con.execute("SELECT COUNT(*) FROM posts WHERE status='waiting'").fetchone()[0])
