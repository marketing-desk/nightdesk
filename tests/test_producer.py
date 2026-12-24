import json
from datetime import datetime, timezone
from pathlib import Path
import pytest
from nightdesk import config, db, evals, producer

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
SAY = ["You went to her wedding four years ago.", "I say no. An invitation isn't a debt."]
ROOM = config.load(ROOT / "tests" / "account.yaml").shows["party-questions"]["presenter"]["room"]


@pytest.fixture
def desk(tmp_path):
    d = config.load(ROOT / "tests" / "account.yaml")
    d.path = tmp_path / "accounts" / "acme.yaml"
    return d


def clip_prompt(say, seconds=6):
    return (f'Casual vertical phone video. Image 1 is the presenter in her room: keep this exact face and this exact room.\nBehind her: {ROOM}\n'
            f'[0-3s] Sorting envelopes. The presenter says: "{say}"\n[3-{seconds}s] Looks down.\nNo captions, graphics or logos.')


def draft(fmt):
    d = dict(hook="Is she invited?", premise="x", clips=[], slides=[], caption="c", hashtags=[], comment_prompt="?",
             pin=dict(title="", description="", image="", overlay="", board="", link_path=""))
    if fmt == "talking_clip":
        d["clips"] = [dict(seconds=6, say=s, doing="Sorts blank envelopes.", setting="A function room.") for s in SAY]
    elif fmt == "photo_set":
        d["slides"] = [dict(image=f"Thing {i}", text=f"Line {i}") for i in range(4)]
    else:
        d["pin"] = dict(title="t", description="d", image="A table", overlay="Sage and blue", board="b", link_path="/")
    return d


def spec(fmt, d):
    shot = lambda i: dict(name=f"s{i + 1}", prompt=f"{producer.OPENER} a hallway with coats, item {i}.", calm="top")
    return dict(shots=[shot(i) for i in range(len(d["slides"]) or (fmt == "pin"))] if fmt != "talking_clip" else [], swatches=[],
                clips=[dict(seconds=c["seconds"], prompt=clip_prompt(c["say"])) for c in d["clips"]],
                cutaways=[dict(name=f"k{i + 1}", prompt=f"{producer.OPENER} a white cloth with blank envelopes on it, stage {i}.") for i in range(max(0, len(d["clips"]) - 1))])


def add_post(desk, fmt, platform="tiktok", lead=None, show="party-questions"):
    con = db.connect(desk.db_path)
    db.seed(con, desk, NOW)
    with con:
        cur = con.execute("INSERT INTO posts(show,platform,account,format,pillar,week,scheduled_at,local_time,brand,lead_post,status,draft,created_at,facts) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (show, platform, "a", fmt, "guest-questions", "2027-01-04", "2027-01-05T00:30:00Z", "Mon", 0, lead,
                                                               "ready", json.dumps(draft(fmt)), db.iso(NOW), '{"passed": true, "claims": [], "problems": []}'))
    return con, cur.lastrowid


class Model:
    """The director and the checker. `refuse` lists (picture name, try) pairs the checker turns down."""
    def __init__(self, fmt, refuse=(), director=None, refuse_look=()):
        self.fmt, self.refuse, self.director, self.looked, self.directed, self.covers = fmt, set(refuse), director, [], 0, 0
        self.refuse_look = set(refuse_look)         # (picture name, which look at it: 1, 2…)

    def __call__(self, system, message, model, schema):
        if schema is producer.SPEC:
            self.directed += 1
            return self.director(self.directed) if self.director else spec(self.fmt, message["draft"])
        if schema is producer.COVER:
            self.covers += 1
            return dict(frame=2, words="low", why="eyes open")
        self.looked.append(self.current)
        ok = not any(key in self.current for key in self.refuse) and (self.current, self.looked.count(self.current)) not in self.refuse_look
        return dict(tells=[], readable_text=False, matches=True, calm_ok=True, looks_real=ok, fix="" if ok else "Hang the coats higher.")


