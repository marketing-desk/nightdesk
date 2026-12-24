import json, sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import pytest, yaml
from nightdesk import checks, config, critic, db, mix, outbox, planner, schedule, signals

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
WEEK = date(2027, 1, 4)
MIX = config.MIX


@pytest.fixture
def desk(tmp_path):
    d = config.load(ROOT / "tests" / "account.yaml")
    d.path = tmp_path / "accounts" / "acme.yaml"       # keeps data and outbox out of the real folders
    return d


@pytest.fixture
def con(desk):
    c = db.connect(desk.db_path)
    db.seed(c, desk, NOW)
    return c


@pytest.fixture
def data():
    return signals.read(ROOT / "tests" / "themes.json")


def good(slot, n=0):
    """A draft that passes every code rule for the slot. n makes each idea different."""
    topics = ["cousin boyfriend plus one", "coworker lunch table invite", "neighbour parking favour", "college roommate silence", "boss retirement speech",
              "stepfather walking aisle", "twin sisters bridesmaid choice", "vegan caterer swap", "rain plan marquee", "shuttle bus timing",
              "flower budget peonies", "band versus playlist", "kids table crayons", "dress code linen", "toast length limit", "cake flavour lemon",
              "photographer second shooter", "welcome drinks Friday", "hotel block deadline", "ring bearer dog"]
    topic = topics[n % len(topics)] + (f" round{n}" if n >= len(topics) else "")
    brand = " Acme sends it by text." if slot["brand"] else ""
    d = dict(slot=slot["slot"], hook=f"The {topic} question", premise=f"Whether the {topic} deserves a place.", clips=[], slides=[],
             pin=dict(title="", description="", image="", overlay="", board="", link_path=""), caption="Short." + brand,
             hashtags=["partyplanning", "guestlist", "2027dinner"], comment_prompt="Yes or no?", source_theme=0)
    if slot["format"] == "talking_clip":
        d["clips"] = [dict(seconds=8, say=f"Here is the {topic} problem and it has no easy answer for anyone.",
                           doing="Stacks place cards.", setting="A dining table by a window.")]
    elif slot["format"] == "photo_set":
        d["slides"] = [dict(image="A table by a window.", text=f"The {topic} question, part {i}") for i in range(4)]
    else:
        d.update(caption="", hashtags=[], comment_prompt="")
        d["pin"] = dict(title=f"The {topic} idea", description=f"About the {topic}. Acme can help.", image="A table by a window.",
                        overlay=f"The {topic}", board=slot.get("board", ""), link_path=slot.get("link_path", "/"))
    return d


class FakeModel:
    """Stands in for the writer and the critic. `bad` maps a slot number to how many times the critic refuses it."""
    def __init__(self, bad=None, same_idea=False):
        self.bad, self.same, self.calls, self.n = dict(bad or {}), same_idea, [], 0

    def __call__(self, system, message, model, schema):
        if "slots" in schema["properties"]:         # the ideator: k short ideas for each slot
            self.ideated = getattr(self, "ideated", 0) + 1
            return dict(slots=[dict(slot=s["slot"], ideas=[dict(hook=f"Idea {i} for slot {s['slot']}", opening_shot="A table.", first_words="Here it is.", premise=f"Premise {i}.")
                                                           for i in range(message["ideas_per_slot"])]) for s in message["slots"]])
        if "note" in schema["properties"] and "stop" in schema["properties"]:       # the grader: a later idea gets a higher mark
            self.graded = getattr(self, "graded", 0) + 1
            return dict({k: 3 for k in schema["required"] if k != "note"}, stop=min(5, 2 + int(message["words_on_screen_at_start"].split()[1])), note="")
        if "hit" in schema["properties"]:           # the picker: always the one whose hook sorts last, so the choice is known
            self.picked = getattr(self, "picked", 0) + 1
            return dict(hit="A" if message["A"]["words_on_screen_at_start"] > message["B"]["words_on_screen_at_start"] else "B", sure=80, why="later idea")
        self.calls.append(message)
        if "items" in schema["properties"]:
            items = []
            for s in message["slots"]:
                if "fix" in message and s["slot"] not in {f["slot"] for f in message["fix"]}:
                    continue
                self.n += 1
                items.append(good(s, 0 if self.same else self.n))
            return dict(items=items)
        hook = message["draft"]["hook"]
        for slot, left in self.bad.items():
            if left and message["slot"].get("_n") == slot:
                pass
        scores = {k: 4 for k in critic.SCORES}
        if self.refuse(message):
            return dict(verdict="REVISE", problems=[dict(rule="weak_hook", detail=hook, fix="be specific")], scores=scores)
        return dict(verdict="SEND", problems=[], scores=scores)

    def refuse(self, message):
        key = message["slot"]["format"]
        if self.bad.get(key, 0) > 0:
            self.bad[key] -= 1
            return True
        return False


