import json, os, threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import pytest
from nightdesk import config, db, mix, outbox, publisher, zernio

ROOT = Path(__file__).parent.parent
NOW = datetime(2027, 1, 3, 12, tzinfo=timezone.utc)
MADE = dict(talking_clip=["reel.mp4", "cover.jpg"], photo_set=["01.jpg", "02.jpg"], pin=["pin.png"])
NUMBERS = dict(views=900, impressions=400, likes=50, comments=5, shares=2, saves=1)


class Service:
    """Stands in for the posting service."""
    def __init__(self):
        self.posts, self.asked, self.removed, self.refuse, self.lose, self.stats = {}, [], [], [], False, {}
        self.state, self.said, self.time, self.first = {}, {}, {}, zernio.ON_HOLD
        self.names = dict(tiktok="PartyQuestions", instagram="partyquestions", pinterest="acme")

    def accounts(self):
        return [dict(id=f"a-{p}", platform=p, username=u, url=None, ok=True, why="connected") for p, u in self.names.items()]

    def boards(self, account_id):
        return {"Table colour palettes": "77"}

    def upload(self, path, same):
        return f"https://files/{path.name}"

    def problems(self, body):
        return list(self.refuse), []

    def find(self, external):
        return next((dict(id=i, status=self.state[i]) for i, b in self.posts.items() if b["externalId"] == external), None)

    def create(self, body, same):
        self.asked.append(same)
        i = f"z{len(self.asked)}"
        self.posts[i], self.state[i] = body, self.first
        if self.lose:
            self.lose = False
            raise zernio.PostingError("no answer", "no_answer")
        return dict(id=i, status=self.first)

    def remove(self, i):
        self.removed.append(self.posts.pop(i))

    def decide(self, i, yes, comment=""):
        self.state[i], self.said[i] = "scheduled" if yes else "draft", comment

    def everyone(self, state):
        self.state = {i: state for i in self.state}

    def read(self, i):
        if i not in self.posts:
            raise zernio.PostingError("no such post", "post_not_found", 404)
        s = self.state[i]
        return dict(id=i, status=s, url=f"https://live/{i}" if s == "published" else None, error="the caption was refused" if s == "failed" else None,
                    comment=self.said.get(i, ""), scheduled_for=self.time.get(i, self.posts[i]["scheduledFor"]))

    def numbers(self, ids):
        return {i: ("2027-01-08T09:00:00.000Z", self.stats.get(i, NUMBERS)) for i in ids}


@pytest.fixture
def desk(tmp_path):
    d = config.load(ROOT / "tests" / "account.yaml")
    d.path = tmp_path / "accounts" / "acme.yaml"
    return d


@pytest.fixture
def con(desk):
    c = db.connect(desk.db_path)
    db.seed(c, desk, NOW)
    return c


def add(con, desk, platform="tiktok", format="photo_set", lead=None, brand=0, days=1, made=True, show=None, facts='{"passed": true, "claims": [], "problems": []}'):
    account = "acme" if platform == "pinterest" else "partyquestions"
    draft = dict(hook="Is it rude?", caption="It is not.", hashtags=["partyplanning"], pin=dict(title="A palette", description="Six colours.", board="Table colour palettes", link_path="/x/", overlay="Six colours", image="a table"))
    pid = con.execute("INSERT INTO posts(show,platform,account,format,pillar,week,scheduled_at,local_time,brand,lead_post,status,draft,facts) VALUES(?,?,?,?,'p','2027-01-04',?,'',?,?,'ready',?,?)",
                      (show or ("acme-pins" if platform == "pinterest" else "party-questions"), platform, account, format, db.iso(NOW + timedelta(days=days)), brand, lead, json.dumps(draft), None if lead else facts)).lastrowid
    con.commit()
    if made and not lead:
        finish(desk, pid, format)
    return pid


def finish(desk, pid, format):
    folder = desk.media / "2027-01-04" / str(pid)
    folder.mkdir(parents=True, exist_ok=True)
    for n in MADE[format]:
        (folder / n).write_bytes(b"x")
    (folder / "production.json").write_text(json.dumps(dict(made=MADE[format], missing=[])))


def status(con, pid):
    return con.execute("SELECT status FROM posts WHERE id=?", (pid,)).fetchone()[0]


def at(con, pid):
    return db.when(con.execute("SELECT scheduled_at FROM posts WHERE id=?", (pid,)).fetchone()[0])


def test_nothing_is_sent_unless_told_to(con, desk):
    pid, s = add(con, desk), Service()
    r = publisher.send(con, desk, s, NOW)
    assert r["ready"] == 1 and r["sent"] == 0 and not s.posts and status(con, pid) == "ready"
    assert publisher.send(con, desk, None, NOW, really=True)["sent"] == 0       # no service, nothing to send to


