import json, threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
from nightdesk import config, daily, db, mail, publisher, stops
from test_daily import Maker, Never, Planner, go                  # go is a fixture
from test_publisher import NOW, Service, add, con, desk, status   # con and desk are fixtures

SHOW = "party-questions"


def past(con, desk, views, platform="tiktok", start=60, state="published", seen=3.2):
    """Posts that went live one a day, oldest first, each with its views after three days."""
    ids = []
    for i, v in enumerate(views):
        at = NOW - timedelta(days=start - i)
        pid = add(con, desk, platform=platform, made=False)
        with con:
            con.execute("UPDATE posts SET status=?, scheduled_at=? WHERE id=?", (state, db.iso(at), pid))
            if v is not None:
                con.execute("INSERT INTO results(post_id,observed_at,views) VALUES(?,?,?)", (pid, db.iso(at + timedelta(days=seen)), v))
        ids.append(pid)
    return ids


def why(con, platform="tiktok", now=NOW):
    return stops.reason(con, SHOW, platform, now)


def test_two_failed_posts_in_a_row_stop_an_account(con, desk):
    past(con, desk, [None], state="failed", start=9)
    assert not why(con)
    past(con, desk, [500], start=8)
    past(con, desk, [None], state="failed", start=7)
    assert not why(con)                                     # one went live in between
    past(con, desk, [None], state="failed", start=6)
    assert "last 2 posts did not go live" in why(con) and not why(con, "instagram")


@pytest.mark.parametrize("last,stop", [([20, 80, 10], True), ([20, 80, 95], False), ([20, 95, 10], False), ([5000, 10, 10], False)])
def test_three_weak_posts_in_a_row_stop_an_account(con, desk, last, stop):
    past(con, desk, [300] * 8 + last)
    assert bool(why(con)) is stop


def test_one_hit_does_not_make_ordinary_posts_look_weak(con, desk):
    past(con, desk, [300] * 7 + [90000, 300, 310, 290])      # against an average these three would be a collapse
    assert not why(con)


def test_a_drop_needs_enough_posts_and_views_to_mean_anything(con, desk):
    past(con, desk, [300] * 7 + [1, 1, 1])
    past(con, desk, [10] * 8 + [0, 0, 0], platform="instagram")
    assert not why(con) and not why(con, "instagram")


def test_posts_are_compared_at_the_same_age(con, desk):
    past(con, desk, [300] * 8)
    fresh = past(con, desk, [5, 5, 5], start=2, seen=0.5)      # live for half a day
    assert not why(con)
    with con:
        con.executemany("INSERT INTO results(post_id,observed_at,views) VALUES(?,?,9000)", [(p, db.iso(NOW + timedelta(days=30))) for p in fresh])
    assert not why(con)                                     # a month old when first read again: still not comparable


def test_a_paused_account_gets_nothing_until_a_person_resumes_it(con, desk, go):
    past(con, desk, [None, None], state="failed", start=5)
    soon, unmade = add(con, desk, days=5), add(con, desk, days=6, made=False)
    s, make, plan = Never(), Maker(), Planner()
    s.names = dict(tiktok="partyquestions", instagram="partyquestions")
    r = go(s, NOW + timedelta(days=4), make, plan)
    assert not s.posts and not make.made and not plan.asked and "paused" in r["steps"] and len(r["alerts"]) == 1
    assert "desk resume" in r["alerts"][0] and "did not go live" in publisher.held(con, desk, con.execute("SELECT * FROM posts WHERE id=?", (soon,)).fetchone(), NOW)
    assert not r["failed"]                                  # a pause is not a broken run
    assert stops.resume(con, desk, SHOW, "tiktok", NOW)["resumed"] and not stops.alerts(con)
    go(s, make=make)
    assert make.made == [unmade] and status(con, soon) == "waiting" and not stops.stopped(con, SHOW, "tiktok")     # the old failures are not held against it again
    assert stops.resume(con, desk, SHOW, "tiktok", NOW)["failed"] and stops.resume(con, desk, SHOW, "pinterest", NOW)["failed"]


def test_another_show_carries_on(con, desk, go):
    past(con, desk, [None, None], state="failed", start=5)
    pin, plan = add(con, desk, platform="pinterest", format="pin", days=5), Planner()
    go(Never(), NOW + timedelta(days=4), plan=plan)
    assert status(con, pin) == "waiting" and [k for k, _ in plan.asked] == ["acme-pins"]


def test_only_the_paused_account_stops(con, desk, go):
    past(con, desk, [None, None], state="failed", start=5, platform="instagram")
    lead = add(con, desk)
    copy = add(con, desk, platform="instagram", lead=lead, days=2)
    r = go(Never())
    assert status(con, lead) == "waiting" and status(con, copy) == "ready" and "paused" not in r["steps"]