# ---- the mix

def rows(**shares):
    return [dict(key=k, share=v, status="active", locked=0, below_since=None) for k, v in shares.items()]


def test_shares_stay_inside_limits_and_add_up():
    new, changes = mix.review(rows(a=0.4, b=0.3, c=0.2, d=0.1), {"a": [3.0] * 12, "d": [0.2] * 12}, {}, MIX, NOW)
    s = {p["key"]: p["share"] for p in new}
    assert abs(sum(s.values()) - 1) < 0.001
    assert all(MIX["min_share"] - 1e-6 <= v <= MIX["max_share"] + 1e-6 for v in s.values())
    assert s["a"] == MIX["max_share"] and s["d"] == MIX["min_share"]       # a winner cannot take over, a loser keeps its floor


def test_a_winner_gains_at_most_one_step():
    new, changes = mix.review(rows(a=0.25, b=0.25, c=0.25, d=0.25), {"a": [4.0] * 24}, {}, MIX, NOW)
    s = {p["key"]: p["share"] for p in new}
    assert 0.25 < s["a"] <= 0.25 + MIX["max_step"] + 1e-6
    assert any(c["key"] == "a" and c["reason"].startswith("raised") for c in changes)


def test_too_few_posts_changes_nothing_without_an_outside_trend():
    new, changes = mix.review(rows(a=0.4, b=0.3, c=0.2, d=0.1), {"a": [9.0] * 5}, {}, MIX, NOW)
    assert changes == []


def test_outside_trend_moves_a_pillar_before_we_have_results():
    new, _ = mix.review(rows(a=0.3, b=0.3, c=0.2, d=0.2), {}, {"c": "rising", "a": "cooling"}, MIX, NOW)
    s = {p["key"]: p["share"] for p in new}
    assert s["c"] > 0.2 and s["a"] < 0.3


def test_phase_down_then_retire():
    p = rows(a=0.4, b=0.3, c=0.3)
    p[2]["below_since"] = db.iso(NOW - timedelta(weeks=5))
    new, changes = mix.review(p, {"c": [0.5] * 8}, {}, MIX, NOW)
    c = next(x for x in new if x["key"] == "c")
    assert c["status"] == "active" and c["share"] < 0.3
    p[2]["below_since"] = db.iso(NOW - timedelta(weeks=9))
    new, changes = mix.review(p, {"c": [0.5] * 8}, {}, MIX, NOW)
    assert next(x for x in new if x["key"] == "c")["status"] == "retired"
    assert abs(sum(x["share"] for x in new if x["status"] == "active") - 1) < 0.001


def test_recovering_pillar_clears_its_clock():
    p = rows(a=0.5, b=0.5)
    p[0]["below_since"] = db.iso(NOW - timedelta(weeks=3))
    new, _ = mix.review(p, {"a": [1.4] * 8}, {}, MIX, NOW)
    assert next(x for x in new if x["key"] == "a")["below_since"] is None


def test_trial_is_promoted_or_dropped_after_six_posts():
    p = rows(a=0.4, b=0.3, c=0.3) + [dict(key="t", share=0.0, status="trial", locked=0, below_since=None)]
    new, _ = mix.review(p, {"t": [2, 0.5, 1.5, 0.4, 1.2, 0.3]}, {}, MIX, NOW)
    t = next(x for x in new if x["key"] == "t")
    assert t["status"] == "active" and abs(t["share"] - MIX["min_share"]) < 0.02
    new, _ = mix.review(p, {"t": [2, 0.5, 0.5, 0.4, 1.2, 0.3]}, {}, MIX, NOW)
    assert next(x for x in new if x["key"] == "t")["status"] == "retired"
    new, changes = mix.review(p, {"t": [2, 3, 4]}, {}, MIX, NOW)
    assert next(x for x in new if x["key"] == "t")["status"] == "trial"