@pytest.fixture
def machine(monkeypatch):
    """Stands in for the remote machine: remembers commands and hands back empty files."""
    log = dict(ssh=[], copied=[], words={}, sound={})

    def ssh(host, command, timeout=0):
        log["ssh"].append(command)
        return ""

    def copy(src, dst):
        log["copied"].append((src, dst))
        if ":" in str(dst).split("/")[0]:
            return
        for s in [src] if isinstance(src, str) else src:
            name = Path(s).name
            target = Path(dst) if Path(dst).suffix else Path(dst) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(log["words"]) if name == "words.json" else json.dumps(log["sound"]) if name == "sound.json" else "x")

    monkeypatch.setattr(producer, "ssh", ssh)
    monkeypatch.setattr(producer, "copy", copy)
    return log


def looking(model, monkeypatch):
    real = producer.look

    def look(desk, picture, *a, **k):
        model.current = Path(picture).name
        return real(desk, picture, *a, **k)

    monkeypatch.setattr(producer, "look", look)


def test_rules_accept_good_instructions_and_name_each_fault():
    for fmt in ("talking_clip", "photo_set", "pin"):
        assert producer.spec_problems(fmt, draft(fmt), spec(fmt, draft(fmt))) == []
    d = draft("photo_set")
    s = spec("photo_set", d)
    s["shots"][0]["prompt"] = "A cinematic photo of a bride at a table with blurred handwriting on a card."
    s["shots"].pop()
    bad = " | ".join(producer.spec_problems("photo_set", d, s))
    for fault in ("3 shots, expected 4", "opener", "banned style word: cinematic", "blurred writing", "puts a person"):
        assert fault in bad
    d = draft("talking_clip")
    s = spec("talking_clip", d)
    s["clips"][0]["prompt"] = clip_prompt("You went to her wedding five years ago.")
    s["clips"][1]["prompt"] = clip_prompt(SAY[1], seconds=8)
    bad = producer.spec_problems("talking_clip", d, s)
    assert "clip 1 changes the words" in bad and "clip 2 beats do not run from 0 to 6 seconds" in bad
    assert "clip 1 does not describe the room in the presenter's own words, unchanged" in producer.spec_problems("talking_clip", d, spec("talking_clip", d), ROOM + " And a box.")
    assert "0 cutaways, expected 1: one for each join between clips" in producer.spec_problems("talking_clip", d, dict(spec("talking_clip", d), cutaways=[]))
    person = dict(spec("talking_clip", d), cutaways=[dict(name="k1", prompt=f"{producer.OPENER} a woman folding napkins.")])
    assert "k1 puts a person in the picture" in producer.spec_problems("talking_clip", d, person)
    assert "1 cutaways, expected 0" in producer.spec_problems("pin", draft("pin"), dict(spec("pin", draft("pin")), cutaways=person["cutaways"]))[0]
    assert "swatches on something that is not a pin" in producer.spec_problems("photo_set", draft("photo_set"), dict(spec("photo_set", draft("photo_set")), swatches=[dict(name="sage", hex="#aabbcc")]))
    assert "no usable colour value" in producer.spec_problems("pin", draft("pin"), dict(spec("pin", draft("pin")), swatches=[dict(name="sage", hex="green")]))[0]


def test_director_gets_one_second_chance_then_stops(desk):
    con, pid = add_post(desk, "talking_clip")
    post = con.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
    d = draft("talking_clip")
    wrong = dict(spec("talking_clip", d), clips=[dict(seconds=6, prompt=clip_prompt("Something else entirely.")) for _ in d["clips"]])
    m = Model("talking_clip", director=lambda n: wrong if n == 1 else spec("talking_clip", d))
    assert producer.direct(desk, post, d, m)["clips"][0]["prompt"] == clip_prompt(SAY[0]) and m.directed == 2
    with pytest.raises(producer.ProduceError, match="changes the words"):
        producer.direct(desk, post, d, Model("talking_clip", director=lambda n: wrong))


