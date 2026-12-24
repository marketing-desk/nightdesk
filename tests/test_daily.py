import json, socket, subprocess
from datetime import timedelta
import pytest
from nightdesk import cli, config, daily, db, llm, producer, publisher, zernio
from test_publisher import NOW, ROOT, Service, add, at, con, desk, finish, status       # con and desk are fixtures

THU = NOW + timedelta(days=4)       # NOW is a Sunday


class Never(Service):
    def decide(self, *a):
        raise AssertionError("the daily run may not answer for a person")


class Maker:
    def __init__(self, credits=0, fail=()):
        self.made, self.caps, self.credits, self.fail = [], {}, credits, fail

    def __call__(self, con, desk, pid, now, cap=None):
        self.made.append(pid)
        self.caps[pid] = cap
        if pid in self.fail:
            raise producer.ProduceError("the pictures did not come")
        post = con.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
        if cap is not None:
            with con:
                db.set_state(con, producer.week_key(now), db.get_state(con, producer.week_key(now), 0) + self.credits)
        finish(desk, pid, post["format"])
        return dict(post=pid, made=["x"])


class Planner:
    def __init__(self):
        self.asked = []

    def __call__(self, con, desk, key, week, data, now):
        self.asked.append((key, week.isoformat()))
        return dict(show=key, week=week.isoformat())


@pytest.fixture
def go(con, desk):
    with con:
        con.execute("INSERT INTO signals(at,source,data) VALUES('','test',?)", (json.dumps(dict(as_of="2026-12-23", themes=[])),))

    def run(service, now=NOW, make=None, plan=None):
        return daily.run(con, desk, service, lambda: now, plan or Planner(), make or Maker())
    return run


def test_it_sleeps_until_an_account_is_connected(con, desk, go):
    add(con, desk, made=False)
    make, plan, s = Maker(), Planner(), Never()
    assert "ZERNIO_API_KEY" in go(None, THU, make, plan)["asleep"]
    s.names = dict(instagram="partyquestions")         # a second account alone does not wake its show
    assert "first account" in go(s, THU, make, plan)["asleep"]
    assert not make.made and not plan.asked and not s.posts
    assert [r["status"] for r in con.execute("SELECT status FROM runs")] == ["asleep", "asleep"]


def test_only_connected_shows_are_worked_on(con, desk, go):
    clip, pin = add(con, desk, made=False), add(con, desk, platform="pinterest", format="pin", made=False)
    make, plan, s = Maker(), Planner(), Never()
    s.names = dict(pinterest="acme")
    go(s, NOW, make, plan)
    assert make.made == [pin] and status(con, pin) == "waiting" and status(con, clip) == "ready"


def test_a_day_makes_what_is_coming_up_and_puts_it_on_hold(con, desk, go):
    soon, far, s, make = add(con, desk, made=False), add(con, desk, days=9, made=False), Never(), Maker()
    r = go(s, make=make)
    assert make.made == [soon] and status(con, soon) == "waiting" and status(con, far) == "ready" and not r["failed"]
    assert r["waiting_for_you"] == 1 and s.state == {"z1": zernio.ON_HOLD}
    go(s, make=make)
    assert make.made == [soon] and len(s.posts) == 1            # a second run the same day does nothing twice


def test_next_week_is_written_from_thursday(con, desk, go):
    plan = Planner()
    for days in (0, 1, 2, 3):
        go(Never(), NOW + timedelta(days=days), plan=plan)
    assert plan.asked == [("party-questions", "2027-01-04"), ("acme-pins", "2027-01-04")]          # Sunday the 3rd; Monday to Wednesday are too early
    go(Never(), THU, plan=plan)
    assert plan.asked[2:] == [("party-questions", "2027-01-11"), ("acme-pins", "2027-01-11")]


def test_no_video_without_a_limit(con, desk, go):
    pid, make = add(con, desk, format="talking_clip", made=False), Maker(150)
    r = go(Never(), make=make)
    assert not make.made and "so no video is made" in r["steps"]["make"][0]["waiting"] and not r["failed"]


def test_video_stays_inside_the_weeks_limit(con, desk, go):
    ids = [add(con, desk, format="talking_clip", made=False, days=d) for d in (1, 2, 3)]
    desk.daily["video_credits_per_week"], make = 200, Maker(150)
    r = go(Never(), make=make)
    assert make.made == ids[:2] and make.caps == {ids[0]: 200, ids[1]: 50}          # the second may only use what is left, and the producer refuses above it
    assert "used up" in r["steps"]["make"][2]["waiting"]
    go(Never(), NOW + timedelta(days=1), make=make)         # a new week, so a new limit
    assert make.made == ids and make.caps[ids[2]] == 200