def test_locked_pillar_never_moves():
    p = rows(a=0.4, b=0.3, c=0.3)
    p[0]["locked"] = 1
    new, _ = mix.review(p, {"a": [0.1] * 20, "b": [5.0] * 20}, {}, MIX, NOW)
    assert next(x for x in new if x["key"] == "a")["share"] == 0.4


# ---- who gets which slot

def test_every_pillar_gets_its_share_over_time(con, desk):
    pillars = db.pillars(con, "party-questions")
    counts, since = {}, 4
    for _ in range(40):                                 # 200 posts
        picks, credit, since = schedule.allocate(pillars, 5, desk.mix, 5, since)
        for p in pillars:
            p["credit"] = credit[p["key"]]
        for x in picks:
            counts[x["pillar"]] = counts.get(x["pillar"], 0) + 1
    assert {k: round(v / 200, 2) for k, v in counts.items()} == {"guest-questions": 0.4, "invitations": 0.3, "what-to-do-when": 0.2, "party-tools": 0.1}


def test_brand_is_named_in_at_most_one_post_in_five(con, desk):
    pillars = db.pillars(con, "party-questions")
    flags, since = [], 4
    for _ in range(40):
        picks, credit, since = schedule.allocate(pillars, 5, desk.mix, 5, since)
        for p in pillars:
            p["credit"] = credit[p["key"]]
        flags += [x["brand"] for x in picks]
    assert all(sum(flags[i:i + 5]) <= 1 for i in range(len(flags) - 4))
    assert 0.12 <= sum(flags) / len(flags) <= 0.2
    always = [x for x in picks if x["pillar"] == "party-tools"]
    assert all(x["brand"] for x in always)


def test_trials_take_their_share_only_when_there_is_one(con, desk):
    pillars = db.pillars(con, "party-questions")
    assert abs(sum(schedule.weights(pillars, desk.mix).values()) - 1) < 1e-9
    pillars.append(dict(key="trial-9", share=0.0, status="trial", credit=0, brand="no"))
    w = schedule.weights(pillars, desk.mix)
    assert abs(w["trial-9"] - 0.2) < 1e-9 and abs(sum(w.values()) - 1) < 1e-9


def test_no_two_posts_within_the_hour(con, desk):
    slots, _ = schedule.week_slots(con, desk, "party-questions", WEEK)
    times = [s["at"] for s in slots] + [f["at"] for s in slots for f in s["follows"]]
    for t in times:      # pretend they were all saved
        con.execute("INSERT INTO posts(show,scheduled_at,status) VALUES('x',?,'ready')", (db.iso(t),))
    pins, _ = schedule.week_slots(con, desk, "acme-pins", WEEK)
    every = sorted(times + [s["at"] for s in pins])
    assert len(pins) == 14 and len(slots) == 5
    assert all(b - a >= timedelta(minutes=60) for a, b in zip(every, every[1:]))


def test_slot_times_are_local(con, desk):
    slots, _ = schedule.week_slots(con, desk, "party-questions", WEEK)
    first = slots[0]["at"]
    assert (first.strftime("%a %H:%M"), db.iso(first)) == ("Mon 19:30", "2027-01-05T00:30:00Z")


# ---- ideas

def test_an_idea_cannot_be_used_twice_on_any_show(con):
    a, _ = db.add_idea(con, "show-a", "p", "No plus one for the three-year girlfriend", "Whether a long-term partner you barely know gets a seat.", None, NOW)
    b, earlier = db.add_idea(con, "show-b", "p", "The three-year girlfriend gets no plus one", "Whether a long-term partner you barely know gets a seat.", None, NOW)
    c, _ = db.add_idea(con, "show-b", "p", "Paper or text save the dates", "Which way of sending a save the date is better.", None, NOW)
    assert a and b is None and earlier["id"] == a and c
    d, earlier = db.add_idea(con, "show-b", "p", "Terracotta + sage wedding palette", "Four colours for a table.", None, NOW)
    e, earlier = db.add_idea(con, "show-b", "p", "Terracotta, sage and cream: a six-colour fall palette", "Where each of six colours goes.", None, NOW)
    assert d and e is None and earlier["id"] == d          # the same hook in other words is still a repeat


def test_only_one_show_wins_a_pooled_idea(con):
    con.execute("INSERT INTO ideas(hook,premise,tokens,created_at) VALUES('h','p','[]',?)", (db.iso(NOW),))
    con.commit()
    assert db.claim(con, 1, "a") is True and db.claim(con, 1, "b") is False


