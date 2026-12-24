import json, subprocess
from datetime import timedelta
import pytest
from nightdesk import cli, daily, db, facts, llm, planner, producer, publisher
from nightdesk.llm import search as real_search       # taken before conftest.py replaces it
from test_desk import NOW, WEEK, FakeModel, con, data, desk       # con, data and desk are fixtures

URL = "https://www.example.com/etiquette/save-the-dates"


def claim(verdict="supported", source=URL, text="a claim", **more):
    return dict(dict(claim=text, verdict=verdict, source=source, says="what it says", fix="" if verdict == "supported" else "the right number", date="", weekday=""), **more)


def finds(*claims, urls=(URL,)):
    return lambda *a, **k: (dict(claims=[dict(c) for c in claims]), set(urls))


DRAFT = dict(hook="h", premise="the writer's reason", clips=[dict(seconds=8, say="Mail them in May.", doing="d", setting="s")], caption="c", hashtags=["tagword"], comment_prompt="q")


def test_a_claim_needs_a_page_the_search_really_found(desk):
    assert facts.check(desk, DRAFT, "", finds())["passed"]                   # nothing stated as fact, nothing to look up
    assert facts.check(desk, DRAFT, "", finds(claim(source="http://example.com/etiquette/save-the-dates/?utm=1")))["passed"]     # the same page
    for made_up in ("https://www.example.com/another-page", "", "the usual etiquette"):
        f = facts.check(desk, DRAFT, "", finds(claim(source=made_up)))
        assert not f["passed"] and f["claims"][0]["verdict"] == "not_found"
    for verdict in ("wrong", "disputed", "not_found"):
        f = facts.check(desk, DRAFT, "", finds(claim(), claim(verdict)))
        assert not f["passed"] and [p["rule"] for p in f["problems"]] == ["fact"] and f["problems"][0]["fix"] == "the right number"


@pytest.mark.parametrize("day,said,right", [("2027-10-09", "Saturday", True), ("2027-10-10", "Saturday", False)])
def test_days_of_the_week_are_worked_out_not_looked_up(desk, day, said, right):
    for verdict in ("supported", "wrong", "not_found"):         # whatever the model thinks
        f = facts.check(desk, DRAFT, "", finds(claim(verdict, source="", date=day, weekday=said)))
        assert f["passed"] is right
    assert right or "Sunday" in f["problems"][0]["detail"]


def test_the_checker_sees_the_words_viewers_see(desk):
    seen = {}

    def look(system, message, model, schema):
        seen.update(message)
        return dict(claims=[]), set()
    facts.check(desk, DRAFT, "Monday", look)
    text = json.dumps(seen["post"])
    assert "Mail them in May." in text and "the writer's reason" not in text and "tagword" not in text


def lines(*x):
    return "\n".join(json.dumps(i) for i in x)


def test_only_pages_from_a_real_search_count(monkeypatch):
    use = lambda i, name: dict(type="assistant", message=dict(content=[dict(type="tool_use", id=i, name=name, input={})]))
    back = lambda i, text, **k: dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id=i, content=text, **k)]))
    done = dict(type="result", is_error=False, structured_output=dict(claims=[]))
    out = lines(use("a", "WebSearch"), back("a", 'Links: [{"title":"t","url":"https://real.example/a"}]'), use("b", "StructuredOutput"), back("b", "https://invented.example/b"),
                use("c", "WebSearch"), back("c", "https://error.example/c", is_error=True), dict(type="assistant", message=dict(content=[dict(type="text", text="https://said.example/d")])), done)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    assert real_search("s", {}, "m", {}) == (dict(claims=[]), {"https://real.example/a"})
    for bad in ("", "not json", lines(dict(done, is_error=True, result="limit")), lines(dict(type="result", is_error=False))):
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, bad, ""))
        with pytest.raises(llm.ModelError):
            real_search("s", {}, "m", {})


# ---- while planning

def plan(con, desk, data, model=None):
    return planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model or FakeModel())


def test_a_wrong_fact_goes_back_to_the_writer(con, desk, data, monkeypatch):
    left = [1]

    def look(*a, **k):
        if left and left.pop():
            return dict(claims=[claim("wrong", text="six weeks before")]), {URL}
        return dict(claims=[claim()]), {URL}
    monkeypatch.setattr(llm, "search", look)
    model = FakeModel()
    r = plan(con, desk, data, model)
    assert r["ready"] == 5 and r["rewrites"] == 1
    problem = next(m["fix"] for m in model.calls if m.get("fix"))[0]["problems"][0]
    assert problem["rule"] == "fact" and "six weeks before" in problem["detail"] and problem["fix"] == "the right number"
    leads = con.execute("SELECT * FROM posts WHERE lead_post IS NULL").fetchall()
    assert all(json.loads(p["facts"])["claims"][0]["source"] == URL for p in leads)      # the page is kept with the post
    copy = con.execute("SELECT * FROM posts WHERE lead_post IS NOT NULL").fetchone()
    assert facts.why_not(con, copy) is None