def test_an_account_that_drops_off_raises_one_alert_until_it_is_back(con, desk, go):
    s = Never()
    assert not go(s)["alerts"]
    s.names = {k: v for k, v in s.names.items() if k != "tiktok"}
    for _ in range(3):
        r = go(s)
        assert len(r["alerts"]) == 1 and "@partyquestions on tiktok has lost its connection" in r["alerts"][0]
    assert con.execute("SELECT COUNT(*) FROM notes WHERE kind='ALERT'").fetchone()[0] == 1
    s.names["tiktok"] = "partyquestions"
    assert not go(s)["alerts"]


def test_an_account_never_connected_is_not_a_problem(con, desk, go):
    s = Never()
    s.names = dict(pinterest="acme")
    assert not go(s)["alerts"]


def test_a_broken_step_raises_an_alert_until_it_works(con, desk, go):
    s = Never()
    s.numbers = None
    past(con, desk, [None], start=2)
    with con:
        con.execute("UPDATE posts SET external_id='z9'")
    assert any('"numbers"' in a for a in go(s)["alerts"])
    with con:
        con.execute("DELETE FROM posts")
    assert not go(s)["alerts"]


def test_alerts_are_emailed_once_and_again_if_sending_failed(con, desk):
    stops.alert(con, "x", "@a on tiktok is paused: its last 2 posts did not go live. Look at it.", NOW)
    assert stops.tell(con) == dict(open=1, told=0)          # email is not set up: it stays in the status report
    sent = []

    def broken(*a):
        raise mail.MailError("Resend said 500")
    assert stops.tell(con, broken)["failed"] == "Resend said 500" and not stops.alerts(con)[0]["told"]
    send = lambda *a: sent.append(a)
    assert stops.tell(con, send)["told"] == 1 and stops.tell(con, send)["told"] == 0
    assert sent[0][0] == "Nightdesk: @a on tiktok is paused" and "did not go live" in sent[0][1]
    for k in "yz":
        stops.alert(con, k, f"Problem {k}. More.", NOW)
    stops.tell(con, send)
    assert len(sent) == 2 and sent[1][0] == "Nightdesk: Problem y, and 1 more" and "Problem z" in sent[1][1] and sent[0][2] != sent[1][2]


def test_a_daily_run_emails_its_alerts_only_when_given_a_sender(con, desk, go):
    past(con, desk, [None, None], state="failed", start=5)
    sent = []
    daily.run(con, desk, Never(), lambda: NOW, Planner(), Maker(), send_alerts=lambda *a: sent.append(a))
    assert len(sent) == 1 and "desk resume" in sent[0][1]


def test_the_email_goes_to_one_address_with_the_key_from_the_file(desk, tmp_path, monkeypatch):
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            code, body = (200, b'{"id":"e1"}') if len(got) == 1 else (403, b'{"message":"domain is not verified"}')
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    monkeypatch.setattr(config, "ROOT", tmp_path)
    desk.alerts["key_file"] = str(tmp_path / "keys.env")
    assert mail.sender(desk) is None and mail.settings(desk)[1] == ["RESEND_API_KEY", "ALERT_EMAIL_TO"]
    (tmp_path / "keys.env").write_text("RESEND_API_KEY=re_test\nALERT_EMAIL_TO=wrong@example.com\n")       # the address counts only in the desk's own file
    assert mail.settings(desk)[1] == ["ALERT_EMAIL_TO"]
    (tmp_path / ".env").write_text("ALERT_EMAIL_TO=owner@example.com\n")
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    send = mail.sender(desk, f"http://127.0.0.1:{srv.server_port}")
    assert send("s", "t", "k1") == "e1"
    path, head, body = got[0]
    assert path == "/emails" and body == {"from": desk.alerts["from"], "to": ["owner@example.com"], "subject": "s", "text": "t"}
    assert head["Authorization"] == "Bearer re_test" and head["Idempotency-Key"] == "k1" and head["User-Agent"]
    with pytest.raises(mail.MailError, match="not verified") as e:
        send("s", "t", "k2")
    assert "re_test" not in str(e.value)
    srv.shutdown()


def test_weak_posts_from_before_a_restart_are_not_held_against_it_again(con, desk):
    past(con, desk, [300] * 8 + [20, 20, 20], start=30)
    assert stops.check(con, desk, NOW) and stops.resume(con, desk, SHOW, "tiktok", NOW - timedelta(days=15))["resumed"]
    assert not stops.check(con, desk, NOW)
    past(con, desk, [20, 20, 20], start=12)
    assert stops.check(con, desk, NOW)