# ---- code rules

SLOT = dict(slot=1, format="talking_clip", platform="tiktok", brand=False)


def rules(d, slot=SLOT, boards=()):
    return {p["rule"] for p in checks.check(d, slot, "acme", boards)}


def test_a_clean_draft_passes():
    assert rules(good(SLOT)) == set()


@pytest.mark.parametrize("field,text,rule", [
    ("caption", "Lunch table politics. (AI-generated presenter)", "ai_disclosure"),
    ("caption", "made with AI", "ai_disclosure"),
    ("hashtags", ["partyplanning", "guestlist", "#ai"], "ai_disclosure"),
    ("caption", "Unlock a seamless guest list", "hype"),
    ("caption", "At my wedding nobody replied", "own_story"),
    ("caption", "We used it for the invitations", "own_story"),
    ("caption", "Our fiancé chose", "own_story"),
    ("caption", "Trusted by 10,000 couples", "fake_proof"),
    ("caption", "Acme can do this", "brand_not_due"),
])
def test_words_that_stop_a_draft(field, text, rule):
    d = good(SLOT)
    d[field] = text
    assert rule in rules(d)


def test_a_year_is_not_a_user_count():
    d = good(SLOT)
    d["caption"] = "For 2027 couples and 2027 brides."
    assert "fake_proof" not in rules(d)
    d["caption"] = "Loved by 2,000 couples."
    assert "fake_proof" in rules(d)


def test_opinions_are_not_an_own_story():
    d = good(SLOT)
    d["caption"] = "I'd invite her. My answer is yes, and our comments will disagree."
    assert "own_story" not in rules(d)


def test_clip_rules():
    d = good(SLOT)
    d["clips"] = [dict(seconds=8, say="word " * 40, doing="Holds her phone up.", setting="x")]
    assert {"pace", "phone_in_shot"} <= rules(d)
    d["clips"] = [dict(seconds=12, say="word " * 26, doing="x", setting="x")]
    assert "clip_length" in rules(d)
    d["clips"] = [dict(seconds=8, say="word " * 22, doing="x", setting="x")]        # 2.75 a second: she drops words at that speed
    assert "pace" in rules(d)
    d["clips"] = [dict(seconds=8, say="word " * 20, doing="x", setting="x")]
    assert "pace" not in rules(d)
    d["clips"] = [dict(seconds=8, say="So here is a question about the guest list that nobody wants to answer out loud.", doing="x", setting="x")]
    assert "opener" in rules(d)


def test_brand_post_must_name_the_brand():
    assert "brand_missing" in rules(good(SLOT), dict(SLOT, brand=True))
    assert rules(good(dict(SLOT, brand=True)), dict(SLOT, brand=True)) == set()


def test_pin_rules():
    slot = dict(slot=1, format="pin", platform="pinterest", brand=True, board="Boards", link_path="/")
    assert rules(good(slot), slot, ["Boards"]) == set()
    d = good(slot)
    d["pin"].update(board="Other", link_path="https://elsewhere.example")
    assert {"pin_board", "pin_link"} <= rules(d, slot, ["Boards"])


def test_pictures_may_not_be_asked_for_readable_text():
    d = good(dict(SLOT, format="photo_set"))
    d["slides"][0]["image"] = "A card with text that says Save the Date in gold."
    assert "generated_text" in rules(d, dict(SLOT, format="photo_set"))


# ---- a planned week

def test_a_week_is_planned_once_with_no_idea_twice(con, desk, data):
    model = FakeModel()
    a = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    b = planner.plan_show(con, desk, "acme-pins", WEEK, data, NOW, ask=model)
    assert (a["ready"], a["rejected"], b["ready"], b["rejected"]) == (5, 0, 14, 0)
    again = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert again["skipped"]
    posts = con.execute("SELECT * FROM posts").fetchall()
    assert len(posts) == 5 + 5 + 14                       # each themed post also goes to Instagram a day later
    ideas = [r["idea_id"] for r in posts if r["lead_post"] is None]
    assert len(ideas) == len(set(ideas)) == 19
    copies = [r for r in posts if r["lead_post"]]
    assert {r["platform"] for r in copies} == {"instagram"}
    assert all(r["idea_id"] == next(p["idea_id"] for p in posts if p["id"] == r["lead_post"]) for r in copies)
    times = sorted(db.when(r["scheduled_at"]) for r in posts)
    assert all(y - x >= timedelta(minutes=60) for x, y in zip(times, times[1:]))
    w = outbox.write(con, desk, WEEK.isoformat())
    cal = json.loads((Path(w["folder"]) / "calendar.json").read_text())
    assert w["posts"] == 24 and len(cal) == 24 and all(c["status"] == "ready" for c in cal)
    assert "not at Zernio yet" in (Path(w["folder"]) / cal[0]["file"]).read_text()