def test_a_slot_whose_facts_never_check_out_is_left_empty(con, desk, data, monkeypatch):
    monkeypatch.setattr(llm, "search", finds(claim("wrong")))
    assert plan(con, desk, data)["ready"] == 0


def broken(*a, **k):
    raise llm.ModelError("no answer")


def test_a_look_up_that_breaks_off_keeps_the_post_but_holds_it(con, desk, data, monkeypatch):
    monkeypatch.setattr(llm, "search", broken)
    assert plan(con, desk, data)["ready"] == 5
    for post in con.execute("SELECT * FROM posts").fetchall():
        assert facts.why_not(con, post) == "its facts have not been checked"
        if not post["lead_post"]:
            with pytest.raises(producer.ProduceError, match="not been checked"):
                producer.produce(con, desk, post["id"], NOW)


# ---- posts already kept

def kept(con, desk, data):
    with con:
        con.execute("INSERT INTO signals(at,source,data) VALUES('','test',?)", (json.dumps(data),))
    plan(con, desk, data)
    with con:
        con.execute("UPDATE posts SET facts=NULL")
    return daily.unchecked(con, NOW)


def test_unchecked_posts_are_looked_up_later(con, desk, data, monkeypatch):
    posts = kept(con, desk, data)
    assert len(posts) == 5
    monkeypatch.setattr(llm, "search", broken)
    assert all(r["failed"] for r in daily.check_facts(con, desk, posts, NOW, FakeModel())) and len(daily.unchecked(con, NOW)) == 5
    monkeypatch.setattr(llm, "search", finds(claim()))
    assert {r["facts"] for r in daily.check_facts(con, desk, posts, NOW, FakeModel())} == {"checked"} and not daily.unchecked(con, NOW)


def test_a_wrong_kept_post_is_corrected_with_its_copy(con, desk, data, monkeypatch):
    post, answers = kept(con, desk, data)[0], [claim("wrong"), claim()]
    monkeypatch.setattr(llm, "search", lambda *a, **k: (dict(claims=[answers.pop(0)]), {URL}))
    model = FakeModel()
    model.n = 50        # so the correction reads differently
    assert daily.check_facts(con, desk, [post], NOW, model)[0]["facts"] == "corrected"
    lead, copy = [json.loads(r["draft"]) for r in con.execute("SELECT draft FROM posts WHERE id=? OR lead_post=? ORDER BY id", (post["id"], post["id"]))]
    assert lead == copy != json.loads(post["draft"]) and facts.why_not(con, post) is None
    assert con.execute("SELECT hook FROM ideas WHERE id=?", (post["idea_id"],)).fetchone()[0] == lead["hook"]
    assert any(f"# {lead['hook']}\n" in f.read_text() for f in (desk.outbox / post["week"]).glob(f"*-{post['id']}.md"))


def test_a_kept_post_that_cannot_be_corrected_is_turned_down(con, desk, data, monkeypatch):
    post = kept(con, desk, data)[0]
    monkeypatch.setattr(llm, "search", finds(claim("wrong")))
    assert daily.check_facts(con, desk, [post], NOW, FakeModel())[0]["facts"] == "turned down"
    assert {r["status"] for r in con.execute("SELECT status FROM posts WHERE id=? OR lead_post=?", (post["id"], post["id"]))} == {"rejected"}


def test_a_post_already_made_is_never_reworded(con, desk, data, monkeypatch):
    post = kept(con, desk, data)[0]
    folder = desk.media / post["week"] / str(post["id"])
    folder.mkdir(parents=True)
    (folder / "production.json").write_text("{}")
    monkeypatch.setattr(llm, "search", finds(claim("wrong")))
    assert "a person decides" in daily.check_facts(con, desk, [post], NOW, FakeModel())[0]["facts"]
    now = con.execute("SELECT * FROM posts WHERE id=?", (post["id"],)).fetchone()
    assert now["status"] == "ready" and now["draft"] == post["draft"] and "did not check out" in facts.why_not(con, now)
    assert not daily.unchecked(con, NOW) or post["id"] not in [p["id"] for p in daily.unchecked(con, NOW)]


def test_a_correction_that_cannot_be_looked_up_is_not_kept(con, desk, data, monkeypatch):
    post, first = kept(con, desk, data)[0], [1]

    def look(*a, **k):
        return finds(claim("wrong"))() if first and first.pop() else broken()
    monkeypatch.setattr(llm, "search", look)
    assert "tried again" in daily.check_facts(con, desk, [post], NOW, FakeModel())[0]["failed"]
    now = con.execute("SELECT * FROM posts WHERE id=?", (post["id"],)).fetchone()
    assert now["draft"] == post["draft"] and now["facts"] is None and now["status"] == "ready"