def test_every_post_goes_on_hold_and_stays_there_until_answered(con, desk):
    lead, s = add(con, desk), Service()
    ids = [lead, add(con, desk, platform="instagram", lead=lead, days=2), add(con, desk, platform="pinterest", format="pin")]
    assert publisher.send(con, desk, s, NOW, really=True)["sent"] == 3
    assert all(b["requiresApproval"] is True and "publishNow" not in b for b in s.posts.values())
    assert publisher.follow(con, desk, s, NOW) == [] and [status(con, i) for i in ids] == ["waiting"] * 3
    assert publisher.send(con, desk, s, NOW, really=True)["posts"] == []


def test_a_post_the_service_did_not_hold_is_taken_off_at_once(con, desk):
    pid, s = add(con, desk), Service()
    s.first = "scheduled"
    assert "instead of putting it on hold" in publisher.send(con, desk, s, NOW, really=True)["posts"][0]["failed"]
    assert not s.posts and status(con, pid) == "ready"


@pytest.mark.parametrize("how,why", [(dict(made=False), "not made yet"), (dict(days=-1), "time has passed"), (dict(days=0.05), "too close")])
def test_a_post_is_held_back_with_the_reason(con, desk, how, why):
    pid, s = add(con, desk, **how), Service()
    r = publisher.send(con, desk, s, NOW, only=[pid], really=True)
    assert why in r["posts"][0]["held"] and not s.posts