def test_a_refused_draft_is_rewritten(con, desk, data):
    model = FakeModel(bad={"photo_set": 1})
    r = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert r["ready"] == 5 and r["rewrites"] >= 1
    fixes = [m for m in model.calls if isinstance(m, dict) and m.get("fix")]
    assert fixes and fixes[0]["fix"][0]["problems"][0]["rule"] == "weak_hook"


def test_a_slot_that_keeps_failing_is_left_empty_and_escalated(con, desk, data):
    model = FakeModel(bad={"photo_set": 99})
    r = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert r["rejected"] == 2 and r["ready"] == 3
    assert con.execute("SELECT COUNT(*) FROM notes WHERE kind='ESCALATE'").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM posts WHERE status='rejected' AND idea_id IS NULL").fetchone()[0] == 2


def test_repeated_ideas_in_one_week_are_refused(con, desk, data):
    model = FakeModel(same_idea=True)
    r = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert r["ready"] == 1 and r["rejected"] == 4


def test_the_critic_is_not_shown_the_writers_reasons(desk, con, data):
    seen = []
    def ask(system, message, model, schema):
        seen.append(message)
        return dict(verdict="SEND", problems=[], scores={k: 4 for k in critic.SCORES})
    pillar = db.pillars(con, "party-questions")[0]
    slot = dict(SLOT, pillar=pillar["key"])
    v = critic.judge(desk, "party-questions", slot, pillar, signals.for_pillar(data, pillar), good(slot), ask)
    assert v["passed"] and "premise" not in seen[0]["draft"] and "source_theme" not in seen[0]["draft"]
    assert seen[0]["examples_the_writer_saw"]


def test_code_rules_run_before_the_model(desk, con, data):
    pillar = db.pillars(con, "party-questions")[0]
    d = good(SLOT)
    d["caption"] = "AI-generated presenter"
    v = critic.judge(desk, "party-questions", dict(SLOT, pillar=pillar["key"]), pillar, [], d, ask=lambda *a: pytest.fail("the model was asked"))
    assert not v["passed"] and v["by"] == "code"


# ---- turning a draft down before anything is made for it

def test_a_draft_turned_down_takes_its_copy_with_it(con, desk, data):
    planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=FakeModel())
    lead = con.execute("SELECT id FROM posts WHERE lead_post IS NULL ORDER BY id LIMIT 1").fetchone()["id"]
    assert outbox.reject(con, [lead], "a person", NOW, "no") == 2          # the post and its Instagram copy
    assert con.execute("SELECT COUNT(*) FROM posts WHERE status='rejected'").fetchone()[0] == 2
    assert outbox.reject(con, [lead], "a person", NOW) == 0


# ---- results feed the mix

def publish(con, show, pillar, views, days_ago):
    cur = con.execute("INSERT INTO posts(show,platform,pillar,status,scheduled_at) VALUES(?,?,?,'published',?)",
                      (show, "tiktok", pillar, db.iso(NOW - timedelta(days=days_ago))))
    con.execute("INSERT INTO results(post_id,observed_at,views) VALUES(?,?,?)", (cur.lastrowid, db.iso(NOW), views))
    return cur.lastrowid


def test_stats_compare_each_pillar_with_the_shows_normal(con):
    for i in range(6):
        publish(con, "s", "a", 3000, 5 + i)
        publish(con, "s", "b", 1000, 5 + i)
    publish(con, "s", "a", 99999, 1)            # too new to count
    publish(con, "s", "b", 5, 40)               # too old to count
    s = mix.stats(con, "s", "tiktok", NOW)
    assert len(s["a"]) == 6 and len(s["b"]) == 6 and s["a"][0] == 1.5 and s["b"][0] == 0.5