def test_a_refused_picture_is_made_again_with_the_checkers_fix(desk, machine, monkeypatch):
    con, pid = add_post(desk, "photo_set")
    m = Model("photo_set", refuse=["s2.try1"])
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m)
    assert r["made"] == ["01.jpg", "02.jpg", "03.jpg", "04.jpg"] and r["missing"] == [] and r["tries"] == dict(s1=1, s2=2, s3=1, s4=1)
    jobs = json.loads((desk.media / "2027-01-04" / str(pid) / "jobs.json").read_text())
    assert list(jobs) == ["s2"] and "Hang the coats higher." in jobs["s2"]["prompt"] and jobs["s2"]["prompt"].endswith(producer.TAIL)
    assert con.execute("SELECT COUNT(*) FROM media WHERE post_id=?", (pid,)).fetchone()[0] == 4
    render = json.loads((desk.media / "2027-01-04" / str(pid) / "render.json").read_text())
    assert [x["text"] for x in render] == [f"Line {i}" for i in range(4)]       # the draft's own words, laid over afterwards


def test_a_set_with_a_picture_still_refused_is_not_recorded_as_finished(desk, machine, monkeypatch):
    con, pid = add_post(desk, "photo_set")
    m = Model("photo_set", refuse=["s3."])
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m)
    assert r["missing"] == ["s3"] and r["tries"]["s3"] == producer.TRIES
    assert con.execute("SELECT COUNT(*) FROM media WHERE post_id=?", (pid,)).fetchone()[0] == 0


def test_pictures_are_never_made_on_this_machine(desk):
    con, pid = add_post(desk, "photo_set")
    desk.produce = {}
    with pytest.raises(producer.ProduceError, match="another machine"):
        producer.produce(con, desk, pid, NOW, ask=Model("photo_set"))


class Service:
    """The video service as the operator sees it."""
    def __init__(self, price=7):
        self.price, self.submitted, self.calls = price, [], []

    def __call__(self, tool, arguments, model, schema, note="", timeout=0):
        self.calls.append(tool)
        if tool == producer.QUOTE:
            return dict(credits=self.price * arguments["params"]["duration"])
        if tool == producer.GENERATE:
            self.submitted.append(arguments["params"])
            return dict(job_id=f"job{len(self.submitted)}", error="")
        return dict(jobs=[dict(job_id=j["job_id"], status="completed", url=f"https://cdn.example/{j['job_id']}.mp4") for j in arguments["jobs"]])


def said(text):
    return [[i * 0.3, i * 0.3 + 0.2, w] for i, w in enumerate(text.split())]