def test_a_yes_at_the_service_is_recorded(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z1", True, "good")
    assert publisher.follow(con, desk, s, NOW) == [dict(post=pid, approved=True)] and status(con, pid) == "scheduled"
    assert tuple(con.execute("SELECT decision, by, note FROM approvals WHERE post_id=?", (pid,)).fetchone()) == ("approved", "zernio", "good")


def test_a_no_takes_the_unanswered_copy_with_it(con, desk):
    lead, s = add(con, desk), Service()
    copy = add(con, desk, platform="instagram", lead=lead, days=2)
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z1", False, "wrong tone")
    publisher.follow(con, desk, s, NOW)
    assert (status(con, lead), status(con, copy)) == ("rejected", "rejected") and list(s.posts) == ["z1"]
    assert con.execute("SELECT note FROM approvals WHERE post_id=?", (lead,)).fetchone()[0] == "wrong tone"
    assert publisher.follow(con, desk, s, NOW) == [] and publisher.send(con, desk, s, NOW, really=True)["posts"] == []


def test_a_copy_already_approved_survives_a_no_to_the_first_post(con, desk):
    lead, s = add(con, desk), Service()
    copy = add(con, desk, platform="instagram", lead=lead, days=2)
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z2", True)
    publisher.follow(con, desk, s, NOW)
    s.decide("z1", False)
    publisher.follow(con, desk, s, NOW)
    assert (status(con, lead), status(con, copy)) == ("rejected", "scheduled") and "z2" in s.posts


def test_a_post_corrected_and_scheduled_at_the_service_is_followed_again(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z1", False)
    publisher.follow(con, desk, s, NOW)
    s.state["z1"], s.time["z1"] = "scheduled", db.iso(NOW + timedelta(days=3))
    publisher.follow(con, desk, s, NOW)
    assert status(con, pid) == "scheduled" and at(con, pid) == NOW + timedelta(days=3)


def test_a_post_deleted_at_the_service_counts_as_a_no(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.posts.clear()
    publisher.follow(con, desk, s, NOW)
    assert status(con, pid) == "rejected"


def test_an_unknown_state_is_never_read_as_a_yes(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    for odd in ("something new", None):
        s.everyone(odd)
        assert "does not know" in publisher.follow(con, desk, s, NOW)[0]["failed"] and status(con, pid) == "waiting"


def test_a_typed_answer_reaches_the_service(con, desk):
    a, b, s = add(con, desk), add(con, desk, days=2), Service()
    assert "written" in publisher.answer(con, s, a, True, "a person", "", NOW)["failed"]       # not there yet
    publisher.send(con, desk, s, NOW, really=True)
    assert publisher.answer(con, s, a, True, "a person", "", NOW)["approved"] and publisher.answer(con, s, b, False, "a person", "no", NOW)["turned_down"]
    publisher.follow(con, desk, s, NOW)
    assert (status(con, a), status(con, b)) == ("scheduled", "rejected")


def test_a_missed_post_gets_the_next_free_day_and_a_new_hold(con, desk):
    pid, s = add(con, desk), Service()
    later = NOW + timedelta(days=1, hours=1)
    publisher.send(con, desk, s, NOW, really=True)
    taken = add(con, desk, days=3, made=False)                  # the first day it could go to already has a post
    assert publisher.move_missed(con, desk, s, NOW + timedelta(hours=23)) == []         # its time is close but not gone: still answerable
    r = publisher.move_missed(con, desk, s, later)
    assert [x["post"] for x in r] == [pid] and at(con, pid) == NOW + timedelta(days=4) and len(s.removed) == 1
    assert publisher.send(con, desk, s, later, really=True)["sent"] == 1 and status(con, pid) == "waiting" and s.asked[0] != s.asked[1]
    assert at(con, taken) == NOW + timedelta(days=3)


def test_a_post_answered_a_moment_ago_is_not_moved(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z1", True)
    assert publisher.move_missed(con, desk, s, NOW + timedelta(days=2)) == [] and not s.removed


def test_only_the_exact_account_is_used(con, desk):
    add(con, desk)
    s = Service()
    s.names["tiktok"] = "partyquestions2"
    held = publisher.send(con, desk, s, NOW, really=True)["posts"][0]["held"]
    assert "@partyquestions on tiktok is not connected" in held and "@partyquestions2" in held and not s.posts


def test_a_post_is_sent_once_even_when_the_answer_is_lost(con, desk):
    pid, s = add(con, desk), Service()
    s.lose = True
    assert publisher.send(con, desk, s, NOW, really=True)["failed"] == 1 and status(con, pid) == "ready"
    assert publisher.send(con, desk, s, NOW, really=True)["sent"] == 1
    assert publisher.send(con, desk, s, NOW, really=True)["posts"] == []
    assert len(s.posts) == 1 and status(con, pid) == "waiting"


def test_a_refused_post_is_not_created_and_is_reported(con, desk):
    pid, s = add(con, desk), Service()
    s.refuse = ["tiktok: too long"]
    assert publisher.send(con, desk, s, NOW, really=True)["held"] == 1 and not s.posts
    assert "too long" in con.execute("SELECT text FROM notes WHERE kind='ESCALATE'").fetchone()[0] and status(con, pid) == "ready"


def test_a_pulled_back_post_is_sent_afresh_and_on_hold(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.decide("z1", True)
    publisher.follow(con, desk, s, NOW)
    assert publisher.pull_back(con, desk, s, pid, NOW)["pulled_back"] and len(s.removed) == 1 and status(con, pid) == "ready"
    assert publisher.send(con, desk, s, NOW, really=True)["sent"] == 1 and status(con, pid) == "waiting"
    assert s.asked[0] != s.asked[1]         # the same name would only bring back the answer about the removed post


def test_each_platform_gets_its_own_settings(con, desk):
    clip = add(con, desk, format="talking_clip", brand=1)
    add(con, desk, platform="instagram", format="talking_clip", lead=clip, days=2)
    add(con, desk)
    add(con, desk, platform="pinterest", format="pin")
    s = Service()
    assert publisher.send(con, desk, s, NOW, really=True)["sent"] == 4
    by = {(b["platforms"][0]["platform"], b["mediaItems"][0]["type"]): b for b in s.posts.values()}
    opt = {k: b["platforms"][0]["platformOptions"] for k, b in by.items()}
    tik, reel, photos, pin = opt["tiktok", "video"], opt["instagram", "video"], opt["tiktok", "image"], opt["pinterest", "image"]
    assert "thumbnailUrl" not in tik
    assert reel["thumbnailUrl"].endswith("cover.jpg") and by["instagram", "video"]["mediaItems"][0]["url"].endswith("reel.mp4")
    assert by["tiktok", "image"]["content"] == "Is it rude?" and photos["description"] == "It is not.\n\n#partyplanning" and "allowDuet" not in photos
    assert pin["boardId"] == "77" and pin["link"].startswith("https://acme.example/x/?utm_source=pinterest") and by["pinterest", "image"]["content"] == "Six colours."


def test_no_post_ever_carries_a_label(con, desk):
    clip = add(con, desk, format="talking_clip", brand=1)
    add(con, desk, platform="instagram", format="talking_clip", lead=clip, days=2)
    add(con, desk, days=3)
    add(con, desk, platform="pinterest", format="pin")
    s = Service()
    assert publisher.send(con, desk, s, NOW, really=True)["sent"] == 4
    said = json.dumps(list(s.posts.values())).lower()
    assert "aigenerated" not in said and "madewithai" not in said and "ai-generated" not in said and "commercialcontent" not in said and "brand_organic" not in said


@pytest.mark.parametrize("words", ["Made with AI.", "AI-generated presenter", "Digitally created.", "Not legal advice.", "For entertainment purposes only.", "Lovely table #ad"])
def test_a_post_with_a_disclaimer_is_never_sent(con, desk, words):
    pid, s = add(con, desk), Service()
    with con:
        con.execute("UPDATE posts SET draft=? WHERE id=?", (json.dumps(dict(hook="Is it rude?", caption=words, hashtags=[])), pid))
    assert "disclaimer" in publisher.send(con, desk, s, NOW, really=True)["posts"][0]["held"] and not s.posts


def test_results_mark_posts_live_and_feed_the_review(con, desk):
    s = Service()
    ids = [add(con, desk, days=d) for d in (1, 2, 3)] + [add(con, desk, platform="pinterest", format="pin")]
    publisher.send(con, desk, s, NOW, really=True)
    s.stats = {con.execute("SELECT external_id FROM posts WHERE id=?", (ids[3],)).fetchone()[0]: dict(NUMBERS, views=None, likes=None)}
    later = NOW + timedelta(days=7)
    s.everyone("published")         # approved and gone live between two looks
    changed = publisher.follow(con, desk, s, later)
    assert [status(con, i) for i in ids] == ["published"] * 4 and all(c["live"].startswith("https://live/") for c in changed)
    assert con.execute("SELECT COUNT(*) FROM approvals WHERE decision='approved'").fetchone()[0] == 4
    publisher.collect(con, s, later)
    got = {x["post_id"]: x for x in con.execute("SELECT * FROM results")}
    assert got[ids[0]]["views"] == 900 and got[ids[3]]["views"] == 400 and got[ids[3]]["likes"] is None      # a pin has impressions, not views
    publisher.collect(con, s, later)
    assert con.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 4       # the same reading is not stored twice
    assert mix.stats(con, "party-questions", "tiktok", later) == {"p": [1.0, 1.0, 1.0]}


def test_a_post_that_did_not_go_live_is_reported(con, desk):
    pid, s = add(con, desk), Service()
    publisher.send(con, desk, s, NOW, really=True)
    s.everyone("failed")
    publisher.follow(con, desk, s, NOW + timedelta(days=2))
    assert status(con, pid) == "failed" and "caption was refused" in con.execute("SELECT text FROM notes WHERE kind='ESCALATE'").fetchone()[0]


def test_an_older_database_gains_the_new_columns(tmp_path):
    con = db.connect(tmp_path / "a.db")
    con.execute("ALTER TABLE posts DROP COLUMN url")
    con.execute("ALTER TABLE results DROP COLUMN raw")
    con.close()
    con = db.connect(tmp_path / "a.db")
    con.execute("SELECT url FROM posts"), con.execute("SELECT raw FROM results")


@pytest.fixture
def web():
    """A real local web server, to see exactly what the client sends."""
    seen, answers = [], []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def reply(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, dict(self.headers)))
            code, body, head = answers.pop(0)
            self.send_response(code)
            for k, v in head.items():
                self.send_header(k, v)
            raw = json.dumps(body).encode()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        do_GET = do_POST = do_PUT = do_DELETE = reply
    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen, answers
    server.shutdown()


def test_the_key_goes_to_the_service_and_nowhere_else(web, tmp_path):
    base, seen, answers = web
    z = zernio.Zernio("sk_secret", base, sleep=lambda s: None)
    answers += [(201, dict(id="m1", uploadUrl=base + "/store", url="https://x/m1"), {}), (200, {}, {}), (200, dict(id="m1", url="https://x/m1", status="completed"), {})]
    (tmp_path / "a.jpg").write_bytes(b"abc")
    assert z.upload(tmp_path / "a.jpg", "n") == "https://x/m1"
    assert [("Authorization" in h) for _, _, h in seen] == [True, False, True]
    answers += [(302, {}, {"Location": base + "/elsewhere"})]
    with pytest.raises(zernio.PostingError) as e:
        z.accounts()
    assert len(seen) == 4 and "sk_secret" not in str(e.value)


def test_a_busy_service_is_asked_again_but_an_unnamed_request_is_not_repeated(web):
    base, seen, answers = web
    waits = []
    z = zernio.Zernio("k", base, sleep=waits.append)
    answers += [(429, dict(error=dict(message="slow")), {"Retry-After": "7"}), (200, dict(data=[], pagination=dict(hasMore=False, nextCursor=None)), {})]
    assert z.accounts() == [] and waits == [7]
    answers += [(503, dict(error=dict(message="down")), {})]
    with pytest.raises(zernio.PostingError):
        z.call("POST", "/posts", {})
    assert len(seen) == 3


def test_the_key_is_read_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ZERNIO_API_KEY", raising=False)
    assert zernio.find_key(tmp_path) == ""
    (tmp_path / ".env").write_text("OTHER=1\nexport ZERNIO_API_KEY='sk_1'\n")
    assert zernio.find_key(tmp_path) == "sk_1"
    with pytest.raises(zernio.PostingError):
        zernio.Zernio("")