def test_brand_may_repost_only_old_posts_that_beat_normal(con):
    ids = [publish(con, "s", "a", v, 10) for v in (100, 200, 300, 400, 5000)]
    fresh = publish(con, "s", "a", 9000, 2)
    assert mix.may_repost(con, ids[-1], NOW) and not mix.may_repost(con, ids[0], NOW) and not mix.may_repost(con, fresh, NOW)


# ---- signals and config

def test_trial_candidates_skip_covered_never_and_weak_themes(desk, data):
    used = {t for s in desk.shows.values() for p in s["pillars"].values() for t in p["themes"]}
    picks = signals.trial_candidates(data, used, set(desk.never_themes), 2)
    assert len(picks) == 2 and not {t["id"] for t in picks} & (used | set(desk.never_themes))
    assert all(t["fit"] != "weak" and t["strength"] in ("strong", "some") for t in picks)


def test_config_reads_brand_facts_from_the_niche_file(desk, tmp_path):
    raw = yaml.safe_load((ROOT / "tests" / "account.yaml").read_text())
    niche = dict(brand=raw.pop("brand"), brand_facts=raw.pop("brand_facts"), audience=dict(segments=dict(host="people planning a dinner"), ideal=["host"], countries=["US"]))
    raw.pop("audience")
    (tmp_path / "niche.yaml").write_text(yaml.safe_dump(niche))
    (tmp_path / "acme.yaml").write_text(yaml.safe_dump(dict(raw, trend=dict(repo=str(tmp_path), niche="niche.yaml"))))
    d = config.load(tmp_path / "acme.yaml")
    assert "Acme" in d.brand and any("seating charts" in f for f in d.brand_facts) and d.audience == "people planning a dinner (US)"
    assert len(config.slots(d.shows["acme-pins"])) == 14


# ---- several ideas, one chosen

def writer_calls(model):
    return [m for m in model.calls if isinstance(m, dict) and "slots" in m]


def test_each_slot_gets_several_ideas_and_the_writer_is_given_the_one_picked(con, desk, data):
    from nightdesk import picker
    desk.plan = dict(candidates=4, choose_by="picker")
    model = FakeModel()
    r = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert r["ready"] == 5 and model.ideated == 1 and model.picked == 5 * 3         # four ideas a slot is three comparisons
    first = writer_calls(model)[0]
    assert all(s["idea"]["hook"] == f"Idea 3 for slot {s['slot']}" for s in first["slots"])       # the stand-in picker always prefers the last idea
    kept = json.loads(con.execute("SELECT critic FROM posts WHERE lead_post IS NULL LIMIT 1").fetchone()["critic"])
    assert kept["chosen_from"] == 4 and len(kept["comparisons"]) == 3 and kept["comparisons"][-1]["won"].startswith("Idea 3")
    order, log = picker.best(desk, [picker.opening("tiktok", h, "A table.") for h in ("b", "d", "a", "c")], model)
    assert order[0] == 1 and order[1] == 3 and len(log) == 3            # d wins, and c, which lost only the final, is the runner-up


def test_ideas_can_be_chosen_by_grade_with_the_picker_settling_a_tie(con, desk, data):
    desk.plan = dict(candidates=4, choose_by="grader")
    model = FakeModel()
    assert planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)["ready"] == 5
    assert model.graded == 5 * 4 and not hasattr(model, "picked")           # one clear winner a slot, so nothing to settle
    assert all(s["idea"]["hook"].startswith("Idea 3") for s in writer_calls(model)[0]["slots"])
    kept = json.loads(con.execute("SELECT critic FROM posts WHERE lead_post IS NULL LIMIT 1").fetchone()["critic"])
    assert [x["marks"] for x in kept["comparisons"]] == sorted(x["marks"] for x in kept["comparisons"]) and len(kept["comparisons"]) == 4

    class Flat(FakeModel):          # every idea gets the same grade, so the picker decides between all four
        def __call__(self, system, message, model, schema):
            if "note" in schema["properties"] and "stop" in schema["properties"]:
                return dict({k: 3 for k in schema["required"] if k != "note"}, note="")
            return super().__call__(system, message, model, schema)
    flat = Flat()
    slot = dict(slot=1, format="talking_clip", platform="tiktok", brand=False, pillar="p", posts_on="2027-01-04")
    c = planner.choose(desk, "party-questions", [slot], [], [], flat, 4, 1, "grader")
    assert flat.picked == 3 and c[1]["idea"]["hook"].startswith("Idea 3") and c[1]["runner_up"]["hook"].startswith("Idea ")