def test_video_is_made_checked_and_recorded_within_the_cap(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    desk.shows["party-questions"]["presenter"].pop("scene", None)       # a show with no room still yet falls back to the bare portrait
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert r["made"] == ["reel.mp4", "cover.jpg"] and r["credits"] == 84 and r["tries"] == dict(c1=1, c2=1)
    p = svc.submitted[0]
    assert p["medias"] == [dict(value=desk.shows["party-questions"]["presenter"]["reference"], role="image")] and p["aspect_ratio"] == "9:16" and p["duration"] == 6
    assert svc.calls.count(producer.GENERATE) == 2 and svc.calls.count(producer.WAIT) == 1
    assert any("curl -sfL -o c1.mp4 https://cdn.example/job1.mp4" in c for c in machine["ssh"])


def test_a_clip_that_says_the_wrong_words_is_made_once_more(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said("I say yes. Invite everyone you have ever met."))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert len(svc.submitted) == 3 and "word for word" in svc.submitted[2]["prompt"]        # only the bad clip, once
    assert r["missing"] == ["c2"] and r["made"] == [] and r["tries"] == dict(c1=1, c2=2)
    assert con.execute("SELECT COUNT(*) FROM media WHERE post_id=?", (pid,)).fetchone()[0] == 0


def test_video_refuses_to_start_or_retry_past_the_cap(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    with pytest.raises(producer.ProduceError, match="cap for one post is 300"):
        producer.produce(con, desk, pid, NOW, ask=Model("talking_clip"), operate=Service(price=30))
    con, pid = add_post(desk, "talking_clip")
    desk.produce["video"] = dict(credits_per_post=100)
    machine["words"] = dict(c1=said("nothing like it"), c2=said("nothing like it"))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert len(svc.submitted) == 2 and r["credits"] == 84 and r["missing"] == ["c1", "c2"]     # 84 spent, a 42-credit retry would pass 100
    con, pid = add_post(desk, "talking_clip")
    desk.produce["video"] = dict(credits_per_post=130)
    svc = Service()
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert len(svc.submitted) == 3 and r["credits"] == 126       # both clips failed, but only one retry fits under 130
    svc = Service()
    assert producer.produce(con, desk, pid, NOW, ask=m, operate=svc, reuse=True)["credits"] == 0 and svc.submitted == []      # a later run remembers the 126
    with pytest.raises(producer.ProduceError, match="126 are already spent"):
        producer.produce(con, desk, pid, NOW, ask=m, operate=Service())


def test_clips_already_made_are_checked_again_without_paying(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    svc2, before = Service(), m.directed
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc2, reuse=True)
    assert r["made"] == ["reel.mp4", "cover.jpg"] and svc2.submitted == [] and r["credits"] == 0 and m.directed == before
    svc3 = Service()
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc3, reuse=True, remake=[2], cap=126)
    assert len(svc3.submitted) == 1 and SAY[1] in svc3.submitted[0]["prompt"] and r["credits"] == 42      # only clip 2, and 84 + 42 is exactly the cap
    with pytest.raises(producer.ProduceError, match="past its cap of 126"):
        producer.produce(con, desk, pid, NOW, ask=m, operate=Service(), reuse=True, remake=[1], cap=126)


def test_stills_only_run_spends_nothing_and_a_copy_uses_the_first_posts_media(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    svc = Service()
    assert "skipped" in producer.produce(con, desk, pid, NOW, ask=Model("talking_clip"), operate=svc, only="stills") and svc.calls == []
    con, lead = add_post(desk, "photo_set")
    _, follow = add_post(desk, "photo_set", platform="instagram", lead=lead)
    m = Model("photo_set")
    looking(m, monkeypatch)
    assert producer.produce(con, desk, follow, NOW, ask=m)["post"] == lead


def test_heard_words_are_compared_without_punctuation_or_case():
    assert producer.heard(said("you went to her wedding four years ago"), SAY[0]) == 1.0
    assert producer.heard(said("I say yes, invite everyone"), SAY[1]) < producer.SAME_WORDS
    assert producer.heard(said("she can say no you don't get to uninvite by silence or do you"), "She can say no. You don't get to un-invite by silence. Or do you?") == 1.0
    assert producer.heard(said("she can say no you do get to invite by silence or do you"), "She can say no. You don't get to un-invite by silence. Or do you?") < producer.SAME_WORDS     # a changed meaning still counts as wrong
    assert producer.heard(said("because a venue for 80 and a venue for 150 are different searches"), "Because a venue for eighty and a venue for one-fifty are different searches.") == 1.0


def edit_json(desk, pid):
    return json.loads((desk.media / "2027-01-04" / str(pid) / "edit.json").read_text())


def test_cutaways_cover_the_joins_and_a_refused_one_is_left_out(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    e = edit_json(desk, pid)
    assert e["cutaways"] == ["k1"] and e["width"] == 1080 and r["made"] == ["reel.mp4", "cover.jpg"]
    con, pid = add_post(desk, "talking_clip")
    m, svc = Model("talking_clip", refuse=["k1."]), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert edit_json(desk, pid)["cutaways"] == [None] and r["made"] == ["reel.mp4", "cover.jpg"] and len(svc.submitted) == 2      # a plain cut, and no clip paid for twice


def test_one_doubtful_look_does_not_refuse_a_clip_but_two_do(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m, svc = Model("talking_clip", refuse_look=[("c1.jpg", 1)]), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert r["made"] == ["reel.mp4", "cover.jpg"] and len(svc.submitted) == 2 and m.looked.count("c1.jpg") == 3 and m.looked.count("c2.jpg") == 2
    con, pid = add_post(desk, "talking_clip")
    m, svc = Model("talking_clip", refuse_look=[("c2.jpg", 1), ("c2.jpg", 2)]), Service()
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert len(svc.submitted) == 3 and "Hang the coats higher." in svc.submitted[2]["prompt"] and r["tries"] == dict(c1=1, c2=2)


def test_a_clip_in_a_different_voice_is_made_once_more(desk, machine, monkeypatch):
    con, first = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    machine["sound"] = dict(c1=dict(pitch=196.0), c2=dict(pitch=204.0))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    assert producer.produce(con, desk, first, NOW, ask=m, operate=svc)["made"] and len(svc.submitted) == 2        # under a semitone apart
    assert db.get_state(con, "voice_pitch:party-questions") == {str(first): 200.0}
    _, pid = add_post(desk, "talking_clip")
    machine["sound"] = dict(c1=dict(pitch=199.0), c2=dict(pitch=236.0))       # nearly three semitones above the show's 200
    svc = Service()
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert len(svc.submitted) == 3 and svc.submitted[2]["prompt"] == svc.submitted[1]["prompt"] and r["missing"] == ["c2"]
    checks = json.loads((desk.media / "2027-01-04" / str(pid) / "production.json").read_text())["clips"]
    assert checks["c2"]["checks"][0]["voice"]["ok"] is False and checks["c1"]["checks"][0]["voice"]["ok"] is True
    assert producer.semitones(236, 200) == 2.87 and producer.semitones(0, 200) == 0.0       # a pitch that could not be measured refuses nothing


def test_the_cover_frame_is_chosen_and_its_words_kept_off_her_face(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m = Model("talking_clip")
    looking(m, monkeypatch)
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=Service())
    assert m.covers == 1 and any(c.endswith("edit.py . cover 2 low") for c in machine["ssh"])
    assert json.loads((desk.media / "2027-01-04" / str(pid) / "production.json").read_text())["cover"]["frame"] == 2 and r["made"] == ["reel.mp4", "cover.jpg"]


def test_older_instructions_gain_cutaways_without_new_clips(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m = Model("talking_clip")
    looking(m, monkeypatch)
    producer.produce(con, desk, pid, NOW, ask=m, operate=Service())
    f = desk.media / "2027-01-04" / str(pid) / "spec.json"
    old = json.loads(f.read_text())
    old.pop("cutaways")
    old["clips"][0]["prompt"] += " As first made."
    f.write_text(json.dumps(old))
    svc = Service()
    r = producer.produce(con, desk, pid, NOW, ask=m, operate=svc, reuse=True, cap=1)
    new = json.loads(f.read_text())
    assert [c["name"] for c in new["cutaways"]] == ["k1"] and new["clips"][0]["prompt"].endswith("As first made.") and svc.submitted == [] and r["credits"] == 0


def test_the_scene_still_is_made_from_the_portrait_checked_and_uploaded(desk, machine, monkeypatch, tmp_path):
    con = db.connect(desk.db_path)
    calls = []

    def service(tool, arguments, model, schema, note="", timeout=0):
        calls.append((tool, arguments))
        return dict(media_id="m-1", upload_url="https://upload.example/put?sig=abc", error="") if tool == producer.UPLOAD else dict(media_id="m-1", ok=True)

    class Put:
        stdout, stderr = "200", ""
    sent = []
    real = producer.subprocess.run
    monkeypatch.setattr(producer.subprocess, "run", lambda cmd, **k: (sent.append(cmd), Put())[1] if cmd[0] == "curl" else real(cmd, **k))
    m = Model("photo_set", refuse=["scene.try1"])
    looking(m, monkeypatch)
    r = producer.scene(con, desk, "party-questions", tmp_path / "scene", ask=m, operate=service)
    assert r["passed"] and r["tries"] == 2 and r["media_id"] == "m-1" and [t for t, _ in calls] == [producer.UPLOAD, producer.CONFIRM]
    job = json.loads((tmp_path / "scene" / "jobs.json").read_text())["scene"]
    assert job["ref"] == "portrait.png" and "Draw exactly this woman" in job["who"] and ROOM in job["prompt"] and "no people's faces" not in job["prompt"]
    assert sent[0][-1] == "https://upload.example/put?sig=abc" and db.get_state(con, "scene:party-questions")["media_id"] == "m-1"
    assert any(dst.endswith("/ref/portrait.png") for _, dst in machine["copied"])
    calls.clear()
    m2 = Model("photo_set", refuse=["scene."])
    looking(m2, monkeypatch)
    r = producer.scene(con, desk, "party-questions", tmp_path / "scene2", ask=m2, operate=service)
    assert not r["passed"] and r["media_id"] == "" and calls == []       # a still the checker refuses is never sent


def test_the_scene_still_replaces_the_portrait_as_the_reference(desk, machine, monkeypatch):
    con, pid = add_post(desk, "talking_clip")
    desk.shows["party-questions"]["presenter"]["scene"] = "scene-media-id"
    machine["words"] = dict(c1=said(SAY[0]), c2=said(SAY[1]))
    m, svc = Model("talking_clip"), Service()
    looking(m, monkeypatch)
    producer.produce(con, desk, pid, NOW, ask=m, operate=svc)
    assert svc.submitted[0]["medias"] == [dict(value="scene-media-id", role="image")]


def test_video_spending_is_counted_for_the_week_as_well(desk, monkeypatch, tmp_path):
    """The weekly limit of the daily run is only as good as this count, so it is saved the moment a clip is ordered."""
    con, pid = add_post(desk, "talking_clip")
    post = con.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
    d = json.loads(post["draft"])
    plan = dict(clips=[dict(seconds=c["seconds"], prompt="p") for c in d["clips"]], cutaways=[])
    monkeypatch.setattr(producer, "ssh", lambda *a, **k: "")
    monkeypatch.setattr(producer, "copy", lambda *a, **k: None)
    total = sum(c["seconds"] for c in d["clips"])

    def operate(tool, args, *a, **k):
        if tool == producer.QUOTE:
            return dict(credits=7 * max(4, min(30, total)))
        if tool == producer.GENERATE:
            return dict(job_id="j", error="")
        raise producer.llm.ModelError("the wait broke off")
    with pytest.raises(producer.llm.ModelError):
        producer.video(con, desk, post, d, plan, tmp_path, NOW, ask=None, operate=operate)
    week = [json.loads(r["value"]) for r in con.execute("SELECT value FROM state WHERE key LIKE 'video_week:%'")]
    assert week == [db.get_state(con, f"video_spent:{post['id']}")] and week[0] == 7 * total


@pytest.mark.parametrize("state", ["waiting", "scheduled", "published", "rejected"])
def test_a_post_already_shown_to_a_person_is_not_made_again(desk, state):
    con, pid = add_post(desk, "photo_set")
    with con:
        con.execute("UPDATE posts SET status=? WHERE id=?", (state, pid))
    with pytest.raises(producer.ProduceError, match="still needs making"):
        producer.produce(con, desk, pid, NOW, ask=None)
