"""An account with no business, no website and no trend data works from start to finish."""
import json, shutil
from datetime import timedelta
import pytest, yaml
from nightdesk import checks, config, critic, daily, db, facts, planner, publisher, schedule, signals
from test_daily import Maker, Never
from test_desk import NOW, ROOT, WEEK, FakeModel
from test_publisher import finish


@pytest.fixture
def plants(tmp_path):
    (tmp_path / "accounts").mkdir()
    return config.load(shutil.copy(ROOT / "examples" / "houseplants.yaml", tmp_path / "accounts"))


def test_it_plans_makes_and_schedules(plants):
    con = db.connect(plants.db_path)
    db.seed(con, plants, NOW)
    data, model = signals.fetch(plants), FakeModel()
    assert data["themes"] == [] and planner.plan_show(con, plants, "leaf-it-alone", WEEK, data, NOW, ask=model)["ready"] == 3
    assert model.calls[0]["brand"] == "" and model.calls[0]["brand_facts"] == [] and "houseplants" in model.calls[0]["audience"]
    assert not any(r["brand"] for r in con.execute("SELECT brand FROM posts"))
    s = Never()
    s.names = dict(tiktok="leafitalone", instagram="leafitalone", youtube="leafitalone")
    for p in con.execute("SELECT * FROM posts WHERE lead_post IS NULL").fetchall():
        folder = plants.media / p["week"] / str(p["id"])
        folder.mkdir(parents=True)
        names = ["reel.mp4", "cover.jpg"] if p["format"] == "talking_clip" else ["01.jpg"]
        for name in names:
            (folder / name).write_bytes(b"x")
        (folder / "production.json").write_text(json.dumps(dict(made=names, missing=[])))
    now = db.when(con.execute("SELECT MIN(scheduled_at) FROM posts").fetchone()[0]) - timedelta(days=1)
    r = daily.run(con, plants, s, lambda: now, lambda *a: dict(), Maker())
    assert not r["failed"] and r["waiting_for_you"] == 8 and all(b["requiresApproval"] for b in s.posts.values())


def test_the_accounts_own_name_may_be_said_when_it_is_not_a_brand(plants):
    d = dict(hook="Your houseplants are not thirsty", clips=[], slides=[], caption="", hashtags=[], comment_prompt="")
    assert "brand_not_due" not in {p["rule"] for p in checks.check(d, dict(format="photo_set", platform="tiktok", brand=False), plants.brand_word)}


def test_a_pin_without_a_site_has_no_link(plants):
    post = dict(platform="pinterest", brand=0, scheduled_at="2027-01-05T00:30:00Z", week="2027-01-04", id=1, show="x")
    body = publisher.request(plants, post, dict(hook="h", pin=dict(title="t", description="d", link_path="/")), "a", {"01.jpg": "https://f/1.jpg"}, "7")
    assert "link" not in body["platforms"][0]["platformOptions"]


@pytest.mark.parametrize("change", [dict(brand="A shop"), dict(audience="")])
def test_a_file_that_is_missing_something_says_so(plants, change):
    plants.path.write_text(yaml.safe_dump({**yaml.safe_load(plants.path.read_text()), **change}))
    with pytest.raises(config.ConfigError):
        config.load(plants.path)


def test_naming_a_brand_that_is_not_there_is_refused(plants):
    raw = yaml.safe_load(plants.path.read_text())
    raw["shows"]["leaf-it-alone"]["pillars"]["house-rules"]["brand"] = "ok"
    plants.path.write_text(yaml.safe_dump(raw))
    with pytest.raises(config.ConfigError, match="has none"):
        config.load(plants.path)


def test_only_videos_go_to_youtube(plants):
    con = db.connect(plants.db_path)
    db.seed(con, plants, NOW)
    slots, _ = schedule.week_slots(con, plants, "leaf-it-alone", WEEK)
    assert {s["format"]: "youtube" in [f["platform"] for f in s["follows"]] for s in slots} == dict(talking_clip=True, photo_set=False)
    post = dict(platform="youtube", brand=0, scheduled_at="2027-01-05T00:30:00Z", week="2027-01-04", id=1, show="x")
    draft = dict(hook="One stem alive. Cut now or wait?", caption="Scratch it first.", hashtags=["#plants"])
    body = publisher.request(plants, post, draft, "a", {"reel.mp4": "https://f/reel.mp4", "cover.jpg": "https://f/cover.jpg"})
    options = body["platforms"][0]["platformOptions"]
    assert options == dict(title=draft["hook"], thumbnailUrl="https://f/cover.jpg", tags=["plants"]) and body["content"].startswith("Scratch it first.")
    assert body["requiresApproval"] and body["mediaItems"] == [dict(type="video", url="https://f/reel.mp4")]
    with pytest.raises(publisher.PostingError):
        publisher.request(plants, post, draft, "a", {"01.jpg": "https://f/1.jpg"})


def test_a_youtube_show_with_a_photo_slot_is_refused(plants):
    raw = yaml.safe_load(plants.path.read_text())
    raw["shows"]["leaf-it-alone"]["lead"] = "youtube"
    plants.path.write_text(yaml.safe_dump(raw))
    with pytest.raises(config.ConfigError, match="only video"):
        config.load(plants.path)