def test_the_writer_works_alone_when_choosing_is_off(con, desk, data):
    desk.plan = dict(candidates=1)
    model = FakeModel()
    assert planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)["ready"] == 5
    assert not hasattr(model, "ideated") and all("idea" not in s for m in writer_calls(model) for s in m["slots"])


def test_a_chosen_idea_gets_one_rewrite_and_then_the_runner_up_is_tried(con, desk, data):
    desk.plan = dict(candidates=4, choose_by="picker")
    model = FakeModel(bad={"photo_set": 4})         # both photo sets refused twice
    r = planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=model)
    assert r["ready"] == 5
    rounds = [m for m in writer_calls(model) if m.get("fix")]
    assert [m["fix"][0]["attempt"] for m in rounds] == [1, 2]
    assert rounds[0]["slots"][0]["idea"]["hook"].startswith("Idea 3") and rounds[1]["slots"][0]["idea"]["hook"].startswith("Idea ")
    assert not rounds[1]["slots"][0]["idea"]["hook"].startswith("Idea 3")


def test_a_week_is_still_planned_when_no_ideas_come_back(con, desk, data):
    from nightdesk import llm

    class NoIdeas(FakeModel):
        def __call__(self, system, message, model, schema):
            if "slots" in schema["properties"]:
                raise llm.ModelError("timeout")
            return super().__call__(system, message, model, schema)
    desk.plan = dict(candidates=4)
    assert planner.plan_show(con, desk, "party-questions", WEEK, data, NOW, ask=NoIdeas())["ready"] == 5


def test_two_planner_results_are_compared_slot_by_slot(desk):
    from nightdesk import evals
    slot = dict(slot=1, format="talking_clip", platform="tiktok", brand=False)

    def rows(tag, broken=()):
        return dict(rows=[dict(scenario="s", slot=i, format="talking_clip", platform="tiktok", code=[dict(rule="pace", detail="")] if i in broken else [],
                               draft=dict(good(slot, i), hook=f"{tag} hook {i}")) for i in range(1, 9)])

    def prefers_new(system, message, model, schema):
        return dict(hit="A" if message["A"]["words_on_screen_at_start"].startswith("new") else "B", sure=80, why="")
    r = evals.duel(desk, rows("old", broken=[3]), rows("new"), ask=prefers_new, workers=1)
    assert r["slots_compared"] == 7 and r["slots_left_out"] == 1 and r["b_picked"] == 7 and r["b_share"] == 1.0 and r["chance_if_equal"] == 0.016
    assert r["rows"][0]["a"].startswith("old") and "said" in __import__("nightdesk.picker", fromlist=["x"]).whole("tiktok", good(slot, 1))
    even = evals.duel(desk, rows("old"), rows("new"), ask=lambda *a: dict(hit="A", sure=60, why=""), workers=1)
    assert 2 <= even["b_picked"] <= 6 and even["chance_if_equal"] > 0.2       # always answering A is right about half the time, because the order is mixed


def test_a_writer_rewrite_is_kept_on_quality_and_failures_apart():
    from nightdesk import evals
    old = dict(score=0.71, passing=0.81, zeroes=2)
    assert not evals.better("planner", dict(score=0.80, passing=0.80, zeroes=0), old)        # a higher total that is only two fewer failures: luck
    assert evals.better("planner", dict(score=0.75, passing=0.85, zeroes=2), old)            # clearly better drafts, no more failures
    assert not evals.better("planner", dict(score=0.70, passing=0.86, zeroes=3), old)        # better drafts but more failures
    assert evals.better("planner", dict(score=0.80, passing=0.80, zeroes=0), dict(old, zeroes=3))      # three fewer failures, drafts as good
    assert evals.not_worse("planner", dict(passing=0.79, zeroes=4), old) and not evals.not_worse("planner", dict(passing=0.77, zeroes=2), old)
    assert evals.better("critic", dict(score=0.95), dict(score=0.92)) and not evals.better("critic", dict(score=0.93), dict(score=0.92))


# ---- counting rules mended before the critic

