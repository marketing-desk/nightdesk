"""desk: plan a week, check it, approve it, review the mix, and test the agents. Every command prints JSON."""
from __future__ import annotations
import argparse, json, socket, sys
from datetime import date, datetime, timedelta, timezone
from . import config, daily, db, evals, facts, llm, mail, outbox, planner, producer, publisher, schedule, signals, stops, zernio


def out(x):
    print(json.dumps(x, indent=1, ensure_ascii=False, default=str))


def next_monday(today: date) -> date:
    return schedule.monday(today) + timedelta(days=7)


def training(a, desk):
    """Scores or improves an agent's instructions. Touches no account's database."""
    if a.cmd == "eval":
        r = (evals.eval_critic_real if a.lane == "critic" and a.real else evals.RUN[a.lane])(desk, a.split, a.version, **(dict(candidates=a.candidates, choose_by=a.choose_by) if a.lane == "planner" and a.candidates else {}),
                              **(dict(grader=a.grader) if a.lane == "judge" and a.grader else {}))
        evals.log(f"{a.lane} {r['version']} {a.split} {r['score']} ({r['zeroes']} of {r['cases']} scored 0)" + (f", {a.candidates} ideas per slot" + (f" chosen by the {a.choose_by or desk.plan.get('choose_by', 'grader')}" if a.candidates > 1 else "") if a.candidates else ""))
        return out(dict({k: v for k, v in r.items() if k != "rows"}, saved=str(evals.save(r)), worst=evals.worst(r, 6)))
    if a.cmd == "duel":
        r = evals.duel(desk, json.loads(open(a.a).read()), json.loads(open(a.b).read()))
        evals.log(f"duel: {a.b.split('/')[-1]} picked over {a.a.split('/')[-1]} in {r['b_picked']:g} of {r['slots_compared']} slots ({r['b_share']}); chance if equal {r['chance_if_equal']}")
        return out(dict({k: v for k, v in r.items() if k != "rows"}, examples=r["rows"][:6]))
    return out(evals.climb(desk, a.lane, a.rounds))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="desk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("init", "create the database and its pillars"), ("signals", "read the themes that are working, from trend-engine or a file"),
                        ("plan", "write a week of posts into the outbox; sends nothing"), ("calendar", "the week's posts"),
                        ("approve", "answer posts that are on hold at Zernio, when its own page is not at hand; with --reject also turns down drafts not sent yet"), ("review", "move pillar shares from results and trends"),
                        ("accounts", "which social accounts are connected to the posting service, and which boards are missing"),
                        ("publish", "put finished posts on hold at the posting service for approval; without --send it only says what it would do"),
                        ("results", "read back which posts were approved, turned down or went live, and store their numbers"),
                        ("facts", "look up what posts state as fact; by default every post still ahead that has not been checked"),
                        ("resume", "start an account again that paused itself"),
                        ("daily", "everything the desk does by itself in a day; a timer runs this"),
                        ("status", "pillars, posts and open notes"), ("scene", "make the one still of a show's presenter in her room that every clip is made from"), ("produce", "make a post's pictures or video on the remote machine and check them"), ("eval", "score an agent's instructions on fixed cases"),
                        ("climb", "try rewrites of an agent's instructions and keep one only if it scores higher"),
                        ("duel", "compare two saved planner results slot by slot: how often the second one's draft is picked over the first's")):
        p = sub.add_parser(name, help=help_)
        if name in ("eval", "climb"):
            p.add_argument("lane", choices=("planner", "critic", "director", "checker", "judge") + (("facts",) if name == "eval" else ()))
        p.add_argument("file")
        if name == "duel":
            p.add_argument("a", help="a saved planner result in evals/results")
            p.add_argument("b")
        if name in ("plan", "calendar"):
            p.add_argument("--week", help="any date in the week; default is next week")
        if name == "plan":
            p.add_argument("--show")
            p.add_argument("--signals", help="a themes file, instead of asking trend-engine")
        if name == "signals":
            p.add_argument("--from", dest="source")
        if name == "approve":
            p.add_argument("--post", type=int, action="append", required=True)
            p.add_argument("--reject", action="store_true")
            p.add_argument("--note", default="")
            p.add_argument("--by", default="a person")
        if name == "facts":
            p.add_argument("--post", type=int, action="append", help="check this post, even if it was checked before; may be repeated")
            p.add_argument("--accept", action="store_true", help="a person looked into it: let the posts named with --post go ahead")
            p.add_argument("--note", default="")
        if name == "resume":
            p.add_argument("--show", required=True)
            p.add_argument("--platform", required=True)
        if name == "produce":
            p.add_argument("--post", type=int, action="append", required=True)
            p.add_argument("--stills-only", action="store_true", help="skip posts that need video, which costs credits")
            p.add_argument("--reuse-clips", action="store_true", help="check and join the video clips already made, instead of paying for them again")
            p.add_argument("--remake-clip", type=int, action="append", default=[], help="with --reuse-clips: pay to make this clip again (1, 2…)")
            p.add_argument("--credit-cap", type=float, help="this run only: the most credits the post may have spent in total")
        if name == "accounts":
            p.add_argument("--make-boards", action="store_true", help="create the Pinterest boards the account file names and the account lacks")
        if name == "publish":
            p.add_argument("--post", type=int, action="append", help="only this post; may be repeated")
            p.add_argument("--days", type=float, default=publisher.AHEAD_DAYS, help="how far ahead to send (the most is 6)")
            p.add_argument("--send", action="store_true", help="really send; each post is on hold until a person approves it")
            p.add_argument("--pull-back", action="store_true", help="take the posts named with --post off the posting service")
        if name == "scene":
            p.add_argument("--show", required=True)
            p.add_argument("--no-upload", action="store_true", help="make and check the still, but do not send it to the video service")
            p.add_argument("--send", action="store_true", help="send the still already made, without making a new one")
        if name == "review":
            p.add_argument("--dry", action="store_true", help="show the moves without saving them")
        if name == "eval":
            p.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
            p.add_argument("--version")
            p.add_argument("--real", action="store_true", help="critic only: score its marks and its hook rules against the pairs of real videos")
            p.add_argument("--grader", help="judge only: which version of the grader's instructions to score (--version names the picker's)")
            p.add_argument("--choose-by", choices=("grader", "picker"), help="planner only: how the idea is chosen")
            p.add_argument("--candidates", type=int, help="planner only: ideas per slot before one is chosen; 1 is the writer alone")
        if name == "climb":
            p.add_argument("--rounds", type=int, default=2)
    a = ap.parse_args(argv)
    desk = config.load(a.file)
    now = datetime.now(timezone.utc)

    if a.cmd in ("eval", "climb", "duel"):
        try:
            return training(a, desk)
        except evals.NoCases as e:
            out(dict(failed=str(e)))
            return 1

    con = db.connect(desk.db_path)
    home = db.get_state(con, "home")
    if home and home != socket.gethostname():       # two copies in use would write, make and send the same week twice
        out(dict(failed=f"the live copy of this account is on {home}; this one is kept only as a record"))
        return 1
    if a.cmd == "init":
        return out(dict(database=str(desk.db_path), pillars_added=db.seed(con, desk, now)))
    db.seed(con, desk, now)
    week = schedule.monday(date.fromisoformat(a.week)) if getattr(a, "week", None) else next_monday(now.date())

    if a.cmd == "scene":
        try:
            if a.send:
                folder = desk.media / "scene" / a.show
                r = dict(show=a.show, picture=str(folder / "scene.png"), media_id=producer.send_scene(con, desk, a.show, folder))
            else:
                r = producer.scene(con, desk, a.show, desk.media / "scene" / a.show, upload=not a.no_upload)
        except (producer.ProduceError, llm.ModelError) as e:
            return out(dict(show=a.show, failed=str(e)))
        if r["media_id"]:
            r["next"] = f"look at the picture; if it is her, put `scene: {r['media_id']}` under the show's presenter in the account file"
        return out(r)
    if a.cmd == "produce":
        done = []
        for pid in a.post:
            try:
                done.append(producer.produce(con, desk, pid, now, only="stills" if a.stills_only else None, reuse=a.reuse_clips, remake=a.remake_clip, cap=a.credit_cap))
            except (producer.ProduceError, llm.ModelError) as e:
                done.append(dict(post=pid, failed=str(e)))
        return out(done)
    if a.cmd == "resume":
        with db.run_lock(desk):
            r = stops.resume(con, desk, a.show, a.platform, now)
        out(r)
        return 1 if r.get("failed") else None
    if a.cmd == "facts":
        with db.run_lock(desk):
            posts = [p for pid in a.post for p in con.execute("SELECT * FROM posts WHERE id=? AND status='ready' AND lead_post IS NULL", (pid,))] if a.post else daily.unchecked(con, now)
            if a.accept:
                if not a.post:
                    ap.error("--accept needs --post")
                for p in posts:
                    facts.save(con, p["id"], dict(facts.of(con, p) or dict(claims=[], problems=[]), passed=True, by="a person", note=a.note))
                return out([dict(post=p["id"], facts="accepted by a person") for p in posts])
            return out(daily.check_facts(con, desk, posts, now))
    if a.cmd == "signals":
        data = signals.read(a.source) if a.source else signals.fetch(desk)
        signals.save(con, data, a.source or "trend-engine", now)
        return out(dict(as_of=data["as_of"], themes=len(data["themes"])))
    if a.cmd == "plan":
        with db.run_lock(desk):
            if a.signals:
                data = signals.read(a.signals)
                signals.save(con, data, a.signals, now)
            else:
                data = signals.latest(con)
                if not data:
                    data = signals.fetch(desk)
                    signals.save(con, data, "trend-engine", now)
            done = [planner.plan_show(con, desk, key, week, data, now) for key in desk.shows if a.show in (None, key)]
            return out(dict(week=week.isoformat(), signals_as_of=data.get("as_of"), shows=done, outbox=outbox.write(con, desk, week.isoformat())))
    if a.cmd == "calendar":
        rows = outbox.week_posts(con, week.isoformat(), outbox.KEPT + ("rejected",))
        return out([dict(id=r["id"], when=r["local_time"], platform=r["platform"], show=r["show"], pillar=r["pillar"], format=r["format"],
                         brand=bool(r["brand"]), status=r["status"], rewrites=r["revisions"], hook=json.loads(r["draft"]).get("hook")) for r in rows])
    if a.cmd in ("accounts", "publish", "results", "approve", "daily"):
        key = zernio.find_key(config.ROOT)
        optional = a.cmd == "daily" or (a.cmd == "publish" and not (a.send or a.pull_back)) or (a.cmd == "approve" and a.reject)     # these can do something without a key
        try:
            service = zernio.Zernio(key) if key or not optional else None
            if a.cmd == "accounts":
                return out(publisher.connections(desk, service, a.make_boards))
            with db.run_lock(desk):
                if a.cmd == "daily":
                    r = daily.run(con, desk, service, send_alerts=mail.sender(desk))
                    out(r)
                    return 1 if r["failed"] else 0
                if a.cmd == "results":
                    r = dict(changed=publisher.follow(con, desk, service, now), posts=publisher.collect(con, service, now))
                elif a.cmd == "approve":
                    r = dict(posts=[publisher.answer(con, service, pid, not a.reject, a.by, a.note, now) for pid in a.post])
                    if service:
                        r["changed"] = publisher.follow(con, desk, service, now)
                elif a.pull_back:
                    r = dict(posts=[publisher.pull_back(con, desk, service, pid, now) for pid in a.post or []])
                else:
                    r = dict(really_sent=a.send, **publisher.send(con, desk, service, now, min(a.days, publisher.AHEAD_DAYS), a.post, a.send))
                    if not service:
                        r["note"] = "no ZERNIO_API_KEY yet, so the accounts were not checked"
                outbox.refresh(con, desk)
                return out(r)
        except zernio.PostingError as e:
            out(dict(failed=str(e)))
            return 1
    if a.cmd == "review":
        with db.run_lock(desk):
            return out(dict(saved=not a.dry, shows=daily.review(con, desk, now, a.dry)))
    if a.cmd == "status":
        return out(dict(
            alerts=[dict(since=x["at"], text=x["text"]) for x in stops.alerts(con)],
            alert_emails="on" if not mail.settings(desk)[1] else f"off, missing: {', '.join(mail.settings(desk)[1])}",
            pillars=[dict(show=r["show"], pillar=r["key"], share=r["share"], status=r["status"]) for r in con.execute("SELECT * FROM pillars ORDER BY show, share DESC")],
            posts={f'{r["week"]} {r["status"]}': r["n"] for r in con.execute("SELECT week, status, COUNT(*) n FROM posts GROUP BY 1,2 ORDER BY 1,2")},
            escalations=[dict(at=r["at"], text=r["text"]) for r in con.execute("SELECT at, text FROM notes WHERE kind='ESCALATE' ORDER BY id DESC LIMIT 10")],
            prompts={lane: llm.prompt(lane)[1] for lane in ("planner", "ideator", "picker", "critic", "facts", "director", "checker", "cover", "judge")}, waiting_for_approval=con.execute("SELECT COUNT(*) FROM posts WHERE status='waiting'").fetchone()[0],
            last_daily_run=next((dict(started=r["started_at"], finished=r["finished_at"], how=r["status"], report=json.loads(r["detail"]))
                                 for r in con.execute("SELECT * FROM runs WHERE lane='daily' ORDER BY id DESC LIMIT 1")), None)))


if __name__ == "__main__":
    sys.exit(main())