def test_a_video_already_paid_for_is_never_paid_for_again(con, desk, go):
    pid, make = add(con, desk, format="talking_clip", made=False), Maker(150)
    desk.daily["video_credits_per_week"] = 1000
    with con:
        db.set_state(con, f"video_spent:{pid}", 147)
    assert "a person decides" in go(Never(), make=make)["steps"]["make"][0]["waiting"] and not make.made


def test_pictures_that_keep_failing_are_left_for_a_person(con, desk, go):
    pid = add(con, desk, made=False, days=4)
    make = Maker(fail=(pid,))
    for d in range(4):
        r = go(Never(), NOW + timedelta(days=d), make=make)
    assert make.made == [pid, pid] and "a person decides" in r["steps"]["make"][0]["waiting"]


def test_one_step_failing_does_not_stop_the_rest(con, desk, go):
    done = add(con, desk)

    def broken(*a):
        raise RuntimeError("the writer is down")
    r = go(Never(), NOW, plan=broken)
    assert r["failed"] == ["plan"] and status(con, done) == "waiting"
    assert "the writer is down" in con.execute("SELECT text FROM notes WHERE lane='daily'").fetchone()[0]
    assert con.execute("SELECT status FROM runs").fetchone()[0] == "failed"


def test_nothing_new_is_made_while_nobody_answers(con, desk, go):
    pid, s, make, plan = add(con, desk), Never(), Maker(), Planner()
    go(s)
    new = add(con, desk, days=12, made=False)
    r = go(s, NOW + timedelta(days=11), make, plan)
    assert str(pid) in r["steps"]["paused"] and not make.made and not plan.asked
    s.everyone("scheduled")
    s.time = {i: db.iso(NOW + timedelta(days=13)) for i in s.posts}
    assert "paused" not in go(s, NOW + timedelta(days=11), make, plan)["steps"] and make.made == [new]


def test_the_two_weekly_review_waits_for_two_weeks_of_results(con, desk):
    assert not daily.review_due(con, NOW)
    pid = add(con, desk, days=0)
    con.execute("UPDATE posts SET status='published' WHERE id=?", (pid,))
    con.execute("INSERT INTO results(post_id,observed_at,views) VALUES(?,?,10)", (pid, db.iso(NOW)))
    assert not daily.review_due(con, NOW + timedelta(days=13)) and daily.review_due(con, NOW + timedelta(days=14))
    with con:
        db.set_state(con, "last_review", db.iso(NOW + timedelta(days=14)))
    assert not daily.review_due(con, NOW + timedelta(days=27)) and daily.review_due(con, NOW + timedelta(days=28))


def test_a_copy_that_moved_away_refuses_to_work(tmp_path, capsys):
    (tmp_path / "accounts").mkdir()
    f = tmp_path / "accounts" / "acme.yaml"
    f.write_text((ROOT / "tests" / "account.yaml").read_text())
    c = db.connect(config.load(f).db_path)
    for home, answer in (("another-machine", 1), (socket.gethostname(), None)):
        with c:
            db.set_state(c, "home", home)
        assert cli.main(["status", str(f)]) == answer
    assert "the live copy of this account is on another-machine" in capsys.readouterr().out


def test_on_the_media_machine_itself_no_ssh_is_used(desk, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/x/.venv/bin:/usr/bin:/bin")
    assert producer.remote(desk)[0] == desk.produce["host"]
    desk.produce["hostname"] = socket.gethostname()
    host, base = producer.remote(desk)
    assert host == "" and producer.ssh(host, f"mkdir -p {base} && pwd && echo $PATH").split() == [str(tmp_path.resolve()), "/usr/bin:/bin"]
    (tmp_path / "a.txt").write_text("hello")
    producer.copy([str(tmp_path / "a.txt")], f"{host}:{base}/")
    producer.copy(f"{host}:{base}/a.txt", str(tmp_path / "b.txt"))
    assert (tmp_path / "b.txt").read_text() == "hello"
    with pytest.raises(producer.ProduceError):
        producer.copy(f"{host}:{base}/none.txt", str(tmp_path))


def test_nothing_is_made_or_sent_before_its_facts_are_checked(con, desk, go, monkeypatch):
    new, done = add(con, desk, made=False, facts=None), add(con, desk, days=2, facts=None)
    works = llm.search

    def broken(*a, **k):
        raise llm.ModelError("no answer")
    monkeypatch.setattr(llm, "search", broken)
    s, make = Never(), Maker()
    r = go(s, make=make)
    assert "facts" in r["failed"] and not make.made and not s.posts
    monkeypatch.setattr(llm, "search", works)
    assert not go(s, make=make)["failed"] and make.made == [new] and status(con, new) == status(con, done) == "waiting"