def test_a_clip_length_is_set_from_its_words():
    d = good(SLOT)
    d["clips"] = [dict(seconds=6, say="word " * 16, doing="x", setting="x"), dict(seconds=12, say="word " * 12, doing="x", setting="x")]
    assert {"pace", "clip_length"} <= rules(d)
    assert [c["seconds"] for c in checks.fit(d)["clips"]] == [7, 5] and rules(d) == set()
    d["clips"] = [dict(seconds=8, say="word " * 21, doing="x", setting="x")]        # no length saves 21 words
    assert checks.fit(d)["clips"][0]["seconds"] == 8 and "pace" in rules(d)
    d["clips"] = [dict(seconds=8, say="word " * 18, doing="x", setting="x")]        # a clip that already fits is left alone
    assert checks.fit(d)["clips"][0]["seconds"] == 8


def test_wording_offered_to_copy_is_not_an_own_story():
    d = good(SLOT)
    d["caption"] = 'Put one line at the bottom: "For gifts, please visit our wedding website."'
    assert "own_story" not in rules(d)
    d["caption"] = 'She said "fine". At my wedding nobody replied.'
    assert "own_story" in rules(d)


def test_a_draft_over_a_count_goes_back_to_the_writer_once(desk):
    briefs = [dict(SLOT, slot=1), dict(SLOT, slot=2)]
    seen = []
    def ask(system, message, model, schema):
        seen.append(message)
        items = [good(s, s["slot"]) for s in message["slots"]]
        if "fix" not in message:
            items[1]["clips"][0]["say"] = "word " * 21
        return dict(items=items)
    drafts = planner.write(desk, "party-questions", briefs, [], [], ask)
    assert len(seen) == 2 and [s["slot"] for s in seen[1]["slots"]] == [2]
    assert seen[1]["fix"][0]["problems"][0]["rule"] == "pace" and "21 words" in seen[1]["fix"][0]["problems"][0]["detail"]
    assert all(not checks.check(d, SLOT, "acme") for d in drafts.values())


def test_a_repair_that_is_no_better_is_not_kept(desk):
    def ask(system, message, model, schema):
        d = good(SLOT)
        d["clips"][0]["say"] = "word " * (21 if "fix" not in message else 30)
        d["caption"] = "first" if "fix" not in message else "second"
        return dict(items=[d])
    assert planner.write(desk, "party-questions", [SLOT], [], [], ask)[1]["caption"] == "first"


def test_a_dropped_rewrite_keeps_its_number(desk, tmp_path, monkeypatch):
    from nightdesk import evals, llm
    folder = tmp_path / "prompts" / "critic"
    (folder / "dropped").mkdir(parents=True)
    (folder / "CURRENT").write_text("v2\n")
    (folder / "v2.md").write_text("two\n")
    (folder / "dropped" / "v3.md").write_text("three\n")
    monkeypatch.setattr(llm, "__file__", str(tmp_path / "llm.py"))
    monkeypatch.setattr(evals, "log", lambda line: None)
    monkeypatch.setattr(evals, "save", lambda result: None)
    monkeypatch.setitem(evals.RUN, "critic", lambda desk, split, version, ask: dict(score=0.5, rows=[dict(case="a", score=0.0)]))
    r = evals.climb(desk, "critic", 2, ask=lambda *a: dict(prompt="new", change="x"))
    assert [h["version"] for h in r["history"]] == ["v2", "v4", "v5"] and r["in_use"] == "v2"
    assert (folder / "dropped" / "v3.md").read_text() == "three\n" and (folder / "dropped" / "v5.md").exists()


def test_a_connector_answer_counts_only_if_the_tool_was_really_called(monkeypatch):
    from types import SimpleNamespace
    from nightdesk import llm
    use = dict(type="assistant", message=dict(content=[dict(type="tool_use", id="t1", name="mcp__x__quote", input={})]))
    search = dict(type="assistant", message=dict(content=[dict(type="tool_use", id="t0", name="ToolSearch", input={})]))
    back = lambda bad: dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="t1", is_error=bad, content="over the limit")]))
    end = dict(type="result", is_error=False, structured_output=dict(credits=0))
    say = lambda *lines: monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="\n".join(map(json.dumps, lines)), stderr=""))
    say(search, use, back(False), end)
    assert llm.operate("mcp__x__quote", {}, "m", {}) == dict(credits=0)
    say(search, end)
    with pytest.raises(llm.ModelError, match="did not load"):
        llm.operate("mcp__x__quote", {}, "m", {})
    say(use, back(True), end)
    with pytest.raises(llm.ModelError, match="over the limit"):
        llm.operate("mcp__x__quote", {}, "m", {})
